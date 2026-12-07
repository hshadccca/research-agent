"""给模型用的工具：定义（TOOLS）、分发（HANDLERS）、中文名（LABELS）、可并行的工具、界面上显示的参数。

加一个工具要在这里四处一起登记，见 CLAUDE.md 第 4 节；循环本身在 agent.py，不用改。
"""

from tools import images, library, notes, search, web

S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}  # noqa: E731
STR = {"type": "string"}
INT = {"type": "integer"}

TOOLS = [
    {"name": "update_plan",
     "description": "列出或更新研究计划。复杂问题开始前先列 3-6 步，每完成一步就更新状态。",
     "input_schema": S({"items": {"type": "array", "items": S({
         "text": STR, "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}},
         ["text", "status"])}}, ["items"])},
    {"name": "list_library", "description": "列出资料库里的文件（相对路径、大小、修改日期）。",
     "input_schema": S({"subdir": {"type": "string", "description": "子文件夹，留空为整个资料库"}})},
    {"name": "search_library",
     "description": "检索资料库所有文件（含 pdf/docx/xlsx/pptx 正文）和本项目的笔记，关键词与语义混合，返回最相关的段落（文件 + 行号 + 摘录）。"
                    "可以直接用一句话描述要找的内容，也可以给几个用空格分开的短关键词；一次不中就换说法再搜。",
     "input_schema": S({"query": STR, "max_results": {"type": "integer", "description": "返回段落数，默认 8，最多 20"}},
                       ["query"])},
    {"name": "document_outline",
     "description": "查看资料库里一个文件的结构：总行数、字数、页数和章节标题（带行号）。"
                    "长文档（几百行以上）先看大纲，再按章节用 read_document 阅读。",
     "input_schema": S({"path": {"type": "string", "description": "资料库内相对路径"}}, ["path"])},
    {"name": "read_document", "description": "按行阅读资料库里的一个文件，每次最多 400 行。结果末尾会注明本对话已读过该文件的比例。",
     "input_schema": S({"path": {"type": "string", "description": "资料库内相对路径"},
                        "start_line": INT, "max_lines": INT}, ["path"])},
    {"name": "view_image",
     "description": "看资料库文件里的一张图。文档里的「[图 n] …」行代表一张图：PDF 的扫描页和插图、Word/PPT 里的图、"
                    "单独的图片文件（只有图 1）。架构图、流程图、表格截图里的内容只有看过才能说。"
                    "结果会给出引用这张图时要写的行号。",
     "input_schema": S({"path": {"type": "string", "description": "资料库内相对路径"},
                        "image": {"type": "integer", "description": "图号，即「[图 n]」里的 n，默认 1"},
                        "question": {"type": "string", "description": "想从图里弄清什么（交给识图模型时用得上）"}},
                       ["path"])},
    {"name": "web_search", "description": "联网搜索，返回标题、链接、站点和摘要。结果里会注明用的是哪个搜索服务以及怎么搜效果好。",
     "input_schema": S({"query": STR, "count": INT}, ["query"])},
    {"name": "fetch_webpage",
     "description": "打开网页读正文，长网页用 start 分段读。默认只抽取文章主体（去掉导航、推荐、页脚）；"
                    "主体内容明显不对、缺了要找的部分，或页面本身是列表页、首页时，用 full_page=true 读整页文本。",
     "input_schema": S({"url": STR, "start": INT, "max_chars": INT,
                        "full_page": {"type": "boolean", "description": "读整页文本而不是文章主体，默认 false"}},
                       ["url"])},
    {"name": "save_note",
     "description": "把研究结果保存为 Markdown 笔记；同名笔记会被覆盖更新。正文里保留来源。",
     "input_schema": S({"title": STR, "content": STR, "tags": {"type": "array", "items": STR}},
                       ["title", "content"])},
    {"name": "list_notes", "description": "列出已保存的笔记，可按关键词过滤。",
     "input_schema": S({"query": STR})},
    {"name": "read_note",
     "description": "按行阅读一篇笔记（行号只数正文），每次最多 400 行。检索结果里的「笔记《名称》」用它读；引用笔记时写这里返回的行号。",
     "input_schema": S({"name": {"type": "string", "description": "笔记名，即「笔记《名称》」里的名称"},
                        "start_line": INT, "max_lines": INT}, ["name"])},
    {"name": "edit_note", "description": "把笔记里的一段原文精确替换为新文本（只替换第一处）。",
     "input_schema": S({"name": STR, "old_text": STR, "new_text": STR}, ["name", "old_text", "new_text"])},
]

LABELS = {
    "update_plan": "更新计划", "list_library": "浏览资料库", "search_library": "检索资料库",
    "document_outline": "查看大纲", "read_document": "阅读文档", "view_image": "看图", "web_search": "联网搜索", "fetch_webpage": "打开网页",
    "save_note": "保存笔记", "list_notes": "查看笔记", "read_note": "阅读笔记", "edit_note": "修改笔记",
}


def _plan(items: list) -> tuple[str, dict]:
    done = sum(1 for it in items if it.get("status") == "completed")
    text = "\n".join({"completed": "[x]", "in_progress": "[>]"}.get(it.get("status"), "[ ]")
                     + " " + it.get("text", "") for it in items)
    return f"计划已更新（{done}/{len(items)}）：\n{text}", {"summary": f"{done}/{len(items)}", "plan": items}


HANDLERS = {
    "update_plan": _plan,
    "list_library": library.list_library,
    "search_library": search.search_library,
    "document_outline": library.document_outline,
    "read_document": library.read_document,
    "view_image": images.view_image,
    "web_search": web.web_search,
    "fetch_webpage": web.fetch_webpage,
    "save_note": notes.save_note,
    "list_notes": notes.list_notes,
    "read_note": notes.read_note,
    "edit_note": notes.edit_note,
}


# 只读、互不影响的工具可以并行；会写数据的（笔记、计划）按模型给出的顺序执行
PARALLEL_SAFE = {"list_library", "search_library", "document_outline", "read_document", "view_image",
                 "web_search", "fetch_webpage", "list_notes", "read_note"}


def tool_detail(name: str, args: dict) -> str:
    if name in ("search_library", "web_search"):
        return args.get("query", "")
    if name == "document_outline":
        return args.get("path", "")
    if name == "read_document":
        start = args.get("start_line")
        return args.get("path", "") + (f" · 第 {start} 行起" if start and start > 1 else "")
    if name == "view_image":
        return f"{args.get('path', '')} · 图 {args.get('image') or 1}"
    if name == "fetch_webpage":
        return args.get("url", "") + (" · 整页" if args.get("full_page") else "")
    if name in ("save_note", "read_note", "edit_note"):
        return args.get("title") or args.get("name", "")
    if name == "list_library":
        return args.get("subdir", "")
    if name == "list_notes":
        return args.get("query", "")
    return ""
