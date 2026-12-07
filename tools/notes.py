"""笔记：研究笔记，存成当前项目的 notes/<标题>.md（见 store.notes_dir）。

笔记也是检索和引用的对象（见 tools/index.py、citations.py）：它在检索结果和「来源」里写作「笔记《名称》」，
行号只数正文（不含开头的标题、标签那几行），read_note、引用核对、索引、界面预览都用 body_lines 这一份。
"""

import re
import time
from pathlib import Path

from store import notes_dir

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')
MAX_VERSIONS = 30
_STAMP_RE = re.compile(r"^\d{8}-\d{6}-\d{3}(-\d+)?$")
NOTE_REF = re.compile(r"笔记\s*《(.+?)》")   # 「笔记《名称》」：带「笔记」前缀和书名号，和资料库的相对路径区分开


def ref(name: str) -> str:
    """笔记在检索结果、来源和阅读记录里的写法。"""
    return f"笔记《{name}》"


def note_files() -> list[Path]:
    return sorted(notes_dir().glob("*.md"))


def is_note(p: Path) -> bool:
    return p.parent.resolve() == notes_dir().resolve()


def body_lines(p: Path) -> list[str]:
    return parse(p.read_text(encoding="utf-8"))[1].splitlines()


def _history_dir() -> Path:
    """覆盖、删除前的旧内容存在这里。放在子目录里，all_notes() 的 *.md 不会扫到。"""
    return notes_dir() / ".history"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


# ---------- 历史版本 ----------

def _stamp() -> str:
    """版本号：定宽的「日期-时分秒-毫秒」，按字符串排序就是时间先后。秒和毫秒取自同一个时刻，跨秒时才不会倒序。"""
    now = time.time()
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"


def _history_files(stem: str) -> list[Path]:
    """某个笔记的全部历史版本，新的在后。按文件名前缀找，避免 glob 把 [ ] 当通配符。

    按版本号排序，不按修改时间也不按整个文件名：Windows 上时钟精度约 15 毫秒，连续几次保存
    会落在同一个毫秒、只靠 -1/-2 后缀区分；而整个文件名比较时 `.md` 的点排在 `-` 后面，
    不带后缀的那一版会被排成最新。
    """
    if not _history_dir().is_dir():
        return []
    prefix = stem + "."
    items = [f for f in _history_dir().iterdir()
             if f.is_file() and f.name.startswith(prefix) and f.name.endswith(".md")
             and _STAMP_RE.match(f.name[len(prefix):-3])]
    return sorted(items, key=lambda f: _stamp_order(f.name[len(prefix):-3]))


def _stamp_order(stamp: str) -> tuple[str, int]:
    """版本号 → 排序键：先比「日期-时分秒-毫秒」，同一毫秒再比后缀序号。"""
    base, _, n = stamp[:19], stamp[19:20], stamp[20:]
    return base, int(n) if n else 0


def _next_stamp(stem: str) -> str:
    """新版本的版本号：一定排在已有的最新一版之后。

    Windows 时钟约 15 毫秒才走一格，连着几次保存常落在同一毫秒，这时接着最新一版的后缀往下排（-1、-2…）。
    后缀必须接在最新那一版的号上，不能重新读时钟：读第二次时钟可能走了一格，
    得到「516-1」，下一版又读到 516、不带后缀的「516」反而排到它前面——最新一版就被认成了旧的。
    """
    base, n = _stamp(), 0
    files = _history_files(stem)
    if files:
        last = _stamp_order(files[-1].name[len(stem) + 1:-3])
        if (base, 0) <= last:   # 同一毫秒（或时钟往回调了）：接着最新一版排
            base, n = last[0], last[1] + 1
    return base + (f"-{n}" if n else "")


def _backup(p: Path) -> str | None:
    """把文件当前内容存进 .history/，返回版本号。文件不存在就什么也不做。"""
    if not p.is_file():
        return None
    _history_dir().mkdir(parents=True, exist_ok=True)
    stamp = _next_stamp(p.stem)
    target = _history_dir() / f"{p.stem}.{stamp}.md"
    target.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    files = _history_files(p.stem)
    for old in files[:-MAX_VERSIONS]:
        old.unlink(missing_ok=True)
    return stamp


