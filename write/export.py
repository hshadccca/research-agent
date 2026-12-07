"""导出：稿子和对话导出 Word（正文里的 [n] 变成脚注，脚注写出处：PDF 换成页码，并附一小段原文），对话也能导出 Markdown。

python-docx 不支持脚注，这里自己加一个 footnotes 部件：Word 和 WPS 都要求里面先有 id 为 -1、0 的两条分隔符脚注。
「来源：」那一节不进正文——它的内容都在脚注里了。
"""

import io
import re
from xml.sax.saxutils import escape

from docx import Document
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

import citations
from tools.extract import NOT_TEXT

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_INLINE = re.compile(r"(\*\*.+?\*\*|`[^`\n]+`|\[\d{1,2}\])")
_MARKS = re.compile(r"\*\*(.+?)\*\*|`([^`\n]+)`")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d+(?:[.)]\s+|、\s*)(.*)$")   # 「3.5 亿」不是列表
_PAGE_MARK = re.compile(r"^\[第 (\d+) 页\]$")
SNIPPET = 60


def _page_of(lines: list[str], line: int) -> int | None:
    """PDF 抽取文本里某一行属于第几页（往前找最近的「[第 n 页]」）。"""
    for i in range(min(line, len(lines)), 0, -1):
        m = _PAGE_MARK.match(lines[i - 1].strip())
        if m:
            return int(m.group(1))
    return None


def plain(text: str) -> str:
    """去掉 Markdown 的加粗和行内代码记号：Word 里没有这些写法，留着就是一堆 ** 和反引号。"""
    return _MARKS.sub(lambda m: m.group(1) or m.group(2), text)


def footnote_text(raw: str) -> str:
    """一条「来源」写成给读者看的脚注：读者手里没有研读的行号，所以 PDF 写页码，其余附上一小段原文。"""
    loc = citations.locate(raw)
    e = loc["entry"]
    if e["type"] == "web":
        return f"{e['title']}，{e['url']}" if e["title"] != e["url"] else e["url"]
    if not loc.get("spans"):
        return plain(raw).strip()
    lines, spans = loc["lines"], loc["spans"]
    name = f"笔记《{e['name']}》" if e["type"] == "note" else f"《{e['title']}》"
    if e.get("source"):   # 剪藏的网页：读者要的是原网址，不是研读里的笔记名
        name = f"《{e['title']}》，{e['source']}"
    where = ""
    if e["type"] == "file" and e["path"].lower().endswith(".pdf"):
        pages = sorted({p for a, b in spans for p in (_page_of(lines, a), _page_of(lines, b)) if p})
        if pages:
            where = f"第 {pages[0]} 页" if len(pages) == 1 else f"第 {pages[0]}-{pages[-1]} 页"
    cited = " ".join(x.strip() for a, b in spans for x in lines[a - 1:b]
                     if x.strip() and not NOT_TEXT.match(x) and not _PAGE_MARK.match(x.strip()))
    snippet = cited[:SNIPPET] + ("…" if len(cited) > SNIPPET else "")
    return f"{name}{where}" + (f"：“{snippet}”" if snippet else "")


def _fonts(doc) -> None:
    """中文稿件的字体：正文宋体小四，标题黑体、黑色（默认模板的标题是蓝色 Calibri）。"""
    def setf(style, east: str, size: float | None = None):
        style.font.name = "Times New Roman"
        style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), east)
        if size:
            style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
    setf(doc.styles["Normal"], "宋体", 12)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        setf(doc.styles[name], "黑体")


