"""网页剪藏：把一个网页的正文存成当前项目的笔记，带上原网址。

存成笔记而不是放进资料库文件夹：资料库是用户的原始文件，研读只读不写（CLAUDE.md 第 5 节）。
笔记本来就参与检索、能被引用（「笔记《名称》 第 x 行」），剪藏进来立刻就是资料。
网址记在笔记的 source 里：导出 Word 的脚注写原网址，同一网址再剪一次直接返回已有的那篇。
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tools import notes, web

TAG = "剪藏"


def normalize(url: str) -> str:
    """同一个网页的不同写法归一：去 utm_*、去末尾斜杠、host 小写、去锚点。"""
    u = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")]
    path = u.path.rstrip("/") or "/"
    return urlunsplit((u.scheme.lower(), u.netloc.lower(), path, urlencode(query), ""))


def find(url: str) -> dict | None:
    """当前项目里剪藏过这个网址的笔记（按归一化后的网址比，避免 ?utm= 之类重复剪）。"""
    target = normalize(url)
    return next((n for n in notes.all_notes() if normalize(n["source"]) == target), None)


def title_of(page: web.Page, url: str) -> str:
    title = re.sub(r"\s+", " ", page.title or "").strip()
    return title[:60] or url.split("//", 1)[-1].split("/", 1)[0]


def clip(url: str) -> tuple[dict, bool]:
    """返回 (笔记信息, 是不是新建的)。抓取走 web.load_page，和 fetch_webpage 同一套出网边界与 Edge 兜底。"""
    url = url.strip()
    if not re.match(r"^https?://", url):
        raise ValueError("只能剪藏 http 或 https 开头的网址")
    existed = find(url)
    if existed:
        return existed, False
    page = web.load_page(url)
    body = (page.main or page.full).strip()
    if not body:
        raise ValueError("这个网页没抽到正文，可能要登录或由脚本渲染。可以在浏览器里另存为 HTML 放进资料库")
    # 正文只放网页内容：网址在 source 里，笔记页显示成「原网页」链接，read_note 的开头也会写出来
    return notes.create(title_of(page, url), body, tags=[TAG], source=url), True