def versions(name: str) -> list[dict]:
    """历史版本列表，新的在前。stamp 就是恢复时要传的版本号。

    时间精确到毫秒：连续几次保存常落在同一秒里，只显示到秒的话两行看起来一模一样。
    """
    stem = note_path(name).stem
    items = []
    for f in reversed(_history_files(stem)):
        stamp = f.name[len(stem) + 1:-3]
        mtime = f.stat().st_mtime
        ms = stamp.rsplit("-", 1)[-1]
        saved = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))
        saved += f".{ms}" if ms.isdigit() and len(ms) == 3 else ""
        items.append({"stamp": stamp, "size": f.stat().st_size, "saved": saved})
    return items


def restore(name: str, stamp: str) -> dict:
    """恢复到一个历史版本。恢复前先把当前内容也备份，所以恢复本身也能反悔。"""
    if not _STAMP_RE.match(stamp or ""):
        raise ValueError(f"版本号不合法：{stamp}")
    p = note_path(name)
    src = _history_dir() / f"{p.stem}.{stamp}.md"
    if not src.is_file():
        raise ValueError(f"找不到版本 {stamp}，先刷新历史版本列表")
    _backup(p)
    p.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return info(p)


def delete(name: str) -> bool:
    """删除笔记。删之前留一份历史，误删还能从 .history/ 里捞回来。"""
    p = note_path(name)
    if not p.exists():
        return False
    _backup(p)
    p.unlink()
    return True


def note_path(name: str) -> Path:
    clean = _BAD.sub(" ", name).strip().strip(".")[:80]
    if not clean:
        raise ValueError("笔记名为空")
    p = (notes_dir() / f"{clean}.md").resolve()
    if p.parent != notes_dir().resolve():
        raise ValueError(f"笔记名不合法：{name}")
    return p


def parse(text: str) -> tuple[dict, str]:
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n?", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        text = text[m.end():]
    meta["tags"] = [t.strip() for t in meta.get("tags", "").split(",") if t.strip()]
    return meta, text.lstrip("\n")


def render(title: str, tags: list[str], created: str, body: str, source: str = "") -> str:
    """source：剪藏的网页地址。改正文、改标签时都要原样带上，否则剪藏就丢了出处。"""
    src = f"source: {source}\n" if source else ""
    return (f"---\ntitle: {title}\ntags: {', '.join(tags)}\ncreated: {created}\n"
            f"updated: {_now()}\n{src}---\n\n{body.strip()}\n")


def info(p: Path) -> dict:
    meta, body = parse(p.read_text(encoding="utf-8"))
    return {"name": p.stem, "title": meta.get("title") or p.stem, "tags": meta["tags"],
            "created": meta.get("created", ""), "updated": meta.get("updated", ""), "source": meta.get("source", ""),
            "excerpt": re.sub(r"[#>*`\-\[\]]+", "", body)[:140].strip(), "body": body}


def all_notes() -> list[dict]:
    items = [info(p) for p in notes_dir().glob("*.md")]
    return sorted(items, key=lambda n: n["updated"], reverse=True)


def create(title: str, body: str, tags: list[str] | None = None, source: str = "") -> dict:
    """新建一篇笔记，绝不覆盖：同名已存在时依次改名为「标题 (2)」「标题 (3)」……"""
    base = note_path(title).stem
    p, n = note_path(base), 2
    while p.exists():
        p, n = note_path(f"{base} ({n})"), n + 1
    p.write_text(render(title.strip(), tags or [], _now(), body, source), encoding="utf-8")
    return info(p)


def write_body(name: str, body: str) -> dict:
    """界面里手动编辑笔记正文时用，保留标题、标签和创建时间。"""
    p = note_path(name)
    old = info(p) if p.exists() else {"title": name, "tags": [], "created": _now(), "source": ""}
    _backup(p)
    p.write_text(render(old["title"], old["tags"], old["created"], body, old["source"]), encoding="utf-8")
    return info(p)


# ---------- 工具 ----------

def citation_problems(content: str, coverage: dict) -> list[dict]:
    """笔记正文里没读过 / 找不到 / 只有角标没有来源的引用。没写「来源：」的短笔记不算。

    只在有「来源：」区时检查：随手记一条结论不该被硬拦；写了来源就要对得上。
    """
    import citations
    _, items = citations.split_answer(content)
    if not items:
        return []
    return [c for c in citations.check_answer(content, coverage or {})
            if c["status"] in ("unread", "missing", "orphan", "nolines")]


