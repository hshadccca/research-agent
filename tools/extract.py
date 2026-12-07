"""各种文件格式 → 纯文本，以及取出文件里的第 n 张图。

图在文本里留一行「[图 n] 说明」占位：模型从这一行知道这里有张图、该用 view_image 看，
看过之后这一行算「读过」，引用时写这一行的行号，引用核对就和文字一样走 citations.py。
所以「数图」的顺序必须和 load_image 取图的顺序一致——两边共用同一个遍历函数。
"""

import re
from collections.abc import Callable
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
EXTRACTED_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".pptx"} | IMAGE_EXT
WITH_IMAGES = {".pdf", ".docx", ".pptx"} | IMAGE_EXT    # 会有「[图 n]」的格式：只有它们的抽取结果受「识别图中文字」影响
IMAGE_LINE = re.compile(r"^\[图 (\d+)\]")
NOT_TEXT = re.compile(r"^(\[图 \d+\]|〔图 \d+ )")   # 不是原文的行：图的占位行和识别文字的首尾标记
MAX_SHEET_ROWS = 20_000   # 单个工作表最多抽这么多行；再多的表格靠逐行阅读也读不完，写明截断


def image_line(n: int, note: str = "") -> str:
    return f"[图 {n}]" + (f" {note}" if note else "")


def extract(path: Path, ocr: Callable[[bytes], list[str]] | None = None) -> str:
    """文件 → 文本。给了 ocr，就把每张图里识别出的文字写在它的「[图 n]」行下面（见 with_ocr）。"""
    ext = path.suffix.lower()
    if ext == ".pdf":
        text = _pdf_text(path)
    elif ext == ".docx":
        text = _docx_text(path)
    elif ext in (".xlsx", ".xlsm"):
        text = _xlsx_text(path)
    elif ext == ".pptx":
        text = _pptx_text(path)
    elif ext in IMAGE_EXT:
        text = image_line(1, f"图片文件 {path.name}，内容要用 view_image 查看")
    else:
        raise ValueError(f"不支持的格式：{ext}")
    return with_ocr(text, _images(path), ocr) if ocr else text


def ocr_begin(n: int) -> str:
    return f"〔图 {n} 里识别出的文字，可能有错字，要紧处用 view_image 看原图〕"


def ocr_end(n: int) -> str:
    return f"〔图 {n} 的文字到此〕"


def with_ocr(text: str, images: list[Callable[[], bytes]], ocr: Callable[[bytes], list[str]]) -> str:
    """在每行「[图 n]」后面插入图 n 里识别出的文字，前后各一行标记，读的人（和模型）知道这几行是识别的、不是原文排版。

    图号按 _images 取，和 load_image 是同一个遍历，所以识别的就是 view_image 会看到的那张。
    一张图识别失败（例如 EMF 矢量图打不开）不影响其他图，失败原因写在原处。
    """
    out = []
    for line in text.split("\n"):
        out.append(line)
        m = IMAGE_LINE.match(line)
        if not m or not 1 <= int(m.group(1)) <= len(images):
            continue
        n = int(m.group(1))
        try:
            found = ocr(images[n - 1]())
        except Exception as e:
            out.append(f"〔图 {n} 的文字没识别出来：{type(e).__name__}〕")
            continue
        if found:
            out += [ocr_begin(n), *found, ocr_end(n)]
    return "\n".join(out)


def _images(path: Path) -> list[Callable[[], bytes]]:
    """文件里全部的图（按「[图 n]」的顺序），每项是一个取字节的函数——不看的图不解码。"""
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        return [path.read_bytes]
    loaders = {".pdf": _pdf_images, ".docx": _docx_images, ".pptx": _pptx_images}.get(ext)
    return loaders(path) if loaders else []


def load_image(path: Path, n: int) -> bytes:
    """文件里的第 n 张图（从 1 开始）的原始字节。编号和 extract 写进文本的「[图 n]」一一对应。"""
    images = _images(path)
    if not images:
        raise ValueError(f"{path.name} 里没有可以查看的图")
    if not 1 <= n <= len(images):
        raise ValueError(f"{path.name} 里没有图 {n}（共 {len(images)} 张）。图号以 read_document 里的「[图 n]」行为准")
    return images[n - 1]()


# ---------- PDF ----------

def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages, n = [], 0
    for i, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        marks = []
        for _ in _pdf_figures(page):
            n += 1
            marks.append(image_line(n, f"第 {i} 页的图" if text else f"第 {i} 页没有文字层（可能是扫描件），内容在这张图里"))
        pages.append("\n".join([f"[第 {i} 页]", text, *marks]).rstrip())
    return "\n\n".join(pages)


