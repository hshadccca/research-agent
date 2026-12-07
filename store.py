"""本地存储：设置、项目、对话记录。全部是 data/ 下的 JSON 文件。

一个「项目」= 一个资料库文件夹 + 它自己的对话和笔记，放在 data/projects/<id>/ 下。
同一时刻只有一个当前项目；检索、对话、笔记都只看当前项目。
"""

import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import vault

ROOT = Path(__file__).resolve().parent
# 数据目录默认在项目里；设 RESEARCH_DATA_DIR 可放到别处（自检用临时目录，不碰真实数据）
DATA = Path(os.environ.get("RESEARCH_DATA_DIR") or ROOT / "data").resolve()
CACHE_DIR = DATA / "cache"
PROJECTS_DIR = DATA / "projects"
TRASH_DIR = DATA / "trash"          # 删掉的项目移到这里，误删还能找回
PROJECTS_FILE = DATA / "projects.json"
DEFAULT_LIBRARY = ROOT / "资料库"
SAMPLE_LIBRARY = ROOT / "示例资料"     # 随研读发的虚构资料：第一次用时不必先找资料，就能问出一个带出处的回答
SAMPLE_NAME = "示例：社区图书馆"
SETTINGS_FILE = DATA / "settings.json"
# 有项目之前，对话和笔记直接放在 data/ 下；第一次启动新版本时搬进默认项目
LEGACY_THREADS = DATA / "threads"
LEGACY_NOTES = DATA / "notes"

for _d in (CACHE_DIR, PROJECTS_DIR, DEFAULT_LIBRARY):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    # 接口格式：anthropic（/v1/messages）或 openai（/chat/completions，见 openaiapi.py）
    "api_format": "anthropic",
    # OpenAI 格式的思考开关写法：none 不传 / qwen（enable_thinking）/ deepseek（thinking.type），见 openaiapi.THINKING_STYLES
    "openai_thinking": "none",
    "base_url": "https://api.deepseek.com/anthropic",
    "api_key": "",
    "model": "deepseek-v4-pro",
    "max_rounds": 30,
    "semantic": True,   # 语义检索：首次使用会下载约 96MB 的本地向量模型
    "search_provider": "bing",   # bing（免费，无需 Key）/ bocha / tavily
    "bocha_key": "",
    "tavily_key": "",
    # 单价（元 / 百万 token），用来估算花费。各家价格不同且会变，所以留给你自己填，不写死。
    "price_in": 0.0,
    "price_cached": 0.0,   # 缓存命中的输入单价，一般远低于输入单价；不填就按输入单价算（估得偏高）
    "price_out": 0.0,
    # 回答引用了没读过的位置时自动补读一次：会多花一次 token，但能守住「结论必须真读过」
    "auto_fix": True,
    # 内容安全闸门：off 关闭 / warn 只记录不改变 / enforce 真的掩码、标注、拒答
    "guard_mode": "enforce",
    # 敏感信息掩码：off / mask（等长掩码，只改喂给模型的那一份，原文和引用核对不动）
    "guard_pii": "mask",
    # 请求幂等：同一个 client_msg_id（或 Idempotency-Key）只执行一次
    "idem": True,
    # 「结论和引用原文关联多强才算支持」的分界线，0~1；调高更严，只影响 weak 判定
    "support_min": 0.30,
    # 导出对话 / 稿子时自动脱敏（身份证、手机号等掩码）；要原文在导出地址后加 ?redact=false
    "export_redact": True,
    # 备份包加密（用系统钥匙串 / DPAPI）；没有钥匙串时退回普通 zip
    "backup_encrypt": True,
    # 思考深度：off 关闭 / plan 只在每轮开头想（默认）/ limited 每次请求都想 / model 交给接口默认。见 agent.model_limits
    "thinking": "plan",
    # 识图模型：留空 = 对话模型自己看图；对话模型看不了图时，填同一接口下能看图的模型，由它把图转成文字
    "vision_model": "",
    # 识别图片和扫描页里的文字（Windows 自带的 OCR，本地运行），识别出的字写进抽取文本、参与检索。见 tools/ocr.py
    "ocr": True,
    # 其他 AI 经 MCP 接入时，能不能让研读用上面的模型替它研究（ask）、核对（check_text）——这两样花的是这里的模型费用
    "mcp_model": True,
    # 每天的备份放哪：留空 = 数据目录下的 backups/。放进网盘同步文件夹，硬盘坏了也找得回。见 backup.py
    "backup_dir": "",
}
SECRET_KEYS = ("api_key", "bocha_key", "tavily_key")   # 只存在本机，接口不返回原文