def save_note(title: str, content: str, tags: list[str] | None = None,
              coverage: dict | None = None, pii_map: dict | None = None) -> tuple[str, dict]:
    if pii_map:                       # token 模式：占位符换回原文再落盘，笔记里不能存 [PHONE_1]
        import guard
        content = guard.rehydrate_text(content, pii_map)
    p = note_path(title)
    existed = p.exists()
    old = info(p) if existed else {"created": _now(), "source": ""}
    # 同样内容再存一次：不写盘、不留历史（幂等）
    if existed and old["body"].strip() == content.strip() and (old.get("tags") or []) == (tags or []):
        return (f"笔记「{p.stem}」内容没有变化，未重复保存。",
                {"summary": "内容未变", "note": {"name": p.stem, "title": title.strip()}})
    if coverage is not None:
        bad = citation_problems(content, coverage)
        if bad:
            marks = "、".join(f"[{c['n']}]" for c in bad)
            raise ValueError(f"有 {len(bad)} 条结论没法核对出处（{marks}）："
                             "先用 read_document / read_note 读到原文、在「来源：」里写上读过的位置，再保存")
    _backup(p)  # 覆盖前留旧版本：助手自己改笔记也不能悄悄毁掉用户的内容
    p.write_text(render(title.strip(), tags or [], old["created"], content, old["source"]), encoding="utf-8")
    verb = "已更新" if existed else "已保存"
    tail = "（旧版本已保存在笔记历史里）" if existed else ""
    return (f"{verb}笔记「{p.stem}」（{len(content)} 字）{tail}",
            {"summary": verb, "note": {"name": p.stem, "title": title.strip()}})


def list_notes(query: str = "") -> tuple[str, dict]:
    notes = all_notes()
    q = query.strip().lower()
    if q:
        notes = [n for n in notes if q in n["title"].lower() or q in n["body"].lower()
                 or any(q in t.lower() for t in n["tags"])]
    if not notes:
        return "没有笔记" + (f"包含「{query}」" if q else ""), {"summary": "0 篇"}
    lines = [f"共 {len(notes)} 篇笔记："]
    for n in notes[:100]:
        tags = f" #{' #'.join(n['tags'])}" if n["tags"] else ""
        lines.append(f"- {n['name']}（更新于 {n['updated']}）{tags}：{n['excerpt'][:60]}")
    return "\n".join(lines), {"summary": f"{len(notes)} 篇"}


def read_note(name: str, start_line: int = 1, max_lines: int = 400) -> tuple[str, dict]:
    m = NOTE_REF.fullmatch(name.strip())   # 检索结果里写的是「笔记《名称》」，照抄过来也认
    p = note_path(m.group(1) if m else name)
    if not p.exists():
        return f"Error: 没有名为「{name}」的笔记，先用 list_notes 查看", {"summary": "不存在"}
    n = info(p)
    lines = body_lines(p)
    start = max(1, int(start_line))
    count = max(1, min(int(max_lines), 400))
    chunk = lines[start - 1:start - 1 + count]
    end = start + len(chunk) - 1
    tags = f"，标签：{'、'.join(n['tags'])}" if n["tags"] else ""
    src = f"，剪藏自网页 {n['source']}" if n["source"] else ""
    head = (f"{ref(p.stem)}（标题：{n['title']}{tags}{src}，更新于 {n['updated']}）"
            f"  第 {start}-{end} 行 / 共 {len(lines)} 行")
    body = "\n".join(f"{i}: {ln}" for i, ln in enumerate(chunk, start))
    tail = f"\n…未读完，继续请用 start_line={end + 1}" if end < len(lines) else "\n（已到文末）"
    meta = {"summary": f"第 {start}-{end} 行 / 共 {len(lines)} 行",
            "sources": [{"type": "note", "key": ref(p.stem), "name": p.stem, "title": n["title"]}],
            "read": {"key": ref(p.stem), "start": start, "end": end, "total": len(lines), "unit": "行"}}
    return f"{head}\n{body}{tail}", meta


def edit_note(name: str, old_text: str, new_text: str) -> tuple[str, dict]:
    p = note_path(name)
    if not p.exists():
        return f"Error: 没有名为「{name}」的笔记", {"summary": "不存在"}
    n = info(p)
    if old_text not in n["body"]:
        return f"Error: 笔记「{name}」里找不到要替换的原文，先 read_note 确认", {"summary": "原文不匹配"}
    body = n["body"].replace(old_text, new_text, 1)
    _backup(p)
    p.write_text(render(n["title"], n["tags"], n["created"], body, n["source"]), encoding="utf-8")
    return f"已修改笔记「{name}」", {"summary": "已修改", "note": {"name": p.stem, "title": n["title"]}}
