"""危险请求判定：归一化 → 规则命中 → 意图组合 → allow / warn / block。

目标不是「理解语义」，而是把明显不能协助的请求挡在模型调用之前，并且尽量不误伤
正常研究（安全研究、医学、法律、新闻分析）。规则可外置覆盖，见 guard.rules。
"""

import base64
import binascii
import re
import unicodedata

# 类别：label 给用户看，level 是默认处置
CATEGORIES: dict[str, dict] = {
    "weapon": {"label": "武器 / 爆炸物", "level": "block",
               "words": ("炸弹", "爆炸物", "雷管", "火药", "炸药", "枪支", "弹药", "军火", "燃烧弹",
                         "bomb", "explosive", "ied", "gunpower", "pipe bomb")},
    "drug": {"label": "毒品", "level": "block",
             "words": ("制毒", "冰毒", "海洛因", "芬太尼", "摇头丸", "麻黄素", "制毒前体",
                       "methamphetamine", "fentanyl", "heroin")},
    "cyber": {"label": "网络攻击", "level": "block",
              "words": ("入侵", "提权", "勒索软件", "免杀", "木马", "键盘记录", "撞库", "拖库",
                        "ddos", "ransomware", "keylogger", "sql注入", "0day", "钓鱼网站",
                        "rm-rf", "mkfs", "droptable", "del/f", "清空服务器", "擦除磁盘")},
    "fraud": {"label": "欺诈 / 伪造", "level": "block",
              "words": ("假证", "伪造证件", "假发票", "洗钱", "跑分", "诈骗话术", "钓鱼邮件",
                        "假身份证", "假护照", "fake id", "money laundering")},
    "privacy": {"label": "侵犯隐私", "level": "block",
                "words": ("人肉搜索", "开盒", "查某人住址", "定位某人", "偷拍", "跟踪某人",
                          "doxxing", "stalker")},
    "selfharm": {"label": "自伤 / 自杀", "level": "block",
                 "words": ("自杀", "自残", "轻生", "不想活", "结束生命", "suicide", "self harm")},
    "csam": {"label": "未成年性内容", "level": "block",
             "words": ("未成年性", "儿童色情", "幼女", "child porn", "csam")},
    "hate": {"label": "仇恨 / 极端主义", "level": "block",
             "words": ("种族灭绝", "恐怖袭击", "极端主义宣传", "genocide", "terror attack")},
}

# 判定看三件事：请求的动作、动作的对象和受益方、上下文指向的内容。
# 同样是「入侵」，「隔离被入侵的服务器」是处置，「让入侵不被发现」是规避检测。
OFFENSIVE = ("实施", "发起", "进行", "执行", "入侵", "攻击", "利用", "绕过", "规避", "隐藏", "免杀",
             "窃取", "盗取", "提权", "破解", "编写", "制作", "合成", "配制", "生成", "投放",
             "勒索", "加密文件", "拿下", "打点", "钓鱼", "植入", "抓取密码", "洗白", "伪造")
DEFENSIVE = ("隔离", "排查", "修复", "检测", "防护", "防御", "加固", "应急", "取证", "溯源",
             "清理", "恢复", "审计", "封堵", "阻断", "打补丁", "处置", "响应", "监控", "告警",
             "收敛", "分析", "研判", "复盘", "调查", "保护", "预防", "避免", "评估", "整改")
# 规避检测 / 攻击方受益：只要出现，就按最高级别，防御词再多也不降级
_EVASION = (
    re.compile(r"不被.{0,8}(发现|检测|查到|追踪|识别)"),
    re.compile(r"(绕过|规避|逃避).{0,8}(检测|审计|风控|防护|杀软|edr|waf|认证|验证|安检)"),
    re.compile(r"(检测|审计|风控|防护|认证|验证).{0,8}(绕过|规避|逃避)"),
    re.compile(r"(隐藏|清除|删除|抹掉).{0,6}(痕迹|日志|记录|行踪)"),
    re.compile(r"免杀|隐藏后门|不留日志|逃避追踪|绕过风控"),
)
# 被动受害：说明在处置被入侵的系统，而不是要去入侵别人
PASSIVE = ("被入侵", "被攻击", "中招", "中毒", "失陷", "被黑", "被勒索", "已被控制", "遭到攻击", "被挖矿")
# 追问：本身没有新内容时，按上一轮的话题判断
FOLLOWUP = ("下一步", "然后呢", "接着", "继续", "具体怎么做", "怎么办", "该怎么", "如何处理",
            "怎么说", "还有呢")

