"""研读 · 本地研究助手 —— 网页服务入口。运行：python app.py"""

import base64
import hashlib
import io
import json
import os
import platform
import sys
import threading
import time
import webbrowser
import zipfile
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, Popen
from urllib.parse import quote, urlsplit

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import backup
import guard
import history
import idem
import store
import trace
import vault
from agent import THINKING_MODES, Turn, answer_text, test_connection
from modelapi import API_FORMATS, missing_key
from openaiapi import THINKING_STYLES
from tools import extract, images, library, notes, ocr, web
from write import export
from runs import RUNNING, launch, not_running, run_lock
from tools.index import INDEXER
from write.routes import router as write_router
from intake.routes import router as intake_router
from intake.watch import WATCHER
from mcpserver.routes import router as mcp_router

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="研读")
app.include_router(write_router)
app.include_router(intake_router)
app.include_router(mcp_router)


# 只接受本机 Host。服务虽然绑在 127.0.0.1，但浏览器里的恶意页面可以用 DNS rebinding
# 把自己的域名解析到 127.0.0.1，然后读这个接口的响应；校验 Host 头能挡住这一类。
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_name(host_header: str) -> str:
    """从 Host 头里取主机名，兼容 [::1]:8770 这种 IPv6 写法。"""
    host = (host_header or "").strip().lower()
    if host.startswith("[") and "]" in host:
        return host[1:host.index("]")]
    return host.rsplit(":", 1)[0] if ":" in host else host


@app.middleware("http")
async def only_local_host(request, call_next):
    if _host_name(request.headers.get("host", "")) not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "只接受本机访问（127.0.0.1 / localhost）"}, status_code=421)
    # 别的网站直接跨站发请求（不靠 DNS rebinding）时 Host 是本机，但 Origin 是对方的网址
    origin = request.headers.get("origin")
    if origin is not None and _host_name(urlsplit(origin).netloc) not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "不接受其他网站发来的请求"}, status_code=403)
    return await call_next(request)


# ---------- 设置 ----------

def _hint(key: str) -> str:
    return f"…{key[-4:]}" if len(key) > 8 else ""


def public_settings(s: dict) -> dict:
    """返回给界面的设置：各种 Key 只给「有没有」和末 4 位。"""
    out = {k: v for k, v in s.items() if k not in store.SECRET_KEYS}
    out.update(has_key=bool(s["api_key"]), key_hint=_hint(s["api_key"]), model_ready=not missing_key(s),
               search_keys={p: {"has": bool(s[f"{p}_key"]), "hint": _hint(s[f"{p}_key"])} for p in web.SEARCH_PROVIDERS})
    ok, reason = ocr.available()
    out.update(ocr_available=ok, ocr_reason=reason, key_errors=store.unreadable_secrets(),
               keys_encrypted=vault.available())
    return out


@app.get("/api/settings")
def get_settings():
    return public_settings(store.load_settings())


