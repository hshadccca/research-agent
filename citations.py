"""引用核对：解析回答末尾的「来源」列表，逐条对照本对话真正读过的内容。

回答约定（写在系统提示词里）：
    正文里用 [1] [2] 标出处，结尾写
    来源：
    [1] 资料库相对路径 第 12-30 行
    [2] 网页标题 https://...
    [3] 笔记《笔记名》 第 3-8 行

每条来源会得到一个状态，界面据此给角标上色，点击角标跳到原文对应行：
    verified  本对话读过这段原文（行号全部在已读范围内 / 网页打开过）
    partial   只读过其中一部分行
    weak      读过这段，但正文里引用它的那几句话和原文意思差得远（可能引错段落）
    unread    文件或网页存在，但本对话没读过引用的位置
    nolines   本地文件没写行号，无法核对具体位置
    missing   找不到这个文件，或行号超出文件范围
    orphan    正文用了这个编号，但来源列表里没有

「读过」和「支持」是两件事：读过只说明该位置在本对话出现过，不等于它支持那句结论。
所以多算一项语义相似度（本地向量模型，不联网），低到一定程度才标 weak。
"""

import re

from tools import library, notes
from tools.extract import NOT_TEXT

_HEAD = re.compile(r"^\s*(?:#{1,6}\s*)?\**\s*(?:来源|参考来源|参考资料|出处|引用)\s*\**\s*[:：]?\s*\**\s*$")
_ITEM = re.compile(r"^\s*(?:[-*]\s*)?\[(\d{1,2})\]\s*[:：.、]?\s*(.+?)\s*$")
_NUM_ITEM = re.compile(r"^\s*(\d{1,2})[.、)]\s+(.+?)\s*$")
_URL = re.compile(r"https?://[^\s<>()（）\]]+")
_LINES = re.compile(r"第\s*(\d[\d\s,，、和及\-–—~～至到]*?)\s*行")   # 「第 66-75、51、137-144 行」也认
_SPAN = re.compile(r"(\d+)\s*(?:[-–—~～至到]\s*(\d+))?")
_PAGES = re.compile(r"第\s*(\d+)\s*(?:[-–—~～至到]\s*(\d+)\s*)?页")
_CITE = re.compile(r"\[(\d{1,2})\]")
_PAGE_MARK = re.compile(r"^\[第 (\d+) 页\]$")

# 关联强度的分界线。
# 实测（bge-small-zh，真实回答）：同一件事的改写 0.72~0.93；概括/结构性描述（「这部分是一张架构图」
# 「列出两项待完成工作」）只有 0.40~0.61；完全无关 0.24~0.40——两者是重叠的。
# 所以阈值定在 0.30：只抓「明显不相关」，绝不因为概括写得抽象就报警。
# 分数本身照样记录并显示在角标提示里，用户自己能看到 0.46 这种偏低值。
SUPPORT_MIN = 0.30


def support_threshold() -> float:
    """关联强度阈值，可在设置里调（默认 0.30）。调高只影响「weak」判定，不影响「读没读过」。"""
    try:
        from store import load_settings
        return float(load_settings().get("support_min", SUPPORT_MIN))
    except (TypeError, ValueError):
        return SUPPORT_MIN


def _sentences(body: str) -> list[str]:
    """切句。

    句末紧跟角标时不再切开——模型很常写成「……结论。[1]」，
    如果按句号硬切，角标会单独成段，导致「这句话支持哪条引用」直接丢失。
    """
    return [s.strip() for s in re.split(r"(?<=[。！？!?；;\n])(?!\s*\[\d{1,2}\])", body) if s.strip()]


def _claims(body: str, n: int) -> list[str]:
    """正文里标注了 [n] 的那句话。

    没有内联角标就返回空：那时根本无法判断这条引用在支持哪句话，硬算相似度只会产生噪声。
    """
    out = []
    for seg in _sentences(body):
        if f"[{n}]" not in seg:
            continue
        claim = re.sub(r"\[\d{1,2}\]", " ", seg).strip()
        if claim:
            out.append(claim)
    return out


