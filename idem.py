"""请求幂等：同一个逻辑请求只执行一次。

键由调用方给（前端一句话一个 client_msg_id，外部调用用 Idempotency-Key）。
记录落在 data/idem/<hash>.json：running / done / failed，24 小时过期。
- done：直接回放上次的事件流，不再执行；
- running：同一件事正在跑，告诉调用方稍后再试（不重复执行）；
- failed：允许重试。

只缓存事件流（文本），不缓存资料原文；单条上限 2MB，超过就不缓存、只标记完成。
"""

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from store import DATA

DIR = DATA / "idem"
TTL = 24 * 3600
RUNNING_TTL = 10 * 60          # 超过 10 分钟还挂着，当作上次进程崩溃了
MAX_BYTES = 2 * 1024 * 1024
_lock = threading.Lock()


def _path(scope: str, key: str) -> Path:
    digest = hashlib.sha256(f"{scope}\x00{key}".encode("utf-8")).hexdigest()
    return DIR / f"{digest}.json"


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def cleanup(now: float | None = None) -> None:
    """清掉过期记录。启动时、以及每次登记时顺手做一次，不用后台线程。"""
    now = time.time() if now is None else now
    if not DIR.is_dir():
        return
    for f in DIR.glob("*.json"):
        try:
            if now - f.stat().st_mtime > TTL:
                f.unlink(missing_ok=True)
        except OSError:
            continue


def begin(scope: str, key: str, fingerprint: str = "") -> tuple[str, list | None]:
    """登记一次请求。返回 (状态, 已有事件流)。状态：new / running / done / conflict。

    fingerprint 是这次请求的内容摘要：同一个键换了内容再来，说明调用方用错了键，直接拒绝，
    不能把上一次的结果当成这一次的答案回放。
    """
    if not key:
        return "new", None
    path = _path(scope, key)
    now = time.time()
    cleanup(now)
    with _lock:
        rec = _read(path)
        if rec:
            age = now - float(rec.get("ts") or 0)
            status = rec.get("status")
            if status == "done" and age < TTL:
                if rec.get("fp", "") != fingerprint:
                    return "conflict", None
                return "done", rec.get("events") or []
            if status == "running" and age < RUNNING_TTL:
                return "running", None
        _write(path, {"status": "running", "ts": now, "fp": fingerprint})
        return "new", None


def finish(scope: str, key: str, events: list | None = None, failed: bool = False) -> None:
    """收尾。失败时不写事件，下次可以重试；成功但事件太大时只记 done、不缓存。"""
    if not key:
        return
    path = _path(scope, key)
    now = time.time()
    if failed:
        with _lock:
            path.unlink(missing_ok=True)
        return
    payload = events or []
    try:
        size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        size = MAX_BYTES + 1
    if size > MAX_BYTES:
        payload = [{"t": "notice", "text": "这次结果较大，没有缓存，重复提交会重新执行。"}]
    with _lock:
        rec = _read(path) or {}       # 保留登记时的请求指纹，回放时还要用它判断「同一个键是不是同一个请求」
        _write(path, {"status": "done", "ts": now, "events": payload, "size": size,
                      "fp": rec.get("fp", "")})