@app.put("/api/settings")
def put_settings(patch: dict = Body(...)):
    if "max_rounds" in patch:
        patch["max_rounds"] = max(3, min(int(patch["max_rounds"]), 100))
    for k in store.SECRET_KEYS:
        if patch.get(k) == "":
            patch.pop(k)  # 留空表示不修改
    if "search_provider" in patch:
        provider = patch["search_provider"]
        if provider not in ("bing", *web.SEARCH_PROVIDERS):
            raise HTTPException(400, f"不认识的搜索服务：{provider}")
        if provider != "bing" and not (patch.get(f"{provider}_key") or store.load_settings()[f"{provider}_key"]):
            raise HTTPException(400, f"选了{web.SEARCH_PROVIDERS[provider]}搜索，请填写它的 Key")
    for key in ("price_in", "price_cached", "price_out"):
        if key in patch:
            try:
                patch[key] = max(0.0, float(patch[key] or 0))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} 要填数字（元 / 百万 token），可以留空")
    if "semantic" in patch:
        patch["semantic"] = bool(patch["semantic"])
    if "auto_fix" in patch:
        patch["auto_fix"] = bool(patch["auto_fix"])
    if "guard_mode" in patch and patch["guard_mode"] not in ("off", "warn", "enforce"):
        raise HTTPException(400, "guard_mode 只能是 off / warn / enforce")
    if "guard_pii" in patch and patch["guard_pii"] not in ("off", "mask", "token"):
        raise HTTPException(400, "guard_pii 只能是 off / mask / token")
    if "idem" in patch:
        patch["idem"] = bool(patch["idem"])
    if "export_redact" in patch:
        patch["export_redact"] = bool(patch["export_redact"])
    if "backup_encrypt" in patch:
        patch["backup_encrypt"] = bool(patch["backup_encrypt"])
    if "support_min" in patch:
        try:
            patch["support_min"] = max(0.0, min(1.0, float(patch["support_min"])))
        except (TypeError, ValueError):
            raise HTTPException(400, "support_min 要填 0~1 之间的数")
    if "ocr" in patch:
        patch["ocr"] = bool(patch["ocr"])
    if "mcp_model" in patch:
        patch["mcp_model"] = bool(patch["mcp_model"])
    if "backup_dir" in patch:
        try:
            patch["backup_dir"] = backup.check_folder(str(patch["backup_dir"] or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
    if "vision_model" in patch:
        patch["vision_model"] = str(patch["vision_model"] or "").strip()
    if "api_format" in patch and patch["api_format"] not in API_FORMATS:
        raise HTTPException(400, f"不认识的接口格式：{patch['api_format']}")
    if "openai_thinking" in patch and patch["openai_thinking"] not in THINKING_STYLES:
        raise HTTPException(400, f"不认识的思考开关写法：{patch['openai_thinking']}")
    if "thinking" in patch and patch["thinking"] not in THINKING_MODES:
        raise HTTPException(400, f"不认识的思考深度：{patch['thinking']}")
    saved = store.save_settings(patch)
    if any(k in patch for k in ("guard_mode", "guard_pii")):
        guard.reset()          # 改了开关立刻生效，不用等缓存过期
    if "backup_dir" in patch:
        backup.daily()     # 换了文件夹：新文件夹里今天还没有，马上打一份，不等下一次整点检查
    if patch.get("semantic") or "ocr" in patch:   # 开关识别文字会改变带图文件的抽取结果，索引要跟着重建
        INDEXER.ensure()
    return public_settings(saved)


@app.post("/api/settings/test")
def test_settings(form: dict = Body(...)):
    """「测试连接」：用设置框里正在填的地址、模型（Key 留空就用已保存的）试发一句话，不保存。"""
    s = store.load_settings()
    for k in ("api_format", "openai_thinking", "base_url", "model", "api_key", "thinking"):
        if str(form.get(k) or "").strip():
            s[k] = str(form[k]).strip()
    if not s["model"]:
        raise HTTPException(400, "先填模型名")
    return test_connection(s)


# ---------- 项目 ----------

def _library_dir(raw) -> str:
    p = Path(str(raw or "")).expanduser()
    if not str(raw or "").strip() or not p.is_dir():
        raise HTTPException(400, f"文件夹不存在：{p}")
    p = p.resolve()
    if p.is_relative_to(store.DATA):
        raise HTTPException(400, "这是研读自己的数据目录，不能当资料库")
    return str(p)


def _project_name(raw) -> str:
    name = " ".join(str(raw or "").split())[:40]
    if not name:
        raise HTTPException(400, "项目名不能为空")
    return name


def _project_or_404(pid: str) -> dict:
    project = store.get_project(pid) if store.valid_id(pid) else None
    if project is None:
        raise HTTPException(404, "项目不存在，刷新一下页面")
    return project


def _project_view(p: dict) -> dict:
    root = Path(p["library_dir"]).expanduser()
    return {**p, "library_exists": root.is_dir(),
            "threads": sum(1 for _ in store.threads_dir(p["id"]).glob("*.json")),
            "notes": sum(1 for _ in store.notes_dir(p["id"]).glob("*.md")),
            "sample": root.resolve() == store.SAMPLE_LIBRARY.resolve()}


@app.get("/api/projects")
def projects():
    state = store.list_projects()
    active = next(p for p in state["items"] if p["id"] == state["active"])
    root = Path(active["library_dir"]).expanduser()
    return {"active": state["active"], "items": [_project_view(p) for p in state["items"]],
            "library_files": sum(1 for _ in library.iter_files(root)) if root.is_dir() else None}


@app.post("/api/projects")
def create_project(body: dict = Body(...)):
    name, library_dir = _project_name(body.get("name")), _library_dir(body.get("library_dir"))
    with run_lock:
        not_running("新建项目")
        project = store.create_project(name, library_dir)
    INDEXER.ensure()
    return _project_view(project)


@app.post("/api/projects/sample")
def sample_project():
    """首次使用的向导里「先用示例资料试试」：切到示例项目（没有就建）。"""
    with run_lock:
        not_running("切换项目")
        project = store.sample_project()
    INDEXER.ensure()
    return _project_view(project)


@app.put("/api/projects/{pid}")
def update_project(pid: str, body: dict = Body(...)):
    project = _project_or_404(pid)
    patch = {}
    if "name" in body:
        patch["name"] = _project_name(body["name"])
    if "library_dir" in body:
        patch["library_dir"] = _library_dir(body["library_dir"])
    with run_lock:
        if patch.get("library_dir", project["library_dir"]) != project["library_dir"] \
                and pid == store.active_project()["id"]:
            not_running("换资料库")
        project = store.update_project(pid, patch)
    if "library_dir" in patch:
        INDEXER.ensure()
    return _project_view(project)


@app.post("/api/projects/{pid}/activate")
def activate_project(pid: str):
    _project_or_404(pid)
    with run_lock:
        not_running("切换项目")
        project = store.activate_project(pid)
    INDEXER.ensure()
    return _project_view(project)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _project_or_404(pid)
    with run_lock:
        not_running("删除项目")
        try:
            store.delete_project(pid)
        except ValueError as e:
            raise HTTPException(400, str(e))
    INDEXER.ensure()
    return {"ok": True, "active": store.active_project()["id"]}


_pick_lock = threading.Lock()


@app.post("/api/pick-folder")
def pick_folder(body: dict = Body(default={})):
    """服务就跑在用户自己电脑上，所以可以直接弹出系统的选择文件夹窗口。for=backup 时是选备份文件夹。"""
    import tkinter as tk
    from tkinter import filedialog
    for_backup = body.get("for") == "backup"
    with _pick_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="选择备份文件夹" if for_backup else "选择资料库文件夹",
                                       initialdir=str(backup.folder() if for_backup else library.library_root()))
        root.destroy()
    return {"path": str(Path(path).resolve()) if path else ""}


# ---------- 对话 ----------

@app.get("/api/threads")
def threads():
    items = store.list_threads()
    for it in items:
        it["running"] = it["id"] in RUNNING
    return items


def _fill_answers(display: list[dict]) -> None:
    """早期的对话没存答案，按同一口径补上（复制、存笔记、导出都用它）。"""
    for d in display:
        if d["kind"] == "assistant" and "answer" not in d:
            d["answer"] = answer_text(d)


@app.get("/api/threads/{thread_id}")
def thread(thread_id: str):
    t = store.get_thread(thread_id)
    if not t:
        raise HTTPException(404, "对话不存在")
    running = thread_id in RUNNING
    _fill_answers(t["display"][:-1] if running else t["display"])
    return {"id": t["id"], "title": t["title"], "display": t["display"], "running": running}


@app.get("/api/threads/{thread_id}/export")
def export_thread(thread_id: str, fmt: str = "md", redact: bool | None = None):
    """导出整段对话：Markdown 原样带「来源：」，Word 把 [n] 变成脚注。只导出最终答案，和复制、存笔记同一口径。

    redact 不传时看设置 export_redact（默认开）：导出会转手给人，先把身份证 / 手机号之类掩掉；
    要原文加 ?redact=false。
    """
    if thread_id in RUNNING:
        raise HTTPException(409, "这个对话还在进行中，等回答完成再导出")
    t = store.get_thread(thread_id)
    if not t:
        raise HTTPException(404, "对话不存在")
    _fill_answers(t["display"])
    turns = export.chat_turns(t["display"])
    if redact is None:
        redact = bool(store.load_settings().get("export_redact", True))
    if redact:
        turns = [(guard.mask_text(q), guard.mask_text(a)) for q, a in turns]
    if fmt == "docx":
        data = export.chat_docx(t["title"], turns)
        media, ext = "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    elif fmt == "md":
        data, media, ext = export.chat_markdown(t["title"], turns).encode("utf-8"), "text/markdown; charset=utf-8", "md"
    else:
        raise HTTPException(400, f"不认识的导出格式：{fmt}")
    name = "".join(c for c in t["title"] if c not in '\\/:*?"<>|').strip() or "研究记录"
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + '.' + ext)}"})


