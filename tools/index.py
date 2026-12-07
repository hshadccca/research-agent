"""索引：把资料库文件和当前项目的笔记切成段落，一次切分供两种检索共用。

笔记和资料库文件走同一套索引：存下的研究成果下次提问也能检索到（笔记的标记与行号见 tools/notes.py）。

- 关键词语料（BM25 用的段落词频）：和语义索引共用同一批段落和行号，避免两套切分。
- 语义索引：用本地向量模型编码，段落向量存 data/index/<路径哈希>.npz，
  按文件修改时间、大小和抽取版本判断是否过期，只重建变了的文件。
- 两种索引都由同一个后台线程建，并在同一个状态里报进度；没建完的文件不参与检索，
  检索结果会如实说明覆盖了多少文件。关键词部分不依赖向量模型，模型没下载好也照样能用。
"""

import bisect
import hashlib
import threading
import time
from collections import Counter
from pathlib import Path

import numpy as np

from store import DATA, load_settings
from tools import embed, library, notes

INDEX_DIR = DATA / "index"
INDEX_VERSION = 1          # 切段规则或模型变了就加一，旧索引自动重建
SEARCH_VERSION = 2         # 分词口径、倒排格式变了就加一，旧的关键词缓存自动作废重建
TARGET_CHARS = 300         # 每段大约字数（中文约等于 token 数）
MAX_CHARS = 480


def chunk_lines(lines: list[str]) -> list[tuple[int, int, str]]:
    """把文本行合并成段落，返回 [(起始行, 结束行, 文本)]，行号从 1 开始。超长的单行按字数再切。"""
    chunks, buf, start, last = [], [], 0, 0
    size = 0

    def flush():
        nonlocal buf, size
        chunks.append((start, last, "\n".join(buf)))
        buf, size = [], 0

    for i, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        if len(line) > MAX_CHARS:
            if buf:
                flush()
            for k in range(0, len(line), TARGET_CHARS):
                chunks.append((i, i, line[k:k + TARGET_CHARS]))
            continue
        if not buf:
            start = i
        buf.append(line)
        last = i
        size += len(line)
        if size >= TARGET_CHARS:
            flush()
    if buf:
        flush()
    return chunks


def docs() -> list[Path]:
    """要建索引、参与检索的全部文档：资料库文件 + 当前项目的笔记。"""
    root = library.library_root()
    files = list(library.iter_files(root)) if root.is_dir() else []
    return files + notes.note_files()


def label(path: Path) -> str:
    """文档在检索结果和进度里的写法，也是引用时要写的那个名字。"""
    return notes.ref(path.stem) if notes.is_note(path) else library.rel(path)


def text_of(path: Path) -> str:
    """文档文本，行号与阅读工具一致：笔记只数正文（read_note），资料库文件用抽取文本（read_document）。"""
    return "\n".join(notes.body_lines(path)) if notes.is_note(path) else library.extract_text(path)


def _index_file(path: Path) -> Path:
    return INDEX_DIR / (hashlib.sha1(str(path).encode("utf-8")).hexdigest() + ".npz")


def _kw_file(path: Path) -> Path:
    return INDEX_DIR / (hashlib.sha1(str(path).encode("utf-8")).hexdigest() + ".kw.npz")


def _stamp(path: Path) -> list[float]:
    st = path.stat()
    return [st.st_mtime, st.st_size, library.extract_tag(path), INDEX_VERSION]


def _kw_stamp(path: Path) -> list[float]:
    st = path.stat()
    return [st.st_mtime, st.st_size, library.extract_tag(path), SEARCH_VERSION]