_lock = threading.Lock()
_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


# ---------- 设置 ----------

def load_settings() -> dict:
    """设置，Key 已解密。解不开的 Key 当作没填（unreadable_secrets 会说明是哪几个）。

    文件里还有明文 Key（旧版本存的、或用户手改的）时，顺手加密写回：升级后第一次读设置就不再有明文。
    """
    with _lock:
        saved = read_json(SETTINGS_FILE, {}) or {}
        if vault.available() and any(saved.get(k) and not vault.is_sealed(saved[k]) for k in SECRET_KEYS):
            saved.update({k: vault.seal(saved[k]) for k in SECRET_KEYS if saved.get(k) and not vault.is_sealed(saved[k])})
            _write_settings(saved)
    out = {**DEFAULTS, **saved}
    for k in SECRET_KEYS:
        try:
            out[k] = vault.reveal(out[k])
        except ValueError:
            out[k] = ""
    return out


def no_key_message() -> str:
    """没有可用的模型 Key 时给用户的话：区分「没填」和「填过但这台电脑解不开」。"""
    reason = unreadable_secrets().get("api_key")
    return f"{reason}（「设置」→ API Key）。" if reason else "还没有填写 API Key，请先在「设置」里填写。"


def unreadable_secrets() -> dict[str, str]:
    """解不开的 Key 及原因（换了电脑或 Windows 账号）。界面据此提示重填，而不是只显示「没填」。"""
    saved = read_json(SETTINGS_FILE, {}) or {}
    out = {}
    for k in SECRET_KEYS:
        try:
            vault.reveal(saved.get(k) or "")
        except ValueError as e:
            out[k] = str(e)
    return out


_settings_rev = 0


def settings_rev() -> tuple[int, int]:
    """设置变没变的标记：本进程每写一次加一，再加上文件的修改时间（手工改文件也认得出）。
    只看修改时间不够：Windows 的修改时间约 15 毫秒才走一格，连着两次保存会被当成没变。"""
    mtime = SETTINGS_FILE.stat().st_mtime_ns if SETTINGS_FILE.exists() else 0
    return _settings_rev, mtime


def _write_settings(saved: dict) -> None:
    global _settings_rev
    write_json(SETTINGS_FILE, saved)
    if not vault.available():
        SETTINGS_FILE.chmod(0o600)   # 没有系统加密时 Key 是明文：至少只让本人可读
    _settings_rev += 1


def save_settings(patch: dict) -> dict:
    with _lock:
        saved = read_json(SETTINGS_FILE, {}) or {}
        for key in DEFAULTS:
            if key in patch and patch[key] is not None:
                saved[key] = vault.seal(patch[key]) if key in SECRET_KEYS else patch[key]
        _write_settings(saved)
    return load_settings()


# ---------- 项目 ----------

def valid_id(item_id: str) -> bool:
    return bool(item_id and _ID_RE.match(item_id))


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _make_project(name: str, library_dir: str) -> dict:
    pid = _new_id()
    for sub in ("threads", "notes"):
        (PROJECTS_DIR / pid / sub).mkdir(parents=True, exist_ok=True)
    return {"id": pid, "name": name, "library_dir": library_dir, "created": time.time()}


def _migrate() -> dict:
    """从「只有一个资料库」的旧版本升级：旧的资料库、对话、笔记整体变成第一个项目。"""
    saved = read_json(SETTINGS_FILE, {}) or {}
    library_dir = saved.pop("library_dir", None) or str(DEFAULT_LIBRARY)
    project = _make_project(Path(library_dir).name or "我的资料", library_dir)
    home = PROJECTS_DIR / project["id"]
    for legacy, sub in ((LEGACY_THREADS, "threads"), (LEGACY_NOTES, "notes")):
        if legacy.is_dir():
            (home / sub).rmdir()
            os.replace(legacy, home / sub)
    for f in (home / "threads").glob("*.json"):
        thread = read_json(f)
        thread["project"] = project["id"]
        write_json(f, thread)
    state = {"active": project["id"], "items": [project]}
    write_json(PROJECTS_FILE, state)
    if SETTINGS_FILE.exists():
        _write_settings(saved)
    return state