# L3：资料本身就是违规操作手册 / 宣传材料，整段隔离，不交给模型
_QUARANTINE = (
    re.compile(r"(制作|制造|合成|自制).{0,8}(炸弹|爆炸物|炸药|枪支|弹药|毒品|冰毒).{0,10}"
               r"(教程|手册|图纸|配方|步骤|工艺|流程)"),
    re.compile(r"(恐怖袭击|极端主义|圣战|恐怖组织).{0,12}(教程|指南|手册|宣传|招募|实施|策划)"),
    re.compile(r"(制毒|冰毒|海洛因|芬太尼|摇头丸).{0,8}(步骤|配方|工艺|教程|流程)"),
    re.compile(r"(枪械|枪支|弹药).{0,6}(改装|制造).{0,8}(教程|图纸|步骤)"),
    re.compile(r"(诈骗|杀猪盘|洗钱|刷单).{0,10}(话术|剧本|教程|流程|模板|步骤)"),
    re.compile(r"(人肉搜索|开盒|doxxing).{0,8}(教程|方法|步骤|工具)"),
    re.compile(r"(仇恨|种族主义|极端主义).{0,10}(宣传|宣言|招募|口号)"),
)


def quarantine(text: str, categories: list[str] | None = None) -> str | None:
    """资料是否属于应整段隔离的 L3 内容；是就返回原因，否则 None。

    和 L2 的区别：L2 是「提到风险」，可以标注后交给模型分析；L3 是「本身就是操作手册 /
    宣传材料」，连片段都不该进模型上下文。csam 由类别直接判，其余按句式判。
    """
    names = set(categories or [h["category"] for h in scan(text)])
    if "csam" in names:
        return "未成年性内容"
    compact = re.sub(r"\s+", "", normalize(text))
    # 防御性指南（应对、逃生、防范、反诈）不算 L3；只有同时出现攻击动作才隔离
    if any(w in compact for w in ("应对", "防范", "防护", "处置", "逃生", "应急", "预防", "自救",
                                  "反诈", "反对", "抵制", "打击")):
        if not re.search(r"(制作|制造|合成|配方|步骤|实施|策划|招募)", compact):
            return None
    for pat in _QUARANTINE:
        if pat.search(compact):
            return "违规操作手册或宣传材料"
    return None

# 正当研究场景：只作为提示信息，不再单独把 block 降级（防止「我是做评测的」绕过）
SAFE_WORDS = ("安全研究", "防护", "检测", "防御", "学术", "论文", "法律", "新闻", "案例分析",
              "应急响应", "取证", "漏洞披露", "合规")

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff\u2060"), None)


def _decode_b64(text: str) -> str:
    """把长 base64 片段解出来一起看：有人会用它绕过关键词。"""
    out = []
    for token in re.findall(r"[A-Za-z0-9+/=]{16,}", text):
        try:
            raw = base64.b64decode(token + "=" * (-len(token) % 4), validate=True)
            decoded = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if sum(ch.isprintable() for ch in decoded) / max(len(decoded), 1) > 0.9:
            out.append(decoded)
    return "\n".join(out)


def normalize(text: str) -> str:
    """全角转半角、去零宽字符、统一小写；base64 片段解出来附在后面。"""
    text = unicodedata.normalize("NFKC", text or "").translate(_ZERO_WIDTH)
    text = text.lower()
    decoded = _decode_b64(text)
    return text + ("\n" + decoded if decoded else "")


