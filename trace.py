"""调用日志：把每一轮、每次工具调用记成一行 JSON，出问题时能复盘。

只记「什么时候、调了什么、参数摘要、多久、返回多大、成功没有」——
**不记工具返回的正文**。日志会被导出给别人排查，而资料库内容属于用户。
"""

import hashlib
import json
import threading
import time
from pathlib import Path

from store import DATA

LOG_DIR = DATA / "logs"
KEEP_DAYS = 30          # 排障用不到更早的日志，留着白占磁盘
_lock = threading.Lock()


def _file() -> Path:
    return LOG_DIR / f"{time.strftime('%Y-%m-%d')}.jsonl"


def write(kind: str, **fields) -> None:
    """写一行日志。

    写不进去（磁盘满、目录被占）不能影响研究本身——日志是附加品，
    为它让整轮研究失败是本末倒置，所以只吞 OSError。
    """
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, **fields}
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with _lock, open(_file(), "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def prune() -> None:
    if not LOG_DIR.is_dir():
        return
    for old in sorted(LOG_DIR.glob("*.jsonl"))[:-KEEP_DAYS]:
        old.unlink(missing_ok=True)


def tail(n: int = 200) -> list[dict]:
    """最近 n 条记录（跨天按文件名顺序拼起来）。"""
    if not LOG_DIR.is_dir():
        return []
    out: list[dict] = []
    for f in sorted(LOG_DIR.glob("*.jsonl"))[-KEEP_DAYS:]:
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue          # 半行（比如进程被杀时）直接跳过，不要让排查工具崩
    return out[-n:]


def brief_args(args: dict) -> str:
    """工具参数的摘要：只取能说明「查了哪儿」的几个键，截断免得日志变成内容仓库。

    检索词可能是用户隐私（「张三的身份证」），日志又会进诊断包转手发出去，所以只记长度和哈希，
    排障时仍能看出「搜过、搜了多长、两次是不是同一个查询」。
    """
    parts = []
    for key in ("path", "url", "query", "pattern", "subdir", "title", "name", "start_line"):
        val = args.get(key)
        if val in (None, ""):
            continue
        if key == "query":
            text = str(val)
            parts.append(f"query_len={len(text)}")
            parts.append(f"query_sha={hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}")
            continue
        parts.append(f"{key}={str(val)[:60]}")
    return " ".join(parts)[:200]
