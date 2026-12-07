"""每次请求模型时，发出去的内容怎么排，才能让接口复用前一次的缓存。

接口按「前缀」自动缓存：工具定义 → 系统提示词 → 消息，从头比对，第一个不同的字之后全部按原价重算。
一轮研究要请求模型四五次，每次只在末尾多出一段工具结果；只要前面一个字不变，前面的部分
都按缓存命中计费（百炼 qwen3.8-max：输入 12 元 / 百万 token，命中 1.5 元）。所以：
- 系统提示词只放整轮不变的东西。会随阅读变化的「本对话已经读过的位置」放在最后一条消息的末尾，
  而且只放进发出去的那一份，不写进对话记录——下一次请求时它已不在末尾，前缀照样对得上。
- 不打显式缓存标记（cache_control）：显式缓存创建按 15 元计，比不缓存还贵；一轮里每段新内容
  只被后面三四次请求复用，省下的抵不过多付的创建费。实测两题输入费用，自动缓存 0.14、0.26 元，
  显式标记 0.23、0.29 元。
实测（同上两题）：已读位置原来在系统提示词末尾，每读一段新资料，命中就退回到前面约 2300 token，
输入命中率 34%、57%；挪到末尾后 73%、69%，输入费用 0.33→0.14、0.55→0.26 元。
"""


def read_manifest(coverage: dict, limit: int = 12) -> str:
    """把「本对话读过哪些位置」写成一小段，附在发出去的最后一条消息末尾。

    上下文压缩会把较早的工具结果换成摘要，模型于是看不到原文了，容易凭印象补出处。
    这份清单是模型唯一稳定可见的阅读记录：它知道自己查过哪里、读到第几行，也就能判断
    该不该重新读。条数有上限，避免反客为主把请求撑长。
    """
    lines = []
    for key, entry in list(coverage.items())[:limit]:
        ranges = entry.get("ranges") or []
        if not ranges:
            continue
        total = entry.get("total") or 0
        unit = entry.get("unit", "行")
        done = sum(b - a for a, b in ranges)
        pct = 100 if not total else min(100, round(done * 100 / total))
        span = "、".join(f"{a + 1}-{b}" if unit == "行" else f"{a}-{b}" for a, b in ranges[:6])
        lines.append(f"- {key}：第 {span} {unit}（共 {total} {unit}，读了 {pct}%）")
    if not lines:
        return ""
    if len(coverage) > limit:
        lines.append(f"- …另有 {len(coverage) - limit} 个文件或网页也读过")
    return ("【本对话已经读过的位置】\n" + "\n".join(lines) +
            "\n引用只能落在上面这些范围，或本轮工具结果里仍然完整保留的原文。"
            "被压缩掉的细节不要凭印象复述，需要就重新读。")


def request_messages(messages: list, coverage: dict) -> list[dict]:
    """发给模型的消息：对话记录原样，只有最后一条换成副本，末尾附上已读位置。

    对话记录本身不动：已读位置只属于这一次请求，写进记录的话，下一次请求时它夹在中间，
    前缀就和这一次缓存的对不上了。
    """
    manifest = read_manifest(coverage)
    if not messages or not manifest:
        return messages
    content = messages[-1]["content"]
    last = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    return [*messages[:-1], {**messages[-1], "content": [*last, {"type": "text", "text": manifest}]}]


def usage_of(u) -> dict:
    """接口返回的用量换成 {in, out, cached}。

    Anthropic 格式的 input_tokens 不含缓存：命中的（cache_read_input_tokens）和新建缓存的
    （cache_creation_input_tokens）单独报。只取 input_tokens 会把命中的那部分漏掉——
    实测一轮里漏掉过一半以上的输入。所以 in 是三者之和，cached 是其中命中的部分，单价另算。
    """
    read = int(getattr(u, "cache_read_input_tokens", 0) or 0)
    create = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
    return {"in": int(getattr(u, "input_tokens", 0) or 0) + read + create,
            "out": int(getattr(u, "output_tokens", 0) or 0), "cached": read}


def add_usage(total: dict, more: dict) -> None:
    for k in ("in", "out", "cached"):
        total[k] = total.get(k, 0) + more.get(k, 0)
