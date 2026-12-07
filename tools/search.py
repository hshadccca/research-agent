"""资料库检索：关键词（BM25）+ 语义混合，结果按段落给出文件和行号。当前项目的笔记也一起检索。

- 关键词一路：中文按相邻两字切词、英文数字按单词，用 BM25 给段落打分。
  整句提问也能拆出有用的词（「成员之间怎么分工」→ 分工、成员…），常见词（怎么、之间）权重自动变低。
  段落切分、分词、词频统计都在 Indexer 的后台线程里做完（见 tools/index.py），
  这里只做打分——否则每个检索请求都要把整个资料库重新分词一遍，大库上第一问会卡几十秒。
- 语义一路：本地向量模型按意思找，换了说法也能命中。
- 两路用倒数排名融合（RRF）合并。任一路没准备好就只用另一路，并在结果里说明覆盖了多少文件。
- 段落切分与语义索引共用 chunk_lines，两路结果的行号区间一致，可以直接合并。
"""

import math
import re
import time
from pathlib import Path

import numpy as np

from tools import library
from tools.index import INDEXER, label, text_of

RRF_K = 60
BM25_K1, BM25_B = 1.2, 0.75
WAIT_COLD = 2.0   # 首问最多等后台建库 2 秒：常见资料库建完就立刻返回，大库也不至于把用户卡住
ENOUGH = 0.7      # 覆盖到七成就够用：剩下的文件不值得让用户干等，缺多少会写进检索结果


def tokens(text: str) -> list[str]:
    """检索用的切词：英文数字按单词，中文按相邻两字切（不依赖分词词典，够用且不会错切）。"""
    text = text.lower()
    out = re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", text)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        out += [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
    return out


def _bm25(query: str, k: int = 30) -> tuple[list, int, int]:
    """在落盘的关键词倒排上打分。

    返回 ([(分数, 文件, 起行, 止行, 命中词)], 已就绪文件数, 文件总数)。
    语料不全时结果依然可用，只是覆盖范围有限——这个数字要带进结果，别让模型以为查遍了整个资料库。
    """
    q = list(dict.fromkeys(tokens(query)))
    corpus, ready, total = INDEXER.keyword_corpus()
    if not q or not corpus:
        return [], ready, total

    n_chunks = sum(f.n_chunks for _, f in corpus)
    total_len = sum(float(f.lens.sum()) for _, f in corpus)
    if not n_chunks or not total_len:
        return [], ready, total
    avgdl = total_len / n_chunks

    df = {t: sum(f.df(t) for _, f in corpus) for t in q}
    weights = {t: math.log(1 + (n_chunks - df[t] + 0.5) / (df[t] + 0.5)) for t in q if df[t]}

    hits = []
    for path, f in corpus:
        # 每个文件只看命中的词，分数按段落向量化累加——不遍历未命中的段落
        scores = np.zeros(f.n_chunks, dtype=np.float32)
        for term, weight in weights.items():
            ids, tf = f.chunks_with(term)
            if not len(ids):
                continue
            tf = tf.astype(np.float32)
            dl = f.lens[ids].astype(np.float32)
            scores[ids] += weight * tf * (BM25_K1 + 1) / (tf + BM25_K1 * (1 - BM25_B + BM25_B * dl / avgdl))
        if not scores.any():
            continue
        take = min(k, f.n_chunks)
        top = np.argpartition(-scores, take - 1)[:take] if take < f.n_chunks else np.arange(f.n_chunks)
        for i in top:
            score = float(scores[i])
            if score > 0:
                hits.append((score, path, int(f.starts[i]), int(f.ends[i]), int(i)))

    hits.sort(key=lambda h: -h[0])
    keep = hits[:k]
    # 命中的词只给最终这几条算，用来在结果里说明「为什么命中」，不对全部命中段落做。
    # 按 idf 从高到低排：越稀有的词越能说明为什么是这一段，和打分口径一致。
    return [(s, p, a, b, sorted(INDEXER.terms_at(p, i, list(weights)), key=lambda t: -weights[t]))
            for s, p, a, b, i in keep], ready, total


def _snippet(text: str, focus: list[str]) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    pos = next((text.lower().find(t) for t in focus if t in text.lower()), 0)
    begin = max(0, pos - 60)
    text = ("…" if begin else "") + text[begin:]
    return text[:220] + ("…" if len(text) > 220 else "")


