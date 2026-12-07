"""稿子：用户在「写作」里写的文章，存成当前项目的 drafts/<名称>.md（见 store.drafts_dir）。

稿子是用户自己的文字，程序只在两种时候替用户改它：「加上出处」和改名。
删除不直接删，移进 drafts/.trash/，误删能捞回来。核对结果另存在 drafts/.check/<名称>.json。
"""

import re
import time
from pathlib import Path

from store import drafts_dir, read_json, write_json

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _clean(name: str) -> str:
    clean = _BAD.sub(" ", name or "").strip().strip(".")[:80]
    if not clean:
        raise ValueError("稿子名为空")
    return clean


def path_of(name: str) -> Path:
    p = (drafts_dir() / f"{_clean(name)}.md").resolve()
    if p.parent != drafts_dir().resolve():
        raise ValueError(f"稿子名不合法：{name}")
    return p


def check_file(name: str) -> Path:
    return drafts_dir() / ".check" / f"{path_of(name).stem}.json"


def _info(p: Path) -> dict:
    text = p.read_text(encoding="utf-8")
    return {"name": p.stem, "chars": len(text), "updated": p.stat().st_mtime}


def all_drafts() -> list[dict]:
    if not drafts_dir().is_dir():
        return []
    return sorted((_info(p) for p in drafts_dir().glob("*.md")), key=lambda d: -d["updated"])


def get(name: str) -> dict:
    p = path_of(name)
    if not p.is_file():
        raise FileNotFoundError(name)
    return {**_info(p), "text": p.read_text(encoding="utf-8")}


def create(title: str = "") -> dict:
    """新建一篇空稿子，绝不覆盖：同名时依次改成「名称 (2)」「名称 (3)」……"""
    base = path_of(title or "未命名稿子").stem
    p, n = path_of(base), 2
    while p.exists():
        p, n = path_of(f"{base} ({n})"), n + 1
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    return get(p.stem)


def save(name: str, text: str) -> dict:
    p = path_of(name)
    if not p.is_file():
        raise FileNotFoundError(name)
    p.write_text(text, encoding="utf-8", newline="")   # 原样保存，不让 Windows 把 \n 换成 \r\n：前端按字符位置定位句子
    return _info(p)


def rename(name: str, new: str) -> dict:
    src, dst = path_of(name), path_of(new)
    if not src.is_file():
        raise FileNotFoundError(name)
    if dst == src:
        return get(src.stem)
    if dst.exists():
        raise ValueError(f"已经有一篇叫「{dst.stem}」的稿子")
    src.replace(dst)
    old_check = check_file(src.stem)
    if old_check.exists():
        old_check.replace(check_file(dst.stem))
    return get(dst.stem)


def delete(name: str) -> None:
    p = path_of(name)
    if not p.is_file():
        raise FileNotFoundError(name)
    trash = drafts_dir() / ".trash"
    trash.mkdir(exist_ok=True)
    p.replace(trash / f"{p.stem}.{time.strftime('%Y%m%d-%H%M%S')}.md")
    check_file(p.stem).unlink(missing_ok=True)


def load_results(name: str) -> dict[str, dict]:
    """核对结果：句子原文 → 结果。按原文对应，改过的句子自然就没有旧结果了。"""
    return read_json(check_file(name), {})


def save_results(name: str, results: dict[str, dict]) -> None:
    f = check_file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    write_json(f, results)