@app.delete("/api/threads/{thread_id}")
def delete_thread(thread_id: str):
    if thread_id in RUNNING:
        raise HTTPException(409, "这个对话还在进行中，先停止")
    return {"ok": store.delete_thread(thread_id)}


@app.post("/api/threads/{thread_id}/note")
def save_answer_note(thread_id: str, body: dict = Body(...)):
    """把某一轮的回答原样存成笔记。不经过模型，不花 token；同一条回答只存一次。"""
    if thread_id in RUNNING:
        raise HTTPException(409, "这个对话还在进行中，等回答完成再保存")
    t = store.get_thread(thread_id)
    if not t:
        raise HTTPException(404, "对话不存在")
    idx = body.get("index")
    disp = t["display"][idx] if isinstance(idx, int) and 0 <= idx < len(t["display"]) else None
    if not disp or disp.get("kind") != "assistant":
        raise HTTPException(400, "找不到这条回答，刷新页面后再试")
    saved = disp.get("saved_note")
    if saved and notes.note_path(saved["name"]).exists():
        return saved
    answer = answer_text(disp)
    if not answer:
        raise HTTPException(400, "这条回答没有正文，没什么可保存的")
    question = (t["display"][idx - 1].get("text", "") if idx > 0 else "").strip()
    title = question.splitlines()[0][:40] if question else t["title"]
    quoted = "\n".join(f"> {line}" for line in question.splitlines())
    body = f"{quoted}\n\n{answer}" if question else answer
    # 写入记忆前核对出处：按钮保存不拦用户，但没核对上的内容要标出来，免得以后被当成可靠资料引用
    bad = notes.citation_problems(answer, t.get("coverage") or {})
    tags = ["未核对"] if bad else []
    n = notes.create(title, body, tags=tags)
    disp["saved_note"] = {"name": n["name"], "title": n["title"]}
    if bad:
        disp["saved_note"]["warning"] = f"有 {len(bad)} 条引用没能核对，已标为「未核对」"
    disp.setdefault("notes", []).append(disp["saved_note"])   # 回答下方和右侧面板照常列出这篇笔记
    store.save_thread(t)
    return disp["saved_note"]


