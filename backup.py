"""数据备份：每天把用户自己写下、没法重建的东西打一个压缩包，留最近 KEEP 份。

备份哪些：对话、笔记（含历史版本）、稿子、项目清单、删掉的项目（trash/）、设置。
不备份：抽取缓存、索引、向量模型、Edge 配置、日志——都能重新生成，加进来只会让包大上百倍。
资料库文件夹是用户自己的原始文件，研读不改它，也不备份它。

包默认放在数据目录下的 backups/：防得住误删对话、文件写坏、升级出问题，防不住整块硬盘坏掉。
设置里能改放到别的文件夹（设置项 backup_dir），比如网盘的同步文件夹。换了文件夹，旧文件夹里的包不动、也不再清理。
设置里的 Key 本来就是密文（见 vault.py），包里也是密文；换台电脑解不开，照常提示重填。

什么时候打：启动后、之后每小时看一眼，今天还没有就打一份。有回答或核对正在跑时先不打——
它们每隔几秒就写一次对话文件，Windows 上正被读的文件替换不了，会让那次写盘失败。
"""

import base64
import io
import os
import re
import sys
import threading
import time
import zipfile
from pathlib import Path

import runs
import store
import trace
import vault

DEFAULT_DIR = store.DATA / "backups"
KEEP = 7
CHECK_EVERY = 3600           # 秒
INCLUDE = ("projects.json", "settings.json", "projects", "trash")
NAME_RE = re.compile(r"^yandu-(\d{8})-(\d{6})\.zip(\.enc)?$")

_lock = threading.Lock()


def folder() -> Path:
    """现在往哪放：设置里填了就用它，没填就是数据目录下的 backups/。"""
    custom = store.load_settings().get("backup_dir")
    return Path(custom).expanduser() if custom else DEFAULT_DIR


def check_folder(path: str) -> str:
    """设置里填的备份文件夹：要是绝对路径、建得起来、写得进去。返回规范化后的路径；留空就是默认位置。"""
    if not path.strip():
        return ""
    p = Path(path.strip()).expanduser()
    if not p.is_absolute():
        raise ValueError("备份文件夹要写完整路径，例如 D:\\研读备份；或者点「选择…」")
    p = p.resolve()
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".yandu-write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise ValueError(f"这个文件夹建不了或写不进去（{e.strerror or e}），换一个") from None
    return str(p)


def listing(where: Path | None = None) -> list[dict]:
    """已有的备份，新的在前：{name, size, at}。"""
    where = where or folder()
    if not where.is_dir():
        return []
    out = []
    for p in where.iterdir():
        m = NAME_RE.match(p.name)
        if m and p.is_file():
            at = time.mktime(time.strptime(m[1] + m[2], "%Y%m%d%H%M%S"))
            out.append({"name": p.name, "size": p.stat().st_size, "at": at,
                        "encrypted": p.suffix == ".enc"})
    return sorted(out, key=lambda b: b["name"], reverse=True)


def _files():
    for name in INCLUDE:
        p = store.DATA / name
        if p.is_file():
            yield p
        elif p.is_dir():
            yield from (f for f in sorted(p.rglob("*")) if f.is_file() and not f.name.endswith(".tmp"))


def make(now: float | None = None) -> dict:
    """立刻打一份，返回它的 {name, size, at}；超出 KEEP 份的旧备份删掉。有任务在跑时 409。

    默认加密（设置 backup_encrypt）：包里有对话和笔记，可能是隐私；Windows 用 DPAPI、Mac / Linux
    用系统钥匙串里的主密钥，换电脑 / 换账号解不开。没有钥匙串时退回不加密，并在名字上如实体现（.zip）。
    """
    with runs.run_lock:
        runs.not_running("备份")
    with _lock:
        now = time.time() if now is None else now
        where = folder()
        where.mkdir(parents=True, exist_ok=True)
        encrypt = bool(store.load_settings().get("backup_encrypt", True)) and vault.available()
        name = time.strftime("yandu-%Y%m%d-%H%M%S.zip", time.localtime(now)) + (".enc" if encrypt else "")
        target = where / name
        if target.is_file():      # 同一秒内连点两次：返回已有的那份，不重复打、不覆盖
            return {"name": name, "size": target.stat().st_size, "at": now, "encrypted": encrypt}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in _files():
                # 一次读进内存再写：文件只被打开一瞬间，不挡住同时在写的保存
                z.writestr(f.relative_to(store.DATA).as_posix(), f.read_bytes())
        data = buf.getvalue()
        payload = (vault.seal(base64.b64encode(data).decode("ascii"))).encode("utf-8") if encrypt else data
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(payload)
        if sys.platform != "win32":
            os.chmod(tmp, 0o600)     # 设置里可能有没加密的 Key（Linux 没有钥匙串时），只给本人读
        os.replace(tmp, target)
        for old in listing(where)[KEEP:]:
            (where / old["name"]).unlink()
        info = {"name": name, "size": target.stat().st_size, "at": now, "encrypted": encrypt}
        trace.write("backup", name=name, size=info["size"], encrypted=encrypt)
        return info


def _decode(path: Path) -> bytes:
    """备份文件 → zip 字节。加密包先解开（换电脑 / 换账号会抛 ValueError，说明原因）。"""
    if path.suffix == ".enc":
        return base64.b64decode(vault.reveal(path.read_text(encoding="utf-8").strip()))
    return path.read_bytes()


def read_zip(name: str, where: Path | None = None) -> bytes:
    """读一个备份包的 zip 字节（加密包自动解开），恢复和自检共用。"""
    return _decode((where or folder()) / name)


def restore(path: Path, out_dir: Path) -> int:
    """把备份包恢复到一个目录，返回写出的文件数。拒绝绝对路径和 .. 越界。"""
    data = _decode(Path(path))
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for item in z.infolist():
            if item.filename.endswith("/"):
                continue
            target = (out / item.filename).resolve()
            if not target.is_relative_to(out):
                raise ValueError(f"备份里有不安全的路径：{item.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(item))
            count += 1
    return count


def due(now: float | None = None) -> bool:
    """今天还没有备份。"""
    today = time.strftime("%Y%m%d", time.localtime(time.time() if now is None else now))
    return not any(NAME_RE.match(b["name"])[1] == today for b in listing())


def daily() -> dict | None:
    """今天还没备份、也没有任务在跑，就打一份。返回打出的那份，没打返回 None。"""
    with runs.run_lock:
        if runs.RUNNING:
            return None
    if not due():
        return None
    return make()


def start() -> None:
    """后台每隔 CHECK_EVERY 秒看一次：研读连着开好几天，也是每天一份。"""
    def loop():
        while True:
            try:
                daily()
            except Exception as e:
                # 备份失败不能让研读停下，但要留痕：诊断包里能看到，界面上「上次备份」也会停在旧日期
                trace.write("backup_failed", error=f"{type(e).__name__}: {e}"[:300])
            time.sleep(CHECK_EVERY)
    threading.Thread(target=loop, daemon=True, name="backup").start()