class FileKw:
    """一个文件的关键词索引（词项 → 段落），存成倒排记录。

    为什么不是「每个段落的词频字典」：实测同一份语料，词频字典用 zlib 落盘再装载要 6.5~11.7 秒，
    比重建还慢；倒排用 numpy 装载只要 0.5 秒。查询时也只需碰命中词的段落，
    不必把整份文件的词频装回字典。代价是索引约占原文一倍的磁盘。
    """

    __slots__ = ("stamp", "starts", "ends", "lens", "vocab", "ptr", "p_chunk", "p_tf", "p_df")

    def __init__(self, stamp, starts, ends, lens, vocab, ptr, p_chunk, p_tf, p_df):
        self.stamp = stamp
        self.starts = starts      # 每段的起始行（1 起）
        self.ends = ends          # 每段的结束行
        self.lens = lens          # 每段的词数，BM25 的长度归一化要用
        self.vocab = vocab        # 排好序的词表（词表下标就是词项编号）
        self.ptr = ptr            # 词项 i 的倒排在 p_chunk[ptr[i]:ptr[i+1]]
        self.p_chunk = p_chunk    # 每条倒排属于第几段
        self.p_tf = p_tf          # 该词在该段出现几次
        self.p_df = p_df          # 该词出现在多少个段落里

    @property
    def n_chunks(self) -> int:
        return int(len(self.starts))

    def term_id(self, term: str) -> int:
        """词表有序，直接二分。没有这个词返回 -1。"""
        i = bisect.bisect_left(self.vocab, term)
        return i if i < len(self.vocab) and self.vocab[i] == term else -1

    def df(self, term: str) -> int:
        i = self.term_id(term)
        return 0 if i < 0 else int(self.p_df[i])

    def chunks_with(self, term: str) -> tuple[np.ndarray, np.ndarray]:
        """这个词命中的段落编号和词频；没有这个词时返回两个空数组。"""
        i = self.term_id(term)
        if i < 0:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32)
        lo, hi = int(self.ptr[i]), int(self.ptr[i + 1])
        return self.p_chunk[lo:hi], self.p_tf[lo:hi]


