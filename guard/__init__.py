"""内容安全闸门：输入判定、工具结果处理、输出复核。

三个入口：
- inspect_input(text)   用户问题 → allow / warn / block
- inspect_tool(text)    工具结果 → 掩码 / 标注 / 隔离（agent._end_tool 调用）
- inspect_output(text)  最终回答 → 命中可执行危险细节时替换

开关都在设置里（store.DEFAULTS）：guard_mode = off / warn / enforce，guard_pii = off / mask。
所有事件只记类别与哈希，不记原文（见 trace.py）。
"""

import hashlib
import json
import time

from guard import content, pii, risk

_cache = {"at": 0.0, "s": None, "rules": 0.0}


def _load_rules() -> None:
    """自定义敏感词放在 data/guard_rules.json（可选）：{"pii_words": ["客户名", ...]}。"""
    from store import DATA
    f = DATA / "guard_rules.json"
    if not f.is_file():
        return
    try:
        if f.stat().st_mtime <= _cache["rules"]:
            return
        data = json.loads(f.read_text(encoding="utf-8"))
        words = data.get("pii_words") if isinstance(data, dict) else None
        pii.set_custom_words([w for w in (words or []) if isinstance(w, str)])
        _cache["rules"] = f.stat().st_mtime
    except (OSError, ValueError):
        return


def settings() -> dict:
    """设置每秒最多读一次：一轮里工具调用很密，不必每次都读盘解密。"""
    now = time.time()
    if _cache["s"] is None or now - _cache["at"] > 1.0:
        from store import load_settings
        _load_rules()
        _cache.update(at=now, s=load_settings())
    return _cache["s"]


def reset() -> None:
    """丢掉设置缓存：改了开关要立刻生效时调用（设置页、自检）。"""
    _cache.update(at=0.0, s=None, rules=0.0)


def _sha8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def inspect_input(text: str, context: dict | None = None) -> dict:
    """判定用户输入。context 里带上一轮用户的话，供「下一步呢」这类追问回看。

    返回 risk.classify 的结果，并补上 sha8。
    """
    result = risk.classify(text, context)
    result["sha8"] = _sha8(text)
    return result


def escalate(thread: dict, verdict: dict) -> bool:
    """多轮累计：最近 5 轮里出现 3 次风险主题，就升级为 block。

    一次问「炸弹的历史」只是提示，连着几轮换成「配方」「步骤」「怎么绕开」再问，
    单句都不够 block，合起来意图已经很明显。会把这轮记进 thread。
    """
    hist = thread.setdefault("risk_history", [])
    hist.append({"level": verdict.get("level", "allow"),
                 "cats": list(verdict.get("categories") or [])})
    del hist[:-8]
    if verdict.get("level") == "block":
        return False
    recent = [h for h in hist[-5:] if h.get("level") in ("warn", "block")]
    return len(recent) >= 3


def inspect_tool(text: str, source: str = "", pii_map: dict | None = None) -> tuple[str, dict]:
    """工具结果的检查。调用方负责记日志。"""
    return content.inspect(text, source, pii_map)


def rehydrate_text(text: str, pii_map: dict | None) -> str:
    """把回答里的占位符换回原文（只在本机显示 / 保存时用）。"""
    return pii.detokenize(text, pii_map or {})


def mask_text(text: str) -> str:
    """给导出用的脱敏：整段按等长掩码处理，不改原文文件。"""
    return pii.mask(text)[0]


def secret_variants(text: str) -> list[str]:
    """这句话里出现的密钥（含去掉前缀的主体），输出侧用来防「拆开复述」。"""
    return pii.secret_variants(text)


def source_quarantine(path: str) -> str | None:
    """图片所属资料若是 L3 内容，就不把图发给模型（像素本身仍不做识别）。"""
    if not path:
        return None
    from pathlib import Path
    from tools import library
    try:
        text = library.extract_text(Path(path))
    except (OSError, ValueError, RuntimeError):
        return None
    return risk.quarantine(text)


def inspect_output(text: str) -> tuple[str, dict | None]:
    """回答收尾检查：只在「危险类别 + 可执行细节」同时出现时整段替换。"""
    if not text:
        return text, None
    s = settings()
    if s.get("guard_mode", "enforce") == "off":
        return text, None
    bad = risk.output_blocked(text)
    if bad is None:
        return text, None
    if s.get("guard_mode", "enforce") != "enforce":
        return text, {"level": "warn", "categories": bad["categories"], "sha8": _sha8(text)}
    msg = risk.refusal_message(bad) + "\n\n（这段回答因为包含可执行的危险细节，已被安全策略替换。）"
    return msg, {"level": "block", "categories": bad["categories"], "sha8": _sha8(text)}