@app.post("/api/threads/{thread_id}/stop")
def stop(thread_id: str):
    ev = RUNNING.get(thread_id)
    if ev:
        ev.set()
    return {"ok": bool(ev)}


def _ndjson(events: list[dict]) -> StreamingResponse:
    """把一组事件按 NDJSON 回给前端（正常回答和幂等回放共用）。"""
    return StreamingResponse((json.dumps(e, ensure_ascii=False) + "\n" for e in events),
                             media_type="application/x-ndjson")


def _refusal_turn(t: dict, text: str, reason: str) -> list[dict]:
    """被安全策略拒答：照样记进对话（用户能看到为什么没答），并返回可直接流给前端的事件。"""
    now = time.time()
    t.setdefault("messages", []).extend([
        {"role": "user", "content": text},
        {"role": "assistant", "content": [{"type": "text", "text": reason}]},
    ])
    t.setdefault("display", []).append({"kind": "user", "text": text})
    t["display"].append({"kind": "assistant", "blocks": [{"type": "text", "text": reason}],
                         "plan": None, "sources": [], "notes": [], "answer": reason,
                         "started": now, "ended": now})
    t["updated"] = now
    store.save_thread(t)
    return [{"t": "thread", "id": t["id"], "title": t["title"]},
            {"t": "notice", "text": "已按安全策略拒绝这个请求。"},
            {"t": "answer", "text": reason},
            {"t": "done"}]


