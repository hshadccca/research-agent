"""从某一轮重来：重新生成最后一条回答、改了某句话再发。

界面记录（display）、模型那一侧的消息（messages）和阅读记录（coverage）一起退回到那句话之前，
然后照常开一轮新的。三样要一起退：只退界面，模型还记着被删掉的那几轮；不退阅读记录，
新回答引用被删掉那几轮读过、但这一轮根本没读的位置，也会被核对成「已读过」。
"""

import copy


def snapshot_coverage(thread: dict) -> dict:
    """一轮开始前的阅读记录，存在这句用户的话上，从这里重来时用它恢复。"""
    return copy.deepcopy(thread.get("coverage", {}))


def rewind(thread: dict, index: int) -> str:
    """退回到界面记录第 index 条（必须是用户说的话）之前，返回那句话原文。退不了时抛 ValueError（中文原因）。

    模型那一侧按原话找：较早的几轮可能已压进摘要、消息条数和界面对不上，按位置算会切错。
    同一句话说过几次时，从后往前数，和界面里它是倒数第几次对应。
    """
    display, messages = thread["display"], thread["messages"]
    if not (isinstance(index, int) and 0 <= index < len(display)) or display[index].get("kind") != "user":
        raise ValueError("找不到这句话，刷新页面后再试")
    text = display[index]["text"]
    later = sum(1 for d in display[index + 1:] if d.get("kind") == "user" and d.get("text") == text)
    hits = [i for i, m in enumerate(messages) if m["role"] == "user" and m["content"] == text]
    if len(hits) <= later:
        raise ValueError("这一轮已经压进了前面对话的摘要，不能从这里重来。可以复制这句话，在下面重新问。")
    del messages[hits[-1 - later]:]
    if "coverage_before" in display[index]:   # 这个功能之前的对话没存，只能保留现有的阅读记录
        thread["coverage"] = display[index]["coverage_before"]
    del display[index:]
    return text