class _Footnotes:
    """攒脚注，最后一次性写成 footnotes.xml。"""

    def __init__(self):
        self.items: list[str] = []

    def add(self, text: str) -> int:
        self.items.append(text)
        return len(self.items)

    def xml(self) -> bytes:
        sep = (f'<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
               f'<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
        notes = "".join(
            f'<w:footnote w:id="{i}"><w:p><w:r><w:rPr><w:vertAlign w:val="superscript"/><w:sz w:val="18"/></w:rPr>'
            f'<w:footnoteRef/></w:r><w:r><w:rPr><w:sz w:val="18"/></w:rPr><w:t xml:space="preserve"> {escape(t)}</w:t></w:r></w:p></w:footnote>'
            for i, t in enumerate(self.items, 1))
        return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{W}">{sep}{notes}</w:footnotes>'.encode("utf-8")


def _runs(paragraph, text: str, sources: dict[int, str], fns: _Footnotes, cache: dict[int, str]) -> None:
    for piece in _INLINE.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            paragraph.add_run(piece[2:-2]).bold = True
            continue
        if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:   # 行内代码（多是文件名）：去掉反引号
            paragraph.add_run(piece[1:-1])
            continue
        m = re.fullmatch(r"\[(\d{1,2})\]", piece)
        if m and int(m.group(1)) in sources:
            n = int(m.group(1))
            if n not in cache:
                cache[n] = footnote_text(sources[n])
            fid = fns.add(cache[n])
            paragraph._p.append(parse_xml(
                f'<w:r xmlns:w="{W}"><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteReference w:id="{fid}"/></w:r>'))
            continue
        paragraph.add_run(piece)


def _new_doc(title: str):
    doc = Document()
    _fonts(doc)
    doc.add_heading(title, 0)
    return doc


_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _add_table(doc, rows: list[str], sources, fns, cache) -> None:
    """Markdown 表格写成 Word 表格：第二行是「|---|---|」分隔线时，第一行当表头加粗。单元格里的 [n] 照样变脚注。"""
    header = len(rows) > 1 and _TABLE_RULE.match(rows[1])
    data = [_cells(r) for i, r in enumerate(rows) if not (header and i == 1)]
    width = max(len(r) for r in data)
    table = doc.add_table(rows=len(data), cols=width)
    table.style = "Table Grid"
    # 列宽按每列最长的内容分：默认等分时，长文字挤在窄列里一行只排几个字
    sec = doc.sections[-1]
    usable = sec.page_width - sec.left_margin - sec.right_margin
    longest = [max(6, min(60, max(len(r[j]) if j < len(r) else 0 for r in data))) for j in range(width)]
    table.autofit = False
    for j, n in enumerate(longest):
        w = int(usable * n / sum(longest))
        table.columns[j].width = w
        for cell in table.columns[j].cells:
            cell.width = w
    for i, row in enumerate(data):
        for j in range(width):
            para = table.cell(i, j).paragraphs[0]
            _runs(para, row[j] if j < len(row) else "", sources, fns, cache)
            if header and i == 0:
                for run in para.runs:
                    run.bold = True
    doc.add_paragraph()


def _add_body(doc, text: str, fns: _Footnotes, top: int = 1) -> None:
    """把一段带「来源：」的回答或稿子写进文档。每段的 [n] 只指向它自己的来源；脚注编号在整份文档里接着排。
    top：回答里的标题最高到几级（对话里每一问已占了一级标题，回答的 # 和 ## 都从二级起）。"""
    body, sources = citations.split_answer(text)
    cache: dict[int, str] = {}
    lines = body.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        if _TABLE_ROW.match(line):        # 连着的几行「| … |」是一张表
            rows = [line]
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                rows.append(lines[i])
                i += 1
            _add_table(doc, rows, sources, fns, cache)
        elif m := _HEADING.match(line.strip()):
            _runs(doc.add_heading("", min(max(len(m.group(1)), top), 3)), m.group(2), sources, fns, cache)
        elif m := _BULLET.match(line):
            _runs(doc.add_paragraph(style="List Bullet"), m.group(1), sources, fns, cache)
        elif m := _NUMBER.match(line):
            _runs(doc.add_paragraph(style="List Number"), m.group(1), sources, fns, cache)
        else:
            _runs(doc.add_paragraph(), line.strip(), sources, fns, cache)


def _save(doc, fns: _Footnotes) -> bytes:
    if fns.items:
        part = Part(PackURI("/word/footnotes.xml"), CT.WML_FOOTNOTES, fns.xml(), doc.part.package)
        doc.part.relate_to(part, RT.FOOTNOTES)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def to_docx(title: str, text: str) -> bytes:
    doc, fns = _new_doc(title), _Footnotes()
    _add_body(doc, text, fns)
    return _save(doc, fns)


# ---------- 对话 ----------

def chat_turns(display: list[dict]) -> list[tuple[str, str]]:
    """对话的界面记录 → [(问题, 最终答案)]。答案按复制、存笔记的同一口径（disp["answer"]）；
    出错、停止、没写出回答的轮次也照实写上，导出的记录和界面上看到的一致。"""
    turns, question = [], ""
    for d in display:
        if d["kind"] == "user":
            question = d["text"]
            continue
        answer = d.get("answer", "")
        if d.get("stopped"):
            answer += "\n\n（这一轮被停止了）"
        if d.get("error"):
            answer += f"\n\n（这一轮出错：{d['error']}）"
        turns.append((question, answer.strip() or "（没有写出回答）"))
    return turns


def chat_markdown(title: str, turns: list[tuple[str, str]]) -> str:
    parts = [f"# {title}"]
    for q, a in turns:
        quoted = "\n".join(f"> {line}" for line in q.splitlines())
        parts.append(f"---\n\n**问**\n\n{quoted}\n\n**答**\n\n{a}")
    return "\n\n".join(parts) + "\n"


def chat_docx(title: str, turns: list[tuple[str, str]]) -> bytes:
    """每一问做成一级标题，回答里的标题从二级起；每条回答的 [n] 变成脚注。"""
    doc, fns = _new_doc(title), _Footnotes()
    for q, a in turns:
        doc.add_heading(" ".join(q.split()), 1)
        _add_body(doc, a, fns, top=2)
    return _save(doc, fns)