def _pdf_images(path: Path) -> list:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    return [lambda page=page, name=name: page.images[name].data
            for page in reader.pages for name in _pdf_figures(page)]


MIN_FIGURE_PT = 40      # 画出来边长不到这么大（约 1.4 厘米）的是图标、项目符号，不算插图
_TEXT_OPS = (b"Tj", b"TJ", b"'", b'"')


def _mul(m: list[float], ctm: list[float]) -> list[float]:
    """PDF 的 cm 运算：新的变换矩阵 = m × 当前矩阵（[a b c d e f] 行向量写法）。"""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = ctm
    return [a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F]


def _pdf_figures(page) -> list[str]:
    """这一页真正画出来的插图（图像资源名），按绘制顺序。

    不用 page.images：它列的是资源表里的全部图，不少 PDF 让所有页共用一张资源表，
    每页都会列出全文的图（实测一份 17 页的方案每页列出 21 张，真正的插图只有 4 张）。
    所以跟着这一页的绘制指令走，并跳过两类不是插图的图：
    - 有文字的页上铺满整页的图：背景、水印，或者文字已经抽出来了的图层；
    - 画出来很小的图：图标、项目符号。
    没有文字的页上铺满整页的图就是扫描页本身，保留。只看页面直接画的图，表单对象（Form）里嵌的图不展开。
    """
    from math import hypot

    from pypdf.generic import ContentStream
    contents = page.get_contents()
    resources = page.get("/Resources")
    xobjects = resources.get_object().get("/XObject") if resources is not None else None
    if contents is None or xobjects is None:
        return []
    xobjects = xobjects.get_object()
    page_w, page_h = float(page.mediabox.width), float(page.mediabox.height)
    ctm, stack, drawn, has_text = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0], [], [], False
    for operands, op in ContentStream(contents, page.pdf).operations:
        if op == b"q":
            stack.append(ctm)
        elif op == b"Q" and stack:
            ctm = stack.pop()
        elif op == b"cm":
            ctm = _mul([float(x) for x in operands], ctm)
        elif op in _TEXT_OPS:
            has_text = True
        elif op == b"Do" and operands[0] in xobjects:
            if xobjects[operands[0]].get_object().get("/Subtype") == "/Image":
                drawn.append((str(operands[0]), hypot(ctm[0], ctm[1]), hypot(ctm[2], ctm[3])))
    out: list[str] = []
    for name, w, h in drawn:
        full_page = w >= 0.9 * page_w and h >= 0.9 * page_h
        if name in out or min(w, h) < MIN_FIGURE_PT or (full_page and has_text):
            continue
        out.append(name)
    return out


# ---------- Word ----------

_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_DOCPR = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"


def _docx_pictures(d):
    """正文里按出现顺序的图：(段落在正文里的序号, 关系 id, 替代文字)。只看正文段落，和抽文本的遍历一致。

    用序号而不是元素对象来对应：lxml 每次访问都可能给出新的代理对象，id() 和 is 都不可靠。
    """
    for pos, el in enumerate(d.element.body.iterchildren()):
        if el.tag.rsplit("}", 1)[-1] != "p":
            continue
        alts = [x.get("descr") or x.get("title") or "" for x in el.iter(_DOCPR)]
        for k, blip in enumerate(el.iter(_BLIP)):
            rid = blip.get(_EMBED)
            if rid:
                yield pos, rid, (alts[k] if k < len(alts) else "").strip()


def _docx_text(path: Path) -> str:
    """按正文原有顺序输出段落和表格；标题样式的段落加 Markdown 的 # 前缀，供大纲和模型识别结构。"""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(path))
    pics: dict[int, list[str]] = {}
    for n, (pos, _, alt) in enumerate(_docx_pictures(d), 1):
        pics.setdefault(pos, []).append(image_line(n, alt))
    parts = []
    for pos, el in enumerate(d.element.body.iterchildren()):
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(el, d)
            level = _heading_level(para.style.name if para.style is not None else "")
            text = para.text.strip()
            parts.append(("#" * level + " " + text) if level and text else para.text)
            parts.extend(pics.get(pos, []))
        elif tag == "tbl":
            for row in Table(el, d).rows:
                cells = list(dict.fromkeys(c.text.strip() for c in row.cells))  # 合并单元格会重复出现
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _docx_images(path: Path) -> list:
    import docx
    d = docx.Document(str(path))
    return [lambda rid=rid: d.part.related_parts[rid].blob for _, rid, _ in _docx_pictures(d)]


