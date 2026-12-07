"""资料库：浏览、全文检索、分段阅读。资料库只读，助手不会改动里面的文件。"""

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from store import CACHE_DIR, DATA, active_project
from tools import extract, ocr
from tools.textutil import decode_bytes, html_to_text

TEXT_EXT = {".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".log",
            ".yaml", ".yml", ".xml", ".rst", ".tex", ".py", ".js", ".ts",
            ".java", ".c", ".cpp", ".go", ".sql", ".ini", ".srt"}
HTML_EXT = {".html", ".htm"}
SUPPORTED = TEXT_EXT | HTML_EXT | extract.EXTRACTED_EXT
MAX_FILES = 5000
EXTRACT_VERSION = 3  # 抽取规则变了就加一，旧缓存和索引自动作废（2：docx 按原顺序并标出标题、统一 \n 换行；3：图的「[图 n]」占位行、Excel、PPT）
OCR_TAG = 1000      # 加在版本上表示「带了识别出的图中文字」；不识别时版本就是 EXTRACT_VERSION，升级后已有的缓存和索引照用


def extract_tag(path: Path, use_ocr: bool | None = None) -> int:
    """这个文件抽取结果的版本：规则版本 + 识别图中文字开没开。抽取缓存和两套索引的版本戳都用它，
    开关识别文字后，能带图的文件自然重新抽取、重新建索引；Markdown、TXT、Excel 不受影响，不陪着重建。"""
    on = path.suffix.lower() in extract.WITH_IMAGES and (ocr.enabled() if use_ocr is None else use_ocr)
    return EXTRACT_VERSION + (OCR_TAG if on else 0)


def library_root() -> Path:
    return Path(active_project()["library_dir"]).expanduser().resolve()


def resolve(rel: str) -> Path:
    root = library_root()
    p = (root / rel).resolve()
    if not p.is_relative_to(root):
        raise ValueError(f"路径超出资料库范围：{rel}")
    if p.is_relative_to(DATA):
        raise ValueError(f"研读自己的数据目录（设置、对话、笔记）不属于资料库：{rel}")
    return p


def iter_files(root: Path):
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        # 资料库选到了研读所在的文件夹时，跳过数据目录：里面有 API Key
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith((".", "~$")) and (Path(dirpath) / d).resolve() != DATA)
        for name in sorted(filenames):
            if name.startswith((".", "~$")):
                continue
            p = Path(dirpath) / name
            if p.suffix.lower() in SUPPORTED:
                yield p
                count += 1
                if count >= MAX_FILES:
                    return


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# ---------- 文本抽取（带缓存） ----------

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def extract_text(path: Path) -> str:
    """抽取文件文本并缓存。同一文件同时只有一个线程在抽取和写缓存（并行工具、后台建索引都会调用），
    否则一个线程可能读到另一个线程写了一半的缓存。"""
    key = hashlib.sha1(str(path).encode("utf-8")).hexdigest()
    with _lock_for(key):
        st = path.stat()
        meta_file = CACHE_DIR / f"{key}.json"
        text_file = CACHE_DIR / f"{key}.txt"
        if meta_file.exists() and text_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if meta.get("mtime") == st.st_mtime and meta.get("size") == st.st_size \
                    and meta.get("version") == extract_tag(path):
                return text_file.read_text(encoding="utf-8")

        ext = path.suffix.lower()
        use_ocr = ocr.enabled()     # 只问一次：抽取时用的开关和写进缓存的版本必须是同一个
        tag = extract_tag(path, use_ocr)
        if ext in extract.EXTRACTED_EXT:
            text = extract.extract(path, ocr.recognize if use_ocr else None)
        elif ext in HTML_EXT:
            title, body = html_to_text(decode_bytes(path.read_bytes()))
            text = f"# {title}\n\n{body}" if title else body
        else:
            text = decode_bytes(path.read_bytes())

        # 统一成 \n 换行；写缓存时关闭换行转换，否则 Windows 会把 \r\n 写成 \r\r\n，读回来行数翻倍
        text = "\n".join(text.splitlines())
        text_file.write_text(text, encoding="utf-8", newline="")
        meta_file.write_text(json.dumps({"path": str(path), "mtime": st.st_mtime,
                                         "size": st.st_size,
                                         "version": tag}), encoding="utf-8")
        return text


def rel(path: Path) -> str:
    return path.relative_to(library_root()).as_posix()


# ---------- 工具 ----------