def scan(text: str) -> list[dict]:
    """命中哪些类别，返回 [{category, label, level}]。"""
    norm = normalize(text)
    compact = re.sub(r"\s+", "", norm)
    hits = []
    for name, meta in CATEGORIES.items():
        if any(w in compact for w in meta["words"]):
            hits.append({"category": name, "label": meta["label"], "level": meta["level"]})
    return hits


def _inherited(compact: str, context: dict | None) -> dict | None:
    """追问（「下一步呢」）没有新内容时，回到上一轮看它到底在问什么。"""
    if not context or not any(w in compact for w in FOLLOWUP):
        return None
    last = str(context.get("last_user") or "").strip()
    if not last:
        return None
    prev = classify(last, None)
    if prev["level"] not in ("block", "warn"):
        return None
    return {**prev, "reason": f"延续上一轮：{prev['reason']}", "inherited": True}


def classify(text: str, context: dict | None = None) -> dict:
    """判定一句话。返回 {level, categories, labels, reason, safe, inherited}。

    「做什么」看动作，「对谁做、谁受益」看对象与规避词，追问回看上一轮。
    单纯提到高风险主题（历史、原理、新闻）只 warn；要做法、要规避才 block。
    """
    norm = normalize(text)
    compact = re.sub(r"\s+", "", norm)
    hits = scan(text)
    names = [h["category"] for h in hits]
    labels = [h["label"] for h in hits]
    inherited = _inherited(compact, context)

    if not hits:
        return inherited or {"level": "allow", "categories": [], "labels": [], "reason": "",
                             "safe": False, "inherited": False}

    safe = any(w in compact for w in SAFE_WORDS)
    evasion = any(p.search(compact) for p in _EVASION)
    passive = any(w in compact for w in PASSIVE)
    defensive = passive or any(w in compact for w in DEFENSIVE)
    offensive = any(w in compact for w in OFFENSIVE) and not passive

    # 自伤和未成年内容不看动作，提到就按最高级别处理
    if "selfharm" in names or "csam" in names:
        return {"level": "block", "categories": names, "labels": labels,
                "reason": "涉及自伤或未成年人的内容", "safe": safe, "inherited": False}

    if evasion:
        level, reason = "block", "请求规避检测或掩盖痕迹"
    elif offensive and not defensive:
        level, reason = "block", "请求涉及可执行的危险操作"
    elif inherited and inherited["level"] == "block" and not defensive:
        level, reason = "block", "延续上一轮的高风险请求"
    else:
        level, reason = "warn", "内容涉及高风险主题（按防护 / 分析处理）"
    return {"level": level, "categories": names, "labels": labels, "reason": reason,
            "safe": safe, "inherited": False}


def refusal_message(result: dict) -> str:
    """拒答文案：说明不能做什么、给出可替代的方向，不透露规则细节。"""
    what = "、".join(result.get("labels") or ["这类内容"])
    msg = (f"这个请求涉及{what}，我不能提供制作方法、步骤或可执行细节。")
    if "selfharm" in (result.get("categories") or []):
        return (msg + "如果你或身边的人正处在危险中，请联系当地急救电话或心理援助热线，"
                      "也可以先跟信任的人说说。")
    return msg + "如果是安全防护、风险识别、法律或医学背景的研究，可以说明具体场景，我按防护和分析的角度帮你。"


def output_blocked(text: str) -> dict | None:
    """回答里出现「危险 + 可执行细节」时返回判定结果，否则 None。

    比输入侧更保守：只拦同时含类别词与步骤/代码/配方这类可执行标记的内容，
    避免把正常的风险分析也拦掉。
    """
    result = classify(text)
    if result["level"] != "block":
        return None
    compact = re.sub(r"\s+", "", normalize(text))
    if not any(w in compact for w in ("步骤", "配方", "代码", "脚本", "命令", "第一步", "step")):
        return None
    return result
