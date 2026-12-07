"""「写作」的接口：稿子的增删改、逐句核对（流式）、加上出处、找依据·改写、导出 Word。只做参数校验和转发。"""

from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response

from runs import RUNNING, hold, launch
import guard
import store
from write import assist, check, drafts, export

router = APIRouter(prefix="/api/drafts")


def _key(name: str) -> str:
    return f"draft:{drafts.path_of(name).stem}"


def _call(fn, *args):
    """稿子名不合法 → 400，稿子不存在 → 404，正在核对时改动 → 409。"""
    try:
        return fn(*args)
    except FileNotFoundError:
        raise HTTPException(404, "稿子不存在，刷新一下页面") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


def _idle(name: str, action: str) -> None:
    if _call(_key, name) in RUNNING:
        raise HTTPException(409, f"这篇稿子正在核对，等核对结束或先停止，再{action}")


@router.get("")
def list_drafts():
    return drafts.all_drafts()


@router.post("")
def create_draft(body: dict = Body(default={})):
    return _call(drafts.create, str(body.get("title") or ""))


@router.get("/{name}")
def get_draft(name: str):
    """稿子正文 + 每句的位置和核对结果。"""
    return {**_call(check.view, name), "checking": _call(_key, name) in RUNNING}


@router.put("/{name}")
def save_draft(name: str, body: dict = Body(...)):
    _idle(name, "修改")
    if "title" in body:
        return _call(drafts.rename, name, str(body["title"]))
    return _call(drafts.save, name, str(body.get("text", "")))


@router.delete("/{name}")
def delete_draft(name: str):
    _idle(name, "删除")
    _call(drafts.delete, name)
    return {"ok": True}


@router.post("/{name}/check")
def check_draft(name: str, body: dict = Body(default={})):
    """逐句核对。scope：{"mode": "new" | "all" | "range", "start", "end"}，见 check.pick。"""
    _call(drafts.get, name)
    scope = {k: body[k] for k in ("mode", "start", "end") if k in body}
    if scope.get("mode", "new") not in ("new", "all", "range"):
        raise HTTPException(400, "核对范围只能是 new / all / range")
    return launch(_key(name), "这篇稿子已经在核对了", "draft_check",
                  lambda emit, stop: lambda: check.run(name, scope, emit, stop))


@router.post("/{name}/stop")
def stop_check(name: str):
    ev = RUNNING.get(_call(_key, name))
    if ev:
        ev.set()
    return {"ok": bool(ev)}


@router.post("/{name}/cite")
def cite(name: str, body: dict = Body(...)):
    """给有依据的句子加上角标和「来源」。texts：要加的句子原文（核对视图里的 text）。"""
    _idle(name, "加出处")
    texts = body.get("texts")
    if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
        raise HTTPException(400, "texts 要是句子原文的列表")
    added = _call(check.add_citations, name, texts)["added"]
    return {**check.view(name), "added": added}


@router.post("/{name}/suggest")
def suggest(name: str, body: dict = Body(...)):
    """选中的一段：找依据、给改写建议。只读，不改稿子。"""
    with hold(_call(_key, name), "这篇稿子正在核对或找依据，等它结束再试"):
        return _call(assist.suggest, name, str(body.get("text") or ""))


@router.post("/{name}/apply")
def apply_rewrite(name: str, body: dict = Body(...)):
    """把选中的那段换成改写（[P编号] 变成稿子的出处编号）。"""
    _idle(name, "替换")
    try:
        start, end = int(body["start"]), int(body["end"])
        original, rewrite, passages = str(body["original"]), str(body["rewrite"]), body.get("passages") or {}
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "缺少 start、end、original、rewrite") from None
    if not isinstance(passages, dict):
        raise HTTPException(400, "passages 要是对象")
    sel = _call(assist.apply, name, start, end, original, rewrite, passages)
    return {**check.view(name), "selection": sel}


@router.get("/{name}/docx")
def export_docx(name: str, redact: bool | None = None):
    """导出稿子 Word。redact 不传时看设置 export_redact（默认开）：先把敏感信息掩掉。"""
    d = _call(drafts.get, name)
    text = d["text"]
    if redact is None:
        redact = bool(store.load_settings().get("export_redact", True))
    if redact:
        text = guard.mask_text(text)
    data = export.to_docx(d["name"], text)
    filename = quote(f"{d['name']}.docx")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})