def _support(claims: list[str], cited: str) -> float | None:
    """结论句与引用原文的语义相似度。模型不可用时返回 None，退化成只核对「读过没有」。"""
    if not claims or not cited.strip():
        return None
    from store import load_settings
    from tools import embed          # 局部导入：只有做关联核对时才需要向量模型
    if not load_settings().get("semantic", True) or not embed.model_ready():
        return None
    try:
        v = embed.encoder().encode([" ".join(claims)[:400], cited[:800]])
        return float(v[0] @ v[1])
    except Exception:
        return None                  # 核对是加法，不能因为算不出来就让整轮回答失败


def split_answer(text: str) -> tuple[str, dict[int, str]]:
    """把回答拆成正文和来源条目 {编号: 原文}。来源区从最后一个「来源：」标题开始。"""
    lines = text.splitlines()
    start = next((i for i in range(len(lines) - 1, -1, -1) if _HEAD.match(lines[i])), None)
    if start is None:
        return text, {}
    items = {}
    for line in lines[start + 1:]:
        m = _ITEM.match(line) or _NUM_ITEM.match(line)
        if m:
            items[int(m.group(1))] = m.group(2)
    return "\n".join(lines[:start]), items


def _strip(s: str) -> str:
    return s.strip(" \t`*_《》「」\"'“”‘’()（）:：,，;；、")


def _find_file(raw: str):
    """在资料库里找来源条目指的文件：先按相对路径，再按文件名。"""
    files = list(library.iter_files(library.library_root())) if library.library_root().is_dir() else []
    rels = {library.rel(p): p for p in files}
    text = raw.replace("\\", "/")
    for rel in sorted(rels, key=len, reverse=True):  # 长路径优先，避免短文件名误配
        if rel in text:
            return rel, rels[rel]
    for rel, p in sorted(rels.items(), key=lambda it: -len(it[1].name)):
        if p.name in text or (len(p.stem) >= 4 and p.stem in text):
            return rel, p
    return None, None


def _page_lines(lines: list[str], first: int, last: int) -> tuple[int, int] | None:
    """PDF 的「第 n 页」换算成抽取文本里的行号范围。"""
    marks = [(int(m.group(1)), i) for i, x in enumerate(lines, 1) if (m := _PAGE_MARK.match(x.strip()))]
    start = next((ln for pg, ln in marks if pg == first), None)
    if start is None:
        return None
    after = [ln for pg, ln in marks if pg == last + 1]
    return start, (after[0] - 1 if after else len(lines))


def _covered(ranges: list, a: int, b: int) -> int:
    """[a, b] 行（从 1 开始、闭区间）里有多少行落在已读区间（左闭右开、从 0 开始）内。"""
    return sum(max(0, min(b, hi) - max(a - 1, lo)) for lo, hi in ranges)


def _note_target(raw: str) -> tuple[dict, list[str] | None] | None:
    """来源条目指向笔记时返回 (条目, 正文行)，笔记不存在时正文行为 None；不是笔记返回 None。"""
    m = notes.NOTE_REF.search(raw)
    if not m:
        return None
    name = m.group(1).strip()
    try:
        p = notes.note_path(name)
    except ValueError:            # 名字里只有非法字符：不可能是一篇存在的笔记
        p = None
    if p is None or not p.is_file():
        return {"type": "note", "name": name, "title": name, "status": "missing", "note": "找不到这篇笔记"}, None
    n = notes.info(p)
    return {"type": "note", "key": notes.ref(p.stem), "name": p.stem, "title": n["title"], "source": n["source"]}, notes.body_lines(p)


def locate(raw: str) -> dict:
    """一条来源指向哪里，不管读没读过。引用核对和稿子核对（write/check.py）共用这一份解析。

    返回 {"entry": 条目基本信息}，另外：
    - 网页：entry["type"] == "web"，带 entry["url"]
    - 找不到：entry["status"] == "missing"
    - 文件或笔记："key"（阅读记录里的键）、"lines"（全文行）、"spans"（引用的行段，按书写顺序；没写行号为 None）
    """
    note = _note_target(raw)
    if note:
        entry, lines = note
        if lines is None:
            return {"entry": entry}
        key = entry["key"]
    else:
        url = _URL.search(raw)
        if url:
            u = url.group(0).rstrip(".,;:，。；")
            return {"entry": {"type": "web", "url": u, "title": _strip(raw[:url.start()]) or u}}
        key, path = _find_file(raw)
        if path is None:
            return {"entry": {"type": "file", "title": _strip(raw), "status": "missing", "note": "资料库里找不到这个文件"}}
        lines = library.extract_text(path).splitlines()
        entry = {"type": "file", "path": key, "title": path.name}
    m, pm = _LINES.search(raw), _PAGES.search(raw)
    if m:
        spans = [(int(x), int(y or x)) for x, y in _SPAN.findall(m.group(1))]
    elif pm and (span := _page_lines(lines, int(pm.group(1)), int(pm.group(2) or pm.group(1)))):
        spans = [span]
    else:
        spans = None
    return {"entry": entry, "key": key, "lines": lines,
            "spans": [(min(a, b), max(a, b)) for a, b in spans] if spans else None}