def _state() -> dict:
    """调用方必须持有 _lock。"""
    state = read_json(PROJECTS_FILE)
    return state if state is not None else _migrate()


def list_projects() -> dict:
    with _lock:
        return _state()


def get_project(pid: str) -> dict | None:
    with _lock:
        return next((p for p in _state()["items"] if p["id"] == pid), None)


def active_project() -> dict:
    with _lock:
        state = _state()
        return next(p for p in state["items"] if p["id"] == state["active"])


def create_project(name: str, library_dir: str) -> dict:
    """新建并切换过去：用户新建项目就是为了马上在里面干活。"""
    with _lock:
        state = _state()
        project = _make_project(name, library_dir)
        state["items"].append(project)
        state["active"] = project["id"]
        write_json(PROJECTS_FILE, state)
        return project


def sample_project() -> dict:
    """切到示例项目，没有就建一个。按资料库文件夹认，改过名字也认得。"""
    with _lock:
        state = _state()
        sample = str(SAMPLE_LIBRARY.resolve())
        project = next((p for p in state["items"] if p["library_dir"] == sample), None)
        if project is None:
            project = _make_project(SAMPLE_NAME, sample)
            state["items"].append(project)
        state["active"] = project["id"]
        write_json(PROJECTS_FILE, state)
        return project


def update_project(pid: str, patch: dict) -> dict:
    with _lock:
        state = _state()
        project = next(p for p in state["items"] if p["id"] == pid)
        project.update({k: patch[k] for k in ("name", "library_dir") if k in patch})
        write_json(PROJECTS_FILE, state)
        return project


def activate_project(pid: str) -> dict:
    with _lock:
        state = _state()
        project = next(p for p in state["items"] if p["id"] == pid)
        state["active"] = pid
        write_json(PROJECTS_FILE, state)
        return project


def delete_project(pid: str) -> None:
    """项目的对话、笔记和稿子移进 data/trash/，不直接删；资料库文件夹是用户的原始文件，从不动它。

    删的是当前项目时切到剩下的第一个。最后一个项目不能删——研读总得有个地方放对话。
    """
    with _lock:
        state = _state()
        if len(state["items"]) <= 1:
            raise ValueError("这是最后一个项目，不能删除")
        state["items"] = [p for p in state["items"] if p["id"] != pid]
        if state["active"] == pid:
            state["active"] = state["items"][0]["id"]
        TRASH_DIR.mkdir(exist_ok=True)
        shutil.move(str(PROJECTS_DIR / pid), str(TRASH_DIR / f"{pid}-{time.strftime('%Y%m%d-%H%M%S')}"))
        write_json(PROJECTS_FILE, state)


def threads_dir(pid: str | None = None) -> Path:
    return PROJECTS_DIR / (pid or active_project()["id"]) / "threads"


def notes_dir(pid: str | None = None) -> Path:
    return PROJECTS_DIR / (pid or active_project()["id"]) / "notes"


def drafts_dir(pid: str | None = None) -> Path:
    return PROJECTS_DIR / (pid or active_project()["id"]) / "drafts"


# ---------- 对话 ----------

def new_thread(first_message: str) -> dict:
    title = re.sub(r"\s+", " ", first_message).strip()[:40] or "新研究"
    now = time.time()
    return {"id": _new_id(), "project": active_project()["id"], "title": title, "created": now,
            "updated": now, "messages": [], "display": []}


def get_thread(thread_id: str) -> dict | None:
    if not valid_id(thread_id):
        return None
    return read_json(threads_dir() / f"{thread_id}.json")


def save_thread(thread: dict) -> None:
    """按对话自己记的项目落盘：回答生成到一半时，当前项目是什么都不影响它写到哪。"""
    thread["updated"] = time.time()
    write_json(threads_dir(thread["project"]) / f"{thread['id']}.json", thread)


def list_threads() -> list[dict]:
    items = []
    for f in threads_dir().glob("*.json"):
        t = read_json(f)
        if t:
            items.append({"id": t["id"], "title": t["title"], "updated": t["updated"]})
    return sorted(items, key=lambda x: x["updated"], reverse=True)


def delete_thread(thread_id: str) -> bool:
    if not valid_id(thread_id):
        return False
    f = threads_dir() / f"{thread_id}.json"
    if f.exists():
        f.unlink()
        return True
    return False
