"""拖进对话框的文件：存进当前项目资料库的「拖进来的」子文件夹，之后和资料库里别的文件一样能读、能检索、能引用。

资料库是用户自己的文件夹，研读从不改、不删里面的文件；这是唯一往里写的地方，而且只在用户亲手拖文件进来时，
只写这一个子文件夹，同名不覆盖（另起「名字 (1).pdf」）。不另设一个研读私有的附件区：那样读、检索、引用核对、
右侧预览、最近进来都要再认一种位置，而放进资料库，这些全部照旧。
"""

from collections.abc import AsyncIterable
from pathlib import Path

from tools import library

DROP_DIR = "拖进来的"
MAX_BYTES = 200 * 1024 * 1024


def target_for(name: str) -> Path:
    """要存到哪里。文件名只取最后一段（防「../」），格式必须是研读读得了的，同名就往后编号。"""
    base = Path(name.replace("\\", "/")).name.strip()
    if not base or base.startswith((".", "~$")):
        raise ValueError("文件名不对，换个名字再拖进来")
    ext = Path(base).suffix.lower()
    if ext not in library.SUPPORTED:
        raise ValueError(f"研读读不了 {ext or '没有扩展名的'} 文件。能读 PDF、Word、Excel、PPT、Markdown、TXT、网页、图片和常见代码文件")
    root = library.library_root()
    if not root.is_dir():
        raise ValueError("当前项目的资料库文件夹不存在，先在「项目设置」里选好")
    stem, n = Path(base).stem, 0
    while (p := library.resolve(f"{DROP_DIR}/{stem}{f' ({n})' if n else ''}{ext}")).exists():
        n += 1
    return p


async def save(name: str, chunks: AsyncIterable[bytes]) -> str:
    """边收边写，返回资料库里的相对路径（引用、read_document 都用它）。
    超过上限、是空文件、传到一半断了，都把写了一半的文件删掉——资料库里不能留半个文件。"""
    target = target_for(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with open(target, "xb") as f:   # x：万一同名文件刚好在这一瞬间出现，也绝不覆盖
            async for chunk in chunks:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB，太大了。可以直接放进资料库文件夹")
                f.write(chunk)
        if size == 0:
            raise ValueError("文件是空的")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return library.rel(target)
