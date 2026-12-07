"""「资料自动进来」的接口：资料库最近进来的文件、识别图中文字的状态、网页剪藏、拖进对话框的文件。只做参数校验和转发。"""

import httpx
from fastapi import APIRouter, Body, HTTPException, Request

from intake import clip, drop
from intake.watch import WATCHER
from runs import hold
from tools import ocr
from tools.index import INDEXER

router = APIRouter(prefix="/api/intake")


@router.get("")
def intake_status():
    ok, reason = ocr.available()
    return {**WATCHER.status(), "ocr": {"available": ok, "reason": reason, "enabled": ocr.enabled()}}


@router.post("/read")
def intake_read():
    """用户在资料库页看过了「最近进来」，左侧的数字清零。"""
    WATCHER.mark_read()
    return {"ok": True}


@router.post("/scan")
def intake_scan():
    """不等下一轮，马上看一遍资料库（资料库页打开时调用）。"""
    return WATCHER.scan()


@router.post("/clip")
def clip_page(body: dict = Body(...)):
    url = str(body.get("url") or "").strip()
    with hold(f"clip:{url}", "这个网页正在剪藏，稍等"):
        try:
            note, created = clip.clip(url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except httpx.HTTPError as e:
            raise HTTPException(502, f"网页打不开（{type(e).__name__}），检查网址或稍后再试") from None
    INDEXER.ensure()
    return {"note": {k: v for k, v in note.items() if k != "body"}, "created": created}


@router.post("/drop")
async def drop_file(request: Request, name: str):
    """拖进对话框的文件：请求体就是文件内容（不用 multipart，省一个依赖），文件名放在 name 参数里。"""
    try:
        path = await drop.save(name, request.stream())
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    INDEXER.ensure()
    return {"path": path}