def wait_for_corpus(seconds: float = WAIT_COLD, enough: float = ENOUGH) -> None:
    """首问时语料可能才刚开始建，等一下再打分。

    判据不是固定延时，而是「建完了」或「已覆盖九成」——满足任一条就立刻返回：
    小资料库通常一两秒全建完，首问直接拿到全量结果；大库建到九成就够用了，
    剩下几个文件不值得让用户干等，没覆盖到多少会写在检索结果里。
    正在下载向量模型时不参与等待——那时关键词还没开始建，等下去没有意义。
    """
    end = time.time() + seconds
    while time.time() < end:
        thread = INDEXER.thread
        if thread is None or not thread.is_alive():
            return                      # 建完了，或者根本没在建
        st = INDEXER.flags()
        if st["phase"] == "downloading":
            return                      # 正在下向量模型：关键词还没开始建
        if st["total"] and st["done"] >= st["total"] * enough:
            return                      # 覆盖已经够用
        time.sleep(0.05)


def _coverage_notes(st: dict, kw_ready: int, kw_total: int, sem_ready: int, sem_total: int) -> str:
    """说清这一问实际用了哪几路、各覆盖多少。覆盖不全时必须明说，否则模型会把「没检索到」当成「不存在」。"""
    notes = []
    if not kw_total:
        notes.append("资料库里没有可检索的文件")
    elif kw_ready < kw_total:
        notes.append(f"关键词索引已覆盖 {kw_ready}/{kw_total} 个文件，其余还在后台建立；"
                     "这一问可能漏掉没建好的文件，稍后再搜一次会更全")
    if not st["enabled"]:
        notes.append("语义检索在设置里关闭了")
    elif not st["model_ready"]:
        notes.append("语义模型还没准备好，只用关键词")
    elif sem_ready == sem_total:
        notes.append("关键词 + 语义检索")
    elif st["phase"] == "error":
        notes.append(f"语义索引出错（{st['error'][:80]}），只用关键词")
    elif st["phase"] == "downloading":
        notes.append("语义模型正在下载，只用关键词")
    else:
        notes.append(f"关键词 + 语义检索（语义已覆盖 {sem_ready}/{sem_total} 个文件）")
    return "；".join(notes)


def hybrid(query: str, limit: int) -> tuple[list[tuple[tuple[Path, int, int], dict]], str]:
    """关键词与语义两路检索，用倒数排名融合成一个排序。

    返回 ([((文档, 起行, 止行), {"score", "how", "focus"})], 这一问用了哪几路、各覆盖多少)。
    调用方负责先 INDEXER.ensure()：检索本身不等后台建库。
    """
    kw, kw_ready, kw_total = _bm25(query)
    sem, indexed, total = INDEXER.search(query, k=30)

    scores: dict[tuple, dict] = {}
    for r, (_, p, a, b, hit) in enumerate(kw):
        e = scores.setdefault((p, a, b), {"score": 0.0, "how": [], "focus": []})
        e["score"] += 1 / (RRF_K + r)
        e["how"].insert(0, "关键词：" + "、".join(hit[:3]))
        e["focus"] = hit
    for r, (sim, p, a, b) in enumerate(sem):
        e = scores.setdefault((p, a, b), {"score": 0.0, "how": [], "focus": []})
        e["score"] += 1 / (RRF_K + r)
        e["how"].append(f"语义 {sim:.2f}")

    mode = _coverage_notes(INDEXER.flags(), kw_ready, kw_total, indexed, total)
    return sorted(scores.items(), key=lambda it: -it[1]["score"])[:limit], mode


def search_library(query: str, max_results: int = 8) -> tuple[str, dict]:
    root = library.library_root()
    if not root.is_dir():
        return f"资料库文件夹不存在：{root}", {"summary": "资料库不存在"}
    query = query.strip()
    if not query:
        return "Error: 检索内容为空", {"summary": "检索内容为空"}
    INDEXER.ensure()
    wait_for_corpus()
    top, mode = hybrid(query, max(1, min(int(max_results), 20)))
    if not top:
        msg = (f"资料库中没有找到与「{query}」相关的内容（{mode}）。"
               "可以换个说法或同义词再试，或改用 web_search。")
    else:
        out = [f"「{query}」的检索结果（{mode}），按相关度排序："]
        for n, ((p, a, b), info) in enumerate(top, 1):
            text = "\n".join(text_of(p).splitlines()[a - 1:b])
            out.append(f"\n[{n}] {label(p)}  第 {a}-{b} 行（{'；'.join(info['how'])}）\n    "
                       + _snippet(text, info["focus"]))
        out.append("\n摘录只是片段。下结论前用 read_document(path, start_line) 阅读原文上下文；"
                   "「笔记《名称》」是以前存下的笔记，用 read_note(name, start_line) 阅读。")
        msg = "\n".join(out)

    skipped = INDEXER.state.get("skipped") or []
    if skipped:
        msg += "\n\n以下文件没能建立索引，已跳过：" + "；".join(skipped[:10])
    files = {p for (p, _, _), _ in top}
    return msg, {"summary": f"{len(top)} 段 · {len(files)} 个文件" if top else "没有命中"}
