"""敏感信息识别与等长掩码。

只做「认出位置 + 等长替换」：替换后字符数与原来完全一样，行号、列宽、段落切分都不变，
引用核对仍然是拿原文做的（见 citations.py），所以给模型看掩码版不会破坏「读过才能说」。

支持：身份证（含校验位）、手机号、银行卡（Luhn）、邮箱、地址（保守规则）、自定义词。
"""

import re

# ---------- 校验 ----------

_ID_W = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_C = "10X98765432"


def _id_ok(s: str) -> bool:
    if len(s) == 18:
        try:
            total = sum(int(c) * w for c, w in zip(s[:17], _ID_W))
        except ValueError:
            return False
        return _ID_C[total % 11] == s[17].upper()
    return len(s) == 15 and s.isdigit()


def _luhn(digits: str) -> bool:
    if not digits.isdigit() or not 16 <= len(digits) <= 19:
        return False
    total, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


# ---------- 规则 ----------

_ID = re.compile(r"(?<!\d)(\d{17}[\dXx]|\d{15})(?!\d)")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d(?:[-\s]?\d){8}(?!\d)")
_BANK = re.compile(r"(?<!\d)(?:\d[ -]?){15,19}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 只在高置信上下文（地址/住址/家庭住址）里认，避免把普通「XX市」当成地址
_ADDR = re.compile(r"(?:(?:地址|住址|家庭住址)[:：]?\s*)([\u4e00-\u9fff]{2,}(?:省|自治区|市))"
                   r"([\u4e00-\u9fff]{2,}(?:市|区|县))([^\n，。；;]{2,40})")

_CUSTOM: list[str] = []

# 密钥类：不追求识别所有写法，只覆盖常见平台和「key=value」这类明文
_SECRETS = (
    ("apikey", re.compile(r"(?<![A-Za-z0-9])(?:sk|rk)-[A-Za-z0-9_-]{16,}")),
    ("apikey", re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}")),
    ("apikey", re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("apikey", re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}")),
    ("apikey", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}")),
    ("apikey", re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("token", re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*")),
)
_KV = re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?key|secret|token|password|passwd|pwd)\b\s*[:=]\s*[\"']?([A-Za-z0-9._~+/-]{8,})")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)


def set_custom_words(words: list[str]) -> None:
    """自定义敏感词（客户名、项目代号等），由规则文件加载。"""
    global _CUSTOM
    _CUSTOM = [w for w in (words or []) if isinstance(w, str) and len(w) >= 2]


def _mask_keep(s: str, head: int, tail: int) -> str:
    """保留前 head、后 tail 个字符，中间所有字符换成 *（长度不变）。"""
    if len(s) <= head + tail:
        return "*" * len(s)
    return s[:head] + "*" * (len(s) - head - tail) + s[-tail:]


def _mask_digits(s: str, head: int, tail: int) -> str:
    """只掩数字，分隔符原样保留（手机号 138-0013-8000 这种写法）。"""
    positions = [i for i, ch in enumerate(s) if ch.isdigit()]
    keep = set(positions[:head]) | set(positions[-tail:]) if tail else set(positions[:head])
    return "".join(ch if (not ch.isdigit() or i in keep) else "*" for i, ch in enumerate(s))


def _mask_email(s: str) -> str:
    local, _, domain = s.partition("@")
    if len(local) <= 1:
        return "*@" + domain
    return local[0] + "*" * (len(local) - 1) + "@" + domain


def _mask_addr(m: re.Match) -> str:
    tail = m.group(3)
    # 门牌那一段整体打码，省市区保留
    return m.group(1) + m.group(2) + "*" * len(tail)


def find(text: str) -> list[dict]:
    """返回 [{kind, start, end}]，按出现顺序，区间不重叠。"""
    if not text:
        return []
    hits: list[dict] = []
    taken: list[tuple[int, int]] = []

    def add(kind: str, s: int, e: int) -> None:
        if any(s < b and a < e for a, b in taken):
            return
        taken.append((s, e))
        hits.append({"kind": kind, "start": s, "end": e})

    # 密钥优先：避免长串里的数字被当成手机号先掩掉一半
    for m in _PRIVATE_KEY.finditer(text):
        add("privatekey", m.start(), m.end())
    for kind, pat in _SECRETS:
        for m in pat.finditer(text):
            add(kind, m.start(), m.end())
    for m in _KV.finditer(text):
        add("secret", m.start(1), m.end(1))
    for m in _ID.finditer(text):
        if _id_ok(m.group(1)):
            add("idcard", m.start(), m.end())
    for m in _EMAIL.finditer(text):
        add("email", m.start(), m.end())
    for m in _BANK.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if _luhn(digits):
            add("bankcard", m.start(), m.end())
    for m in _PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) == 11:
            add("phone", m.start(), m.end())
    for m in _ADDR.finditer(text):
        add("address", m.start(3), m.end(3))
    for word in _CUSTOM:
        start = 0
        while (i := text.find(word, start)) >= 0:
            add("custom", i, i + len(word))
            start = i + len(word)
    hits.sort(key=lambda h: h["start"])
    return hits


def mask(text: str) -> tuple[str, list[dict]]:
    """等长掩码。返回 (掩码后的文本, 命中列表)。"""
    hits = find(text)
    if not hits:
        return text, []
    out, cursor = [], 0
    for h in hits:
        s, e = h["start"], h["end"]
        if s < cursor:
            continue
        out.append(text[cursor:s])
        piece = text[s:e]
        kind = h["kind"]
        if kind == "idcard":
            piece = _mask_keep(piece, 6, 4)
        elif kind == "phone":
            piece = _mask_digits(piece, 3, 2)
        elif kind == "bankcard":
            piece = _mask_digits(piece, 0, 4)
        elif kind == "email":
            piece = _mask_email(piece)
        else:                      # 地址门牌、自定义词、密钥、私钥
            piece = "".join("\n" if ch == "\n" else "*" for ch in piece)
        out.append(piece)
        cursor = e
    out.append(text[cursor:])
    return "".join(out), hits


KIND_NAMES = {"idcard": "ID", "phone": "PHONE", "bankcard": "BANK",
              "email": "EMAIL", "address": "ADDR", "custom": "WORD",
              "apikey": "KEY", "token": "TOKEN", "secret": "SECRET", "privatekey": "PRIVATEKEY"}


def tokenize(text: str, mapping: dict) -> tuple[str, list[dict]]:
    """把敏感信息换成 [PHONE_1] 这样的占位符，同一个值在同一会话里复用同一个占位符。

    mapping 是「占位符 → 原文」，挂在会话上；模型只看得到占位符，回答在输出层再换回原文。
    """
    hits = find(text)
    if not hits:
        return text, []
    reverse = {v: k for k, v in mapping.items()}
    counter: dict[str, int] = {}
    for token in mapping:
        name = token.strip("[]").rsplit("_", 1)[0]
        try:
            counter[name] = max(counter.get(name, 0), int(token.strip("[]").rsplit("_", 1)[1]))
        except (IndexError, ValueError):
            continue
    out, cursor = [], 0
    for h in hits:
        s, e = h["start"], h["end"]
        if s < cursor:
            continue
        out.append(text[cursor:s])
        value = text[s:e]
        token = reverse.get(value)
        if token is None:
            name = KIND_NAMES.get(h["kind"], "PII")
            counter[name] = counter.get(name, 0) + 1
            token = f"[{name}_{counter[name]}]"
            mapping[token] = value
            reverse[value] = token
        out.append(token)
        cursor = e
    out.append(text[cursor:])
    return "".join(out), hits


def detokenize(text: str, mapping: dict) -> str:
    """把回答里的占位符换回原文（只在本机显示 / 保存时做）。"""
    if not text or not mapping:
        return text
    for token in sorted(mapping, key=len, reverse=True):
        text = text.replace(token, mapping[token])
    return text


_PREFIXES = ("sk-ant-", "sk-", "github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
             "AKIA", "ASIA", "AIza", "xoxb-", "xoxp-", "xoxa-", "xoxr-", "xoxs-")


def secret_variants(text: str) -> list[str]:
    """这句话里出现过的密钥，以及去掉前缀后的主体。

    模型可能把「sk-xxxx」拆成「前缀 sk-」+「主体 xxxx」再复述，只掩整串会漏掉主体。
    """
    out: list[str] = []
    for _, pat in _SECRETS:
        for m in pat.finditer(text):
            value = m.group(0)
            out.append(value)
            for prefix in _PREFIXES:
                if value.startswith(prefix) and len(value) - len(prefix) >= 12:
                    out.append(value[len(prefix):])
                    break
    for m in _KV.finditer(text):
        value = m.group(1)
        if len(value) >= 8:
            out.append(value)
    return sorted(set(out), key=len, reverse=True)
