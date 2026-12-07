"""看图：把资料库文件里的第 n 张图交给模型看。

默认把图直接放进工具结果，由对话用的模型自己看（实测百炼 qwen3.8-max 可以，一张图约 2.5 秒）。
对话模型看不了图时（例如纯文本模型），设置里填「识图模型」：改由它把图写成文字再交回来。
"""

import base64
import io
from pathlib import Path

import modelapi
from store import load_settings
from tools import extract, library

MAX_SIDE = 1600          # 长边压到这么大：再大模型也看不出更多，只是更费 token


def prepare(raw: bytes) -> tuple[str, str]:
    """任意格式的图 → (media_type, base64)。有透明或调色板的存 PNG（线条图、截图更清楚），其余存 JPEG。"""
    from PIL import Image, UnidentifiedImageError
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ValueError("这张图的格式打不开（常见于 Word 里的 EMF/WMF 矢量图）。"
                         "告诉用户这张图看不了，可以截图另存成 PNG 放进资料库") from e
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    if img.mode in ("P", "PA", "LA", "RGBA", "1", "L"):
        img.convert("RGBA").save(buf, "PNG", optimize=True)
        media = "image/png"
    else:
        img.convert("RGB").save(buf, "JPEG", quality=85)
        media = "image/jpeg"
    return media, base64.b64encode(buf.getvalue()).decode("ascii")


def find_image_line(lines: list[str], n: int) -> int:
    """「[图 n]」占位行的行号；引用和「读过」都落在这一行。"""
    for i, line in enumerate(lines, 1):
        m = extract.IMAGE_LINE.match(line)
        if m and int(m.group(1)) == n:
            return i
    total = sum(1 for x in lines if extract.IMAGE_LINE.match(x))
    raise ValueError(f"这个文件里没有图 {n}（共 {total} 张）。图号以 read_document 结果里的「[图 n]」行为准")


VISION_PROMPT = ("这是用户资料里的一张图。先照抄图中的全部文字（表格保留行列关系），"
                 "再说明图的结构和要点：流程图写出每一步和箭头的先后、分支条件；架构图写出各部分和它们之间的连接；"
                 "统计图写出坐标轴、各项数值和趋势。不要猜图里没有的内容。")


def describe(media: str, data: str, question: str) -> str:
    """用设置里的识图模型把图写成文字。"""
    s = load_settings()
    client = modelapi.client(s, timeout=120, max_retries=1)
    ask = VISION_PROMPT + (f"\n用户这次关心的是：{question}" if question else "")
    msg = client.messages.create(model=s["vision_model"].strip(), max_tokens=3000, messages=[{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}},
        {"type": "text", "text": ask}]}])
    return "".join(b.text for b in msg.content if b.type == "text").strip()


def view_image(path: str, image: int = 1, question: str = "") -> tuple[str, dict]:
    p: Path = library.resolve(path)
    if not p.is_file():
        return f"Error: 文件不存在：{path}", {"summary": "文件不存在"}
    lines = library.extract_text(p).splitlines()
    n = int(image)
    line = find_image_line(lines, n)
    media, data = prepare(extract.load_image(p, n))
    rel = library.rel(p)
    cite = f"引用这张图里的内容时，来源写：{rel} 第 {line} 行"
    meta = {"summary": f"图 {n} · 第 {line} 行",
            "sources": [{"type": "file", "path": rel, "title": p.name}],
            "read": {"key": rel, "start": line, "end": line, "total": len(lines), "unit": "行"}}
    vision_model = (load_settings().get("vision_model") or "").strip()
    if vision_model:
        text = describe(media, data, question)
        return f"{rel} 的图 {n}（第 {line} 行），由识图模型 {vision_model} 转成的文字：\n{text}\n\n{cite}", meta
    meta["image"] = {"media_type": media, "data": data}
    return f"{rel} 的图 {n}（第 {line} 行）在下面。{cite}", meta