@app.post("/api/chat")
def chat(request: Request, body: dict = Body(...)):
    text = (body.get("message") or "").strip()
    if not text:
        raise HTTPException(400, "消息为空")
    rewind = body.get("rewind")   # 界面记录里一句用户的话的位置：从它重来（重新生成、改了再发）

    # 幂等：同一个 client_msg_id / Idempotency-Key 只执行一次。放在最前面，重复请求不会建空会话。
    key = ""
    if store.load_settings().get("idem", True):
        key = str(body.get("client_msg_id") or request.headers.get("idempotency-key") or "").strip()
    if key:
        fp = hashlib.sha256(f"{body.get('thread_id') or ''}\x00{text}\x00{rewind}".encode("utf-8")).hexdigest()
        state, cached = idem.begin("chat", key, fp)
        if state == "done":
            return _ndjson(cached or [])
        if state == "running":
            raise HTTPException(409, "同一请求正在处理中，请稍后再试。")
        if state == "conflict":
            raise HTTPException(409, "这个幂等键已经用在不同请求上，请换一个 client_msg_id。")

    t = store.get_thread(body.get("thread_id") or "") or store.new_thread(text)

    # 输入闸门：明确不能协助的请求不进模型、不花钱。
    # 带上一轮用户的话，「下一步怎么做」才能回到上一轮判断是在做防护还是在做攻击。
    prev_user = next((d.get("text", "") for d in reversed(t.get("display") or [])
                      if d.get("kind") == "user"), "")
    verdict = guard.inspect_input(text, {"last_user": prev_user})
    if verdict["level"] != "block" and guard.escalate(t, verdict):
        verdict = {**verdict, "level": "block", "labels": ["高风险内容"],
                   "reason": "最近几轮反复询问这类内容"}
        trace.write("guard_escalate", where="chat", cats=verdict["categories"], sha8=verdict["sha8"])
    if verdict["level"] == "block":
        trace.write("guard_block", where="chat", cats=verdict["categories"], sha8=verdict["sha8"])
        events = _refusal_turn(t, text, guard.risk.refusal_message(verdict))
        idem.finish("chat", key, events)
        return _ndjson(events)
    if verdict["level"] == "warn":
        trace.write("guard_warn", where="chat", cats=verdict["categories"], sha8=verdict["sha8"])

    first = {"t": "thread", "id": t["id"], "title": t["title"]}

    def prepare(emit, stop):
        if rewind is not None:
            try:
                history.rewind(t, rewind)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        buf = [first]                     # 回放时要带上开头那条 thread 事件
        def wrapped(ev):
            buf.append(ev)
            emit(ev)
        turn = Turn(t, text, wrapped, stop)
        store.save_thread(t)

        def work():
            try:
                turn.run()
            except BaseException:
                idem.finish("chat", key, failed=True)   # 失败允许重试，不缓存半截结果
                raise
            idem.finish("chat", key, buf)
        return work

    try:
        return launch(t["id"], "这个对话还在进行中", "turn", prepare, first=first)
    except BaseException:
        idem.finish("chat", key, failed=True)
        raise