class Indexer:
    def __init__(self):
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None   # 正在建库的线程；建完、没有新请求时清成 None
        self.again = False   # 建库期间又被要求了一次（文件变了、笔记存了）：这一遍完了再走一遍
        self.mem: dict[str, tuple[list, np.ndarray, np.ndarray, np.ndarray]] = {}  # 路径 → (stamp, 向量, 起行, 止行)
        self.kw: dict[str, FileKw] = {}   # 路径 → 关键词语料（按需从磁盘装载）
        self.state = {"phase": "idle", "done": 0, "total": 0, "current": "",
                      "error": "", "skipped": []}

    # ---- 状态 ----
    def status(self) -> dict:
        """一次遍历同时统计语义与关键词的覆盖情况：这两个数字决定检索结果可不可信。"""
        files = docs()
        ready = chunks = kw_ready = kw_chunks = 0
        for p in files:
            if self._fresh(p):
                ready += 1
                chunks += len(self.mem[str(p)][2])
            kw = self._kw_ready(p)
            if kw is not None:
                kw_ready += 1
                kw_chunks += kw.n_chunks
        return {**self.state, "enabled": bool(load_settings().get("semantic", True)),
                "model_ready": embed.model_ready(), "files": len(files), "indexed": ready, "chunks": chunks,
                "notes": len(notes.note_files()),
                "kw_files": len(files), "kw_indexed": kw_ready, "kw_chunks": kw_chunks}

    def flags(self) -> dict:
        """轻量状态：不遍历资料库，只读内存里的设置和后台状态机。

        检索热路径用它——每次查询都 stat 整个资料库的话，库越大越慢，而这里只需要「开着没、模型好了没」。
        """
        return {**self.state, "enabled": bool(load_settings().get("semantic", True)),
                "model_ready": embed.model_ready()}

    def _fresh(self, path: Path) -> bool:
        entry = self.mem.get(str(path))
        if entry is None:
            f = _index_file(path)
            if not f.is_file():
                return False
            with np.load(f) as z:
                entry = (z["stamp"].tolist(), z["emb"].astype(np.float32), z["starts"], z["ends"])
            self.mem[str(path)] = entry
        return entry[0] == _stamp(path)

    def _kw_get(self, path: Path) -> FileKw | None:
        """按需装载一个文件的关键词索引；装过就留在内存里，不会每次查询都读盘。"""
        entry = self.kw.get(str(path))
        if entry is not None:
            return entry
        f = _kw_file(path)
        if not f.is_file():
            return None
        with np.load(f) as z:
            raw = z["vocab"].tobytes().decode("utf-8")
            entry = FileKw(z["stamp"].tolist(), z["starts"], z["ends"], z["lens"],
                           raw.split("\n") if raw else [],
                           z["ptr"], z["p_chunk"], z["p_tf"], z["p_df"])
        self.kw[str(path)] = entry
        return entry

    def _kw_ready(self, path: Path) -> FileKw | None:
        """新鲜的关键词索引；没有或已过期就返回 None。"""
        entry = self._kw_get(path)
        if entry is None or entry.stamp != _kw_stamp(path):
            return None
        return entry

    # ---- 给检索用的关键词语料 ----
    def keyword_corpus(self) -> tuple[list[tuple[Path, FileKw]], int, int]:
        """返回 ([(路径, 该文件的关键词索引)], 已就绪文件数, 文件总数)。

        只交出已经建好的文件。检索因此永远不会卡在「现解析整个资料库」上，
        代价是首问可能只覆盖一部分——这个覆盖情况会被带进检索结果，让模型知道要不要再搜一次。
        """
        files = docs()
        out = []
        for p in files:
            entry = self._kw_ready(p)
            if entry is not None:
                out.append((p, entry))
        return out, len(out), len(files)

    def terms_at(self, path: Path, chunk: int, terms: list[str]) -> list[str]:
        """某一段里出现了查询词里的哪几个。只给最终选中的那几条算，用来在结果里说明命中原因。"""
        entry = self._kw_ready(path)
        if entry is None:
            return []
        out = []
        for t in terms:
            ids, _ = entry.chunks_with(t)
            if not len(ids):
                continue
            i = int(np.searchsorted(ids, chunk))
            if i < len(ids) and int(ids[i]) == chunk:
                out.append(t)
        return out

    # ---- 后台建索引 ----
    def ensure(self) -> None:
        """有需要时启动后台线程（下载模型、给新增或改动的文件建索引）。可以随时重复调用。

        关键词语料不依赖向量模型，所以即使关掉语义检索、或模型还没下载好，这里也要继续工作。
        正在建库时再被调用，不能直接忽略：这一遍的文件清单是开始时取的，之后新放进来的文件、
        刚存的笔记都不在里面。所以记下 again，这一遍完了再走一遍。
        """
        with self.lock:
            if self.thread is not None:
                self.again = True
                return
            self.again = False
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        """一遍接一遍地建，直到建库期间没有新的请求。是否退出和 ensure 的判断在同一把锁里，请求不会落空。"""
        try:
            while True:
                self._run()
                with self.lock:
                    if not self.again:
                        self.thread = None
                        return
                    self.again = False
        finally:
            with self.lock:
                if self.thread is threading.current_thread():
                    self.thread = None

    def _run(self) -> None:
        st = self.state
        st.update(error="", skipped=[], done=0, total=0, current="")
        semantic = bool(load_settings().get("semantic", True))
        try:
            files = docs()

            # 先把关键词建完：它不依赖向量模型，建好立刻能检索。
            # 反过来（先下模型）会让整个关键词检索陪等一次 96MB 下载，而关键词正是模型不可用时的保底路径。
            kw_todo = [p for p in files if self._kw_ready(p) is None]
            st.update(phase="indexing", done=0, total=len(kw_todo), current="")
            for n, p in enumerate(kw_todo):
                st["current"] = label(p)
                try:
                    self._build(p, None, semantic=False)
                except Exception as e:
                    # 单个文件解析不了，不能让整次建库停在这里：记下来，检索结果里如实说明
                    st["skipped"] = (st["skipped"] + [f"{label(p)}（{type(e).__name__}）"])[:20]
                st["done"] = n + 1

            if semantic and not embed.model_ready():
                st.update(phase="downloading", done=0, total=0, current=embed.MODEL_NAME)
                try:
                    embed.download(lambda done, total: st.update(done=done, total=total))
                except Exception as e:
                    # 模型下载失败只影响语义那一路；关键词已经建完，检索照常可用
                    semantic = False
                    st["error"] = f"语义模型下载失败：{type(e).__name__}: {e}"

            sem_todo = [p for p in files if semantic and not self._fresh(p)]
            st.update(phase="indexing", done=0, total=len(sem_todo), current="")
            enc = None
            if sem_todo:
                enc = embed.encoder()
                INDEX_DIR.mkdir(parents=True, exist_ok=True)
            for n, p in enumerate(sem_todo):
                st["current"] = label(p)
                try:
                    self._build(p, enc, semantic=True)
                except Exception as e:
                    st["skipped"] = (st["skipped"] + [f"{label(p)}（{type(e).__name__}）"])[:20]
                st["done"] = n + 1

            st.update(phase="ready", current="")
        except Exception as e:  # 后台线程没有调用方可以接住异常，记录下来显示在界面上，并让检索如实说明
            st.update(phase="error", error=f"{type(e).__name__}: {e}")

    def _build(self, path: Path, enc, semantic: bool) -> None:
        """建一个文件的两套索引。段落只切一次，关键词先落盘，再算向量。"""
        chunks = chunk_lines(text_of(path).splitlines())
        if self._kw_ready(path) is None:
            self.kw[str(path)] = self._build_kw(path, chunks)

        if not semantic:
            return
        stamp = _stamp(path)
        title = path.stem
        if chunks:
            emb = enc.encode([f"{title}\n{text}" for _, _, text in chunks])
        else:
            emb = np.zeros((0, embed.DIM), dtype=np.float32)
        starts = np.array([c[0] for c in chunks], dtype=np.int32)
        ends = np.array([c[1] for c in chunks], dtype=np.int32)
        tmp = _index_file(path).with_suffix(".tmp.npz")
        np.savez(tmp, stamp=np.array(stamp), emb=emb.astype(np.float16), starts=starts, ends=ends)
        tmp.replace(_index_file(path))
        self.mem[str(path)] = (stamp, emb, starts, ends)

    def _build_kw(self, path: Path, chunks: list[tuple[int, int, str]]) -> FileKw:
        """把段落变成「词项 → 段落」的倒排，压缩后落盘。

        词表排序后就是词项编号，倒排按词项编号排序，因此同一个词的段落编号是连续的一段，
        查询时一次切片就能取到；段落编号在每段倒排里也是升序的，判断「某段是否命中某词」可以二分。
        """
        from tools.search import tokens  # 局部导入：search 在模块级依赖 index，模块级反过来会成环

        counts = [Counter(tokens(text)) for _, _, text in chunks]
        vocab = sorted({t for c in counts for t in c})
        index = {t: i for i, t in enumerate(vocab)}

        ids, owners, tfs = [], [], []
        for ci, c in enumerate(counts):
            for term, tf in c.items():
                ids.append(index[term])
                owners.append(ci)
                tfs.append(min(tf, 65535))
        ids = np.asarray(ids, dtype=np.int32)
        owners = np.asarray(owners, dtype=np.int32)
        tfs = np.asarray(tfs, dtype=np.uint16)

        order = np.argsort(ids, kind="stable")   # stable：同词之内段落编号保持升序
        ids, owners, tfs = ids[order], owners[order], tfs[order]
        ptr = np.searchsorted(ids, np.arange(len(vocab) + 1), side="left").astype(np.int32)

        entry = FileKw(
            _kw_stamp(path),
            np.asarray([c[0] for c in chunks], dtype=np.int32),
            np.asarray([c[1] for c in chunks], dtype=np.int32),
            np.asarray([sum(c.values()) for c in counts], dtype=np.int32),
            vocab, ptr, owners, tfs, np.diff(ptr).astype(np.int32),
        )

        target = _kw_file(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp.npz")
        np.savez_compressed(
            tmp, stamp=np.asarray(entry.stamp, dtype=np.float64),
            starts=entry.starts, ends=entry.ends, lens=entry.lens,
            vocab=np.frombuffer("\n".join(vocab).encode("utf-8"), dtype=np.uint8),
            ptr=ptr, p_chunk=owners, p_tf=tfs, p_df=entry.p_df,
        )
        tmp.replace(target)
        return entry

    # ---- 检索 ----
    def search(self, query: str, k: int = 20) -> tuple[list[tuple[float, Path, int, int]], int, int]:
        """按意思检索，返回 ([(相似度, 文件, 起行, 止行)], 已索引文件数, 文件总数)。模型没准备好时返回空列表。"""
        files = docs()
        if not load_settings().get("semantic", True) or not embed.model_ready():
            return [], 0, len(files)   # 设置里关了就别用旧索引，否则用户以为关掉了其实还在查
        ready = [p for p in files if self._fresh(p)]
        if not ready:
            return [], 0, len(files)
        q = embed.encoder().encode_query(query)
        hits = []
        for p in ready:
            _, emb, starts, ends = self.mem[str(p)]
            if not len(emb):
                continue
            sims = emb @ q
            for i in np.argsort(-sims)[:k]:
                hits.append((float(sims[i]), p, int(starts[i]), int(ends[i])))
        hits.sort(key=lambda h: -h[0])
        return hits[:k], len(ready), len(files)


INDEXER = Indexer()


def wait_until_idle(timeout: float = 600) -> None:
    """等后台线程结束（自检用）。"""
    end = time.time() + timeout
    while INDEXER.thread is not None and time.time() < end:
        time.sleep(0.05)
