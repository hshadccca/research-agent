"""正在进行的长任务：对话回答、稿子核对。

它们都在后台线程里读「当前项目」的资料库和笔记，所以登记在同一张表里：
有任务在跑时，切换、删除项目和换资料库一律 409（见 app.py 的项目接口），否则模型会在另一个库里找依据。
"""

import json
import queue
import threading
import traceback
from collections.abc import Callable

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

import trace

RUNNING: dict[str, threading.Event] = {}   # 任务键 → 停止信号
run_lock = threading.Lock()


def not_running(action: str) -> None:
    """调用方持有 run_lock。"""
    if RUNNING:
        raise HTTPException(409, f"有回答或核对正在进行，等它结束或先停止，再{action}")


Emit = Callable[[dict], None]


def launch(key: str, busy: str, where: str, prepare: Callable[[Emit, threading.Event], Callable[[], None]],
           first: dict | None = None) -> StreamingResponse:
    """登记一个任务，在后台线程里跑，事件按行流给前端（NDJSON），最后一行之后连接关闭。

    prepare(emit, stop) 在登记后、开线程前同步执行，返回真正要跑的函数——需要先落盘的东西（例如新对话）在这里做，
    前端收到第一行时它已经能被别的接口查到。
    """
    with run_lock:
        if key in RUNNING:
            raise HTTPException(409, busy)
        stop = threading.Event()
        RUNNING[key] = stop
    q: queue.Queue = queue.Queue()
    try:
        work = prepare(q.put, stop)
    except BaseException:
        RUNNING.pop(key, None)
        raise

    def worker():
        try:
            work()
        except Exception as e:
            # 没被接住的异常以前只打到 stderr，用户只看到「连接中断」，事后无从查起
            trace.write("crash", tid=key[:8], where=where, error=f"{type(e).__name__}: {e}"[:300],
                        tb=traceback.format_exc()[-1200:])
            q.put({"t": "error", "message": f"服务内部错误（已记入诊断日志）：{type(e).__name__}"})
        finally:
            RUNNING.pop(key, None)
            q.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        if first:
            yield json.dumps(first, ensure_ascii=False) + "\n"
        while (ev := q.get()) is not None:
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


class hold:
    """同步的长请求（例如「找依据·改写」等模型回话的十几秒）也登记进来：期间不能切换项目，同一篇稿子不能同时核对。"""

    def __init__(self, key: str, busy: str):
        self.key, self.busy = key, busy

    def __enter__(self) -> threading.Event:
        """返回这个任务的停止信号：界面上的「停止」和外部接入的调用都靠它中途停下。"""
        with run_lock:
            if self.key in RUNNING:
                raise HTTPException(409, self.busy)
            stop = RUNNING[self.key] = threading.Event()
        return stop

    def __exit__(self, *exc):
        RUNNING.pop(self.key, None)
        return False
