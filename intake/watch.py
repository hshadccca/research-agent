"""盯着当前项目的资料库文件夹：放进来、改过的文件自动建索引，界面上列出「最近进来的」。

不装 watchdog 之类的依赖，每隔 INTERVAL 秒把文件夹走一遍、比对修改时间和大小（几千个文件也只要几十毫秒）。
上一次看到的样子存在项目目录的 library_seen.json 里，所以研读关着的时候放进来的文件，下次打开也算「新进来」；
一个项目第一次被盯时只记下现状，不把整个资料库都当成新文件。
"""

import threading
import time
from pathlib import Path

import store
import trace
from tools import library
from tools.index import INDEXER

INTERVAL = 10       # 秒
MAX_RECENT = 50


def _seen_file(pid: str) -> Path:
    return store.PROJECTS_DIR / pid / "library_seen.json"


def snapshot(root: Path) -> dict[str, list[float]]:
    """资料库里每个文件的 [修改时间, 大小]，键是相对路径。"""
    if not root.is_dir():
        return {}
    out = {}
    for p in library.iter_files(root):
        st = p.stat()
        out[p.relative_to(root).as_posix()] = [st.st_mtime, st.st_size]
    return out


def diff(old: dict, new: dict) -> tuple[list[str], list[str], list[str]]:
    """(新增, 改过, 删掉)，都按路径排序。"""
    added = sorted(k for k in new if k not in old)
    changed = sorted(k for k in new if k in old and old[k] != new[k])
    removed = sorted(k for k in old if k not in new)
    return added, changed, removed


class Watcher:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.key: tuple[str, str] | None = None     # (项目 id, 资料库路径)：换了就重新装载「上次看到的」
        self.seen: dict[str, list[float]] = {}
        self.recent: list[dict] = []                # 最近进来的文件，新的在前：{path, kind, at}
        self.unread = 0                             # 用户还没在资料库页看过的条数
        self.checked = 0.0

    def scan(self) -> dict:
        """看一遍当前项目的资料库。有变化就记下来、存盘，并让索引补建。返回这次看到的变化。"""
        project = store.active_project()
        root = library.library_root()
        key = (project["id"], str(root))
        now = snapshot(root)
        with self.lock:
            if key != self.key:
                self.key, self.recent, self.unread = key, [], 0
                saved = store.read_json(_seen_file(project["id"]))
                # 资料库换了文件夹，旧记录对不上，当作第一次
                self.seen = saved["files"] if saved and saved.get("root") == str(root) else None
            first = self.seen is None
            added, changed, removed = diff(self.seen or {}, now)
            if first:
                added = changed = []
            stamp = time.time()
            items = [{"path": p, "kind": "new", "at": stamp} for p in added] + \
                    [{"path": p, "kind": "changed", "at": stamp} for p in changed]
            if items:
                fresh = {i["path"] for i in items}
                self.recent = (items + [r for r in self.recent if r["path"] not in fresh])[:MAX_RECENT]
                self.unread = min(MAX_RECENT, self.unread + len(items))
            if removed:
                self.recent = [r for r in self.recent if r["path"] not in removed]
            if first or items or removed:
                self.seen = now
                store.write_json(_seen_file(project["id"]), {"root": str(root), "files": now})
            self.checked = stamp
        if items or removed:
            INDEXER.ensure()
        return {"added": added, "changed": changed, "removed": removed}

    def status(self) -> dict:
        with self.lock:
            return {"recent": list(self.recent), "unread": self.unread, "checked": self.checked, "interval": INTERVAL}

    def mark_read(self) -> None:
        with self.lock:
            self.unread = 0

    def start(self) -> None:
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self.scan()
            except OSError as e:
                # 文件夹暂时读不了（U 盘拔了、网盘断线）：下一轮再看，记进日志而不是让线程死掉
                trace.write("watch_error", error=f"{type(e).__name__}: {e}"[:300])
            time.sleep(INTERVAL)


WATCHER = Watcher()