def _heading_level(style: str) -> int:
    """Word/WPS 的标题样式名：Title、Heading 1、标题 1、标题1 等。"""
    s = style.strip().lower()
    if s in ("title", "标题"):
        return 1
    m = re.match(r"^(heading|标题)\s*(\d)$", s)
    return min(int(m.group(2)), 6) if m else 0


# ---------- Excel ----------

def _cell(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "isoformat"):
        s = v.isoformat(sep=" ") if hasattr(v, "hour") else v.isoformat()
        return s.removesuffix(" 00:00:00")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return " ".join(str(v).split())


def _xlsx_text(path: Path) -> str:
    """每个工作表一节，每行一行文本，行首写 Excel 的行号（R12），方便和原表对照。

    单元格取公式的计算结果：模型要读的是数，不是公式。但用程序生成、没在 Excel/WPS 里打开保存过的文件，
    公式没有存计算结果，读出来是空的——空着会被当成「没有数据」，所以这种格子写出公式并标「[未计算]」。
    """
    from openpyxl import load_workbook
    values = load_workbook(str(path), read_only=True, data_only=True)
    formulas = load_workbook(str(path), read_only=True, data_only=False)
    out = []
    try:
        for ws, wf in zip(values.worksheets, formulas.worksheets):
            out.append(f"## 工作表：{ws.title}")
            rows = 0
            for r, (row, frow) in enumerate(zip(ws.iter_rows(values_only=True), wf.iter_rows(values_only=True)), 1):
                cells = [f"{f} [未计算]" if v is None and isinstance(f, str) and f.startswith("=") else _cell(v)
                         for v, f in zip(row, frow)]
                while cells and not cells[-1]:
                    cells.pop()
                if not cells:
                    continue
                if rows >= MAX_SHEET_ROWS:
                    out.append(f"（这个工作表超过 {MAX_SHEET_ROWS} 行，后面的行没有抽取）")
                    break
                out.append(f"R{r}: " + " | ".join(cells))
                rows += 1
            if not rows:
                out.append("（空表）")
            out.append("")
    finally:
        values.close()
        formulas.close()
    return "\n".join(out)


# ---------- PPT ----------

def _slide_shapes(shapes):
    """按从上到下、从左到右的阅读顺序展开形状（组合形状展开成里面的形状）。"""
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    # 纵向按约 0.25 英寸分档：同一行里略有高低的形状仍按从左到右读
    ordered = sorted(shapes, key=lambda s: ((s.top or 0) // 228_600, s.left or 0))
    for s in ordered:
        if s.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _slide_shapes(s.shapes)
        else:
            yield s


def _is_picture(shape) -> bool:
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    return shape.shape_type == MSO_SHAPE_TYPE.PICTURE


def _pptx_text(path: Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(path))
    out, n = [], 0
    for i, slide in enumerate(prs.slides, 1):
        head = slide.shapes.title    # 每次访问都是新对象，比较要用 shape_id
        title = head.text_frame.text.strip() if head is not None and head.has_text_frame else ""
        title_id = head.shape_id if head is not None else None
        out.append(f"## 第 {i} 页" + (f"：{' '.join(title.split())}" if title else ""))
        for s in _slide_shapes(slide.shapes):
            if _is_picture(s):
                n += 1
                out.append(image_line(n, (s.name or "").strip()))
            elif s.has_text_frame and s.shape_id != title_id:
                out.extend(p.text.strip() for p in s.text_frame.paragraphs if p.text.strip())
            elif getattr(s, "has_table", False) and s.has_table:
                for row in s.table.rows:
                    out.append(" | ".join(dict.fromkeys(c.text.strip() for c in row.cells)))
            elif getattr(s, "has_chart", False) and s.has_chart:
                out.extend(_chart_lines(s.chart))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            out.append("备注：" + " ".join(slide.notes_slide.notes_text_frame.text.split()))
        out.append("")
    return "\n".join(out)


def _chart_lines(chart) -> list[str]:
    """图表画出来的数据：每个系列一行「名称：类别=数值」。图表本身是数据，读数比看图准。"""
    title = chart.chart_title.text_frame.text.strip() if chart.has_title and chart.chart_title.has_text_frame else ""
    lines = [f"[图表] {title}".rstrip()]
    plot = chart.plots[0] if len(chart.plots) else None
    if plot is None:
        return lines
    cats = [str(c) for c in plot.categories]
    for series in plot.series:
        pairs = [f"{c}={_cell(v)}" for c, v in zip(cats, series.values)]
        lines.append(f"{series.name}：" + "，".join(pairs))
    return lines


def _pptx_images(path: Path) -> list:
    from pptx import Presentation
    prs = Presentation(str(path))
    return [lambda s=s: s.image.blob
            for slide in prs.slides for s in _slide_shapes(slide.shapes) if _is_picture(s)]