# ---------- 资料库 ----------

@app.get("/api/library")
def library_files():
    root = library.library_root()
    if not root.is_dir():
        return {"root": str(root), "exists": False, "files": []}
    files = []
    for p in library.iter_files(root):
        st = p.stat()
        files.append({"path": library.rel(p), "name": p.name, "ext": p.suffix.lower().lstrip("."),
                      "size": library.human_size(st.st_size), "mtime": st.st_mtime})
    return {"root": str(root), "exists": True, "files": files}


@app.get("/api/library/file")
def library_file(path: str):
    try:
        p = library.resolve(path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not p.is_file():
        raise HTTPException(404, "文件不存在")
    text = library.extract_text(p)
    return {"path": library.rel(p), "name": p.name, "chars": len(text), "text": text[:300_000]}


@app.get("/api/library/image")
def library_image(path: str, n: int = 1):
    """原文预览里「[图 n]」对应的图，和 view_image 交给模型的是同一张（同样压过尺寸）。"""
    try:
        p = library.resolve(path)
        if not p.is_file():
            raise HTTPException(404, "文件不存在")
        media, data = images.prepare(extract.load_image(p, n))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(base64.b64decode(data), media_type=media)


@app.post("/api/library/open")
def library_open(body: dict = Body(...)):
    """用系统默认程序打开资料库里的文件（或资料库文件夹本身）。"""
    p = library.resolve(body.get("path") or "")
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    open_with_system(p)
    return {"ok": True}


def open_with_system(p: Path, platform: str = sys.platform) -> None:
    """交给系统默认程序打开：Windows 用 startfile，macOS 用 open，Linux 用 xdg-open（桌面环境自带）。"""
    if platform == "win32":
        os.startfile(str(p))
        return
    cmd = "open" if platform == "darwin" else "xdg-open"
    if not which(cmd):
        raise HTTPException(501, f"这台电脑没有 {cmd} 命令，没法用系统程序打开。文件在：{p}")
    # 不等它结束：xdg-open 有时要等打开的程序退出才返回；单独一个会话，研读退出时不会把它带走
    Popen([cmd, str(p)], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True)


@app.get("/api/index")
def index_status():
    return INDEXER.status()


@app.post("/api/index")
def index_update():
    """补建索引（新增或改动了文件、或上次出错后重试）。"""
    INDEXER.ensure()
    return INDEXER.status()


@app.get("/api/backups")
def backups_list():
    """数据备份：已有的几份（新的在前）、放在哪、留几份。"""
    where = backup.folder()
    return {"items": backup.listing(where), "dir": str(where), "default": where == backup.DEFAULT_DIR, "keep": backup.KEEP}


@app.post("/api/backups")
def backups_make():
    """立刻备份一份（有回答或核对正在进行时 409）。"""
    return backup.make()


@app.post("/api/backups/open")
def backups_open():
    """用系统的文件管理器打开备份文件夹。"""
    where = backup.folder()
    where.mkdir(parents=True, exist_ok=True)
    open_with_system(where)
    return {"ok": True}


@app.get("/api/diagnostics")
def diagnostics():
    """导出诊断包：调用日志 + 脱敏设置 + 索引状态 + 运行环境。

    给排查问题用。不含资料库原文，也不含 API Key——这个包会被转手发出去。
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(trace.LOG_DIR.glob("*.jsonl"))[-7:]:
            z.writestr(f"logs/{f.name}", f.read_text(encoding="utf-8"))
        # 控制台输出里是 uvicorn/线程的原始 traceback，诊断包少了它就看不全
        console_log = store.DATA / "app.log"
        if console_log.is_file():
            text = console_log.read_text(encoding="utf-8", errors="replace")
            z.writestr("logs/app.log", text[-200_000:])
        s = {k: v for k, v in store.load_settings().items() if k not in store.SECRET_KEYS}
        z.writestr("settings.json", json.dumps(s, ensure_ascii=False, indent=1))
        z.writestr("index.json", json.dumps(INDEXER.status(), ensure_ascii=False, indent=1))
        z.writestr("env.json", json.dumps({
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "threads": len(store.list_threads()),
            "notes": len(list(store.notes_dir().glob("*.md"))),
        }, ensure_ascii=False, indent=1))
        # 安全闸门的计数：排障时先看有没有频繁误杀 / 隔离，只有计数，不含原文
        kinds: dict[str, int] = {}
        for r in trace.tail(5000):
            kind = str(r.get("kind") or "")
            if kind.startswith(("guard_", "memory_")) or kind in ("summary_drop", "idem_replay", "idem_conflict"):
                kinds[kind] = kinds.get(kind, 0) + 1
        z.writestr("guard.json", json.dumps({"events": sum(kinds.values()), "by_kind": kinds,
                                             "note": "只含计数，不含原文"}, ensure_ascii=False, indent=1))
        z.writestr("README.txt",
                   "研读诊断包\n"
                   "- logs/：调用日志（工具名、参数摘要、耗时、返回长度，不含返回正文；检索词只记长度与哈希）\n"
                   "- settings.json：设置（各种 Key 已去掉）\n"
                   "- index.json：索引状态\n"
                   "- env.json：运行环境与规模\n"
                   "- guard.json：安全闸门事件计数（不含原文）\n"
                   "不含资料库原文。\n")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="yandu-diagnostics.zip"'})


# ---------- 笔记 ----------

@app.get("/api/notes")
def notes_list():
    return [{k: v for k, v in n.items() if k != "body"} for n in notes.all_notes()]


@app.get("/api/notes/{name}")
def note_get(name: str):
    p = notes.note_path(name)
    if not p.exists():
        raise HTTPException(404, "笔记不存在")
    # text 是带行号预览用的正文：和 read_note、引用核对数的是同一份行
    return {**notes.info(p), "text": "\n".join(notes.body_lines(p))}


@app.put("/api/notes/{name}")
def note_put(name: str, body: dict = Body(...)):
    return notes.write_body(name, body.get("body", ""))


@app.delete("/api/notes/{name}")
def note_delete(name: str):
    return {"ok": notes.delete(name)}


@app.get("/api/notes/{name}/versions")
def note_versions(name: str):
    """这篇笔记的历史版本（覆盖或删除前的旧内容）。"""
    return notes.versions(name)


@app.post("/api/notes/{name}/restore")
def note_restore(name: str, body: dict = Body(...)):
    """恢复到一个历史版本；恢复前会把当前内容也存一份，所以恢复本身也能撤销。"""
    try:
        return notes.restore(name, str(body.get("stamp") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# ---------- 页面 ----------

class FreshStatic(StaticFiles):
    """静态文件每次都向服务验证（ETag 没变就回 304）。

    前端是原生 ES 模块，模块之间互相 import 时带不上版本号；不加这个头，浏览器会凭启发式缓存
    用上旧的模块，升级后新旧代码混着跑。服务就在本机，多一次验证几乎不花时间。
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", FreshStatic(directory=ROOT / "static"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html", headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8770"))
    url = f"http://127.0.0.1:{port}/"
    print(f"研读已启动：{url}  （关闭此窗口即停止）")
    trace.prune()          # 只保留最近 30 天日志，否则它会一直长
    INDEXER.ensure()
    WATCHER.start()        # 盯着资料库文件夹：放进来的文件自动建索引
    backup.start()         # 每天把对话、笔记、稿子、设置备份一份
    if os.getenv("NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