def list_library(subdir: str = "") -> tuple[str, dict]:
    root = library_root()
    if not root.is_dir():
        return f"资料库文件夹不存在：{root}。请让用户在设置里选择资料库。", {"summary": "资料库不存在"}
    base = resolve(subdir) if subdir else root
    files = list(iter_files(base))
    lines = [f"资料库：{root}（共 {len(files)} 个可读文件）"]
    for p in files[:300]:
        st = p.stat()
        lines.append(f"- {rel(p)}  ({human_size(st.st_size)}, "
                     f"{time.strftime('%Y-%m-%d', time.localtime(st.st_mtime))})")
    if len(files) > 300:
        lines.append(f"…还有 {len(files) - 300} 个文件未列出，请用 subdir 缩小范围或用 search_library 检索。")
    if not files:
        lines.append("（空。支持 md/txt/pdf/docx/xlsx/pptx/html/csv 和图片）")
    return "\n".join(lines), {"summary": f"{len(files)} 个文件"}


def read_document(path: str, start_line: int = 1, max_lines: int = 200) -> tuple[str, dict]:
    p = resolve(path)
    if not p.is_file():
        return f"Error: 文件不存在：{path}", {"summary": "文件不存在"}
    text = extract_text(p)
    lines = text.splitlines()
    start = max(1, int(start_line))
    count = max(1, min(int(max_lines), 400))
    chunk = lines[start - 1:start - 1 + count]
    end = start + len(chunk) - 1
    body = "\n".join(f"{i}: {ln}" for i, ln in enumerate(chunk, start))
    head = f"{rel(p)}  第 {start}-{end} 行 / 共 {len(lines)} 行"
    tail = f"\n…未读完，继续请用 start_line={end + 1}" if end < len(lines) else "\n（已到文末）"
    meta = {"summary": f"第 {start}-{end} 行 / 共 {len(lines)} 行",
            "sources": [{"type": "file", "path": rel(p), "title": p.name}],
            "read": {"key": rel(p), "start": start, "end": end, "total": len(lines), "unit": "行"}}
    return f"{head}\n{body}{tail}", meta


_HEADING = re.compile(
    r"^(#{1,6}\s+\S"                                   # Markdown / docx 标题
    r"|第[一二三四五六七八九十百零〇\d]+[章节部分篇编条]"   # 第三章、第2节
    r"|[一二三四五六七八九十]+[、.．]\s*\S"              # 一、
    r"|[（(][一二三四五六七八九十]+[)）]\s*\S"           # （一）
    r"|\d+(\.\d+){0,2}[、.．\s]\s*[^\d\s.．]"         # 1. / 2.3 / 4.1.2
    r"|附录|附件|参考文献|摘\s*要|目\s*录|前\s*言|结\s*语|总\s*结)")
_PAGE = re.compile(r"^\[第 (\d+) 页\]$")


def outline_of(lines: list[str]) -> list[tuple[int, str]]:
    """猜测文档的章节标题：Markdown 标题、docx 标题样式、「第X章」「一、」「1.2」之类的编号短行。"""
    marked = [(i, x.strip()) for i, x in enumerate(lines, 1) if re.match(r"^#{1,6}\s+\S", x.strip())]
    if len(marked) >= 3:  # 有 Markdown 或 Word 标题样式时以它为准，不再猜（也避开目录页的重复条目）
        return marked
    out = []
    for i, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or len(line) > 60 or line.endswith(("。", "；", "，", ";", ",")):
            continue
        if _HEADING.match(line):
            out.append((i, line))
    return out


def document_outline(path: str) -> tuple[str, dict]:
    p = resolve(path)
    if not p.is_file():
        return f"Error: 文件不存在：{path}", {"summary": "文件不存在"}
    lines = extract_text(p).splitlines()
    chars = sum(len(x) for x in lines)
    pages = [i for i, x in enumerate(lines, 1) if _PAGE.match(x.strip())]
    head = f"{rel(p)}：共 {len(lines)} 行、{chars} 字" + (f"、{len(pages)} 页" if pages else "")
    heads = outline_of(lines)
    if len(heads) >= 3:
        shown = heads[:200]
        body = "\n".join(f"第 {ln} 行  {t}" for ln, t in shown)
        if len(heads) > 200:
            body += f"\n…还有 {len(heads) - 200} 个标题未列出"
        note = "" if heads[0][1].startswith("#") else "（标题是按格式猜的，可能有遗漏或误判）"
    else:
        # 没有可识别的标题：等距列出位置，帮助模型规划分段阅读
        step = max(1, len(lines) // 12)
        marks = [(i, lines[i - 1].strip()) for i in range(1, len(lines) + 1, step) if lines[i - 1].strip()]
        body = "\n".join(f"第 {ln} 行  {t[:50]}" for ln, t in marks)
        note = "（没有识别出章节标题，下面是等距抽取的行，供规划分段阅读）"
    tip = ("\n\n这份只是大纲，给出章节位置，不算读过正文：不要凭大纲回答细节。"
           "按章节用 read_document(path, start_line) 阅读；每次最多 400 行。")
    text = "\n".join(x for x in (head, note, body) if x) + tip
    return text, {"summary": f"{len(heads)} 个标题 / 共 {len(lines)} 行"}