def check_entry(raw: str, coverage: dict, claims: list[str] | None = None) -> dict:
    loc = locate(raw)
    entry = loc["entry"]
    if entry["type"] == "web":
        u = entry["url"]
        read = u in coverage or any(k.rstrip("/") == u.rstrip("/") for k in coverage)
        return {**entry, "status": "verified" if read else "unread",
                "note": "本对话打开过这个网页" if read else "本对话没有打开过这个网页，引用可能来自搜索摘要或记忆"}
    if "lines" not in loc:
        return entry
    key, lines, spans = loc["key"], loc["lines"], loc["spans"]
    what = "笔记" if entry["type"] == "note" else "文件"
    if spans is None:
        cov = coverage.get(key)
        return {**entry, "status": "nolines",
                "note": "没有写行号，无法核对具体位置" + (f"；本对话读过这个{what}" if cov else f"；本对话没有读过这个{what}")}
    where = "、".join(f"{a}-{b}" if a != b else str(a) for a, b in spans)
    entry.update(start=spans[0][0], end=spans[0][1])   # 点角标时跳到第一段
    if len(spans) > 1:
        entry["spans"] = [list(x) for x in spans]
    if any(b > len(lines) or a < 1 for a, b in spans):
        return {**entry, "status": "missing", "note": f"行号超出范围（{what}共 {len(lines)} 行）"}
    ranges = coverage.get(key, {}).get("ranges", [])
    done = sum(_covered(ranges, a, b) for a, b in spans)
    total = sum(b - a + 1 for a, b in spans)
    if done == total:
        entry.update(status="verified", note=f"本对话读过第 {where} 行")
    elif done:
        entry.update(status="partial", note=f"第 {where} 行只读过 {done} 行")
    else:
        entry.update(status="unread", note=f"本对话没有读过第 {where} 行")

    # 读过之后再看「支持不支持」：只对真正读过、且正文标了角标的引用算
    if entry["status"] in ("verified", "partial") and claims:
        # 「[图 n]」占位行和识别文字的首尾标记不算原文：只引了图的，图里的内容是模型看图得来的，没有文字可比，只核对「看过没有」
        cited = "\n".join(line for a, b in spans for line in lines[a - 1:b] if not NOT_TEXT.match(line))
        sim = _support(claims, cited)
        if sim is not None:
            entry["support"] = round(sim, 2)
            if sim < support_threshold():
                entry["status"] = "weak"
                entry["note"] = f"第 {where} 行读过，但和结论关联较弱（{sim:.2f}），可能引错了段落"
            else:
                entry["note"] = f"{entry['note']}；和结论关联 {sim:.2f}"
    return entry


def has_any_citation(text: str) -> bool:
    """回答里有没有任何出处（正文角标或结尾的来源列表）。"""
    body, items = split_answer(text)
    return bool(items) or bool(_CITE.search(body))


def check_answer(text: str, coverage: dict) -> list[dict]:
    """返回按编号排序的核对结果；正文没有任何 [n] 时返回空列表。"""
    body, items = split_answer(text)
    used = sorted({int(n) for n in _CITE.findall(body)})
    if not used and not items:
        return []
    out = []
    for n in sorted(set(used) | set(items)):
        if n not in items:
            out.append({"n": n, "type": "", "title": "", "status": "orphan", "note": "正文引用了这个编号，但来源列表里没有"})
            continue
        claims = _claims(body, n)
        entry = {"n": n, **check_entry(items[n], coverage, claims)}
        if not claims:
            # 正文没标角标时只能说「读过」，不能说它支持了哪句话——界面上要区分这两种情况
            entry["unlinked"] = True
        out.append(entry)
    return out
