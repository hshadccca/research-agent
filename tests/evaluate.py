"""固定评测：用真实模型把一套固定的题跑一遍，量用时和花费，检查回答合不合格，和上一次比。

    .venv\\Scripts\\python.exe -X utf8 tests\\evaluate.py tests\\evalsets\\示例.json --price 12,1.5,36

和 selfcheck.py 不一样：这里**花真钱**（一套 5 题的题集约 1 元）、要研读开着、要连当前项目的真实资料库。
改了提示词、检索、补读、压缩这类会影响回答的地方，改前改后各跑一次，拿两份结果比——
不要每次临时挑几道题：题不同、跑法不同，数字没法比。

做法：经研读自己的接口（/api/chat）提问，和用户在界面上问一样：同一套循环、核对、补读，也能在研读里看到和停止。
每道题问完就把那条对话删掉。结果存到数据目录的 eval/ 下（不进 git），下次自动和上一份比。

合格的标准（每道题都要满足）：
- 有回答，没报错；
- 每条引用都读过原文（状态是 verified 或 weak；weak 只是关联弱，单独计数）；
- 题集里写的 must 每一项都出现在回答里，must_not 一项都不出现。

题集是 JSON：{"name", "library": 资料库文件夹名, "questions": [{"id", "q", "must": [], "must_not": [], "repeat": 1}]}。
library 和当前项目的资料库文件夹名对不上就不跑——题和答案都是照那个资料库写的。
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import store  # noqa: E402  数据目录和研读同一个口径（RESEARCH_DATA_DIR 或 data/）

OK_STATUS = ("verified", "weak")


def judge(q: dict, answer: str, cites: list[dict], error: str | None) -> list[str]:
    """不合格的原因；合格就是空列表。"""
    why = []
    if error:
        why.append(f"报错：{error}")
    if not answer.strip():
        why.append("没有回答")
    bad = [f"[{c['n']}] {c['status']}" for c in cites if c["status"] not in OK_STATUS]
    if bad:
        why.append("引用没读过或找不到：" + "、".join(bad))
    if missing := [m for m in q.get("must", []) if m not in answer]:
        why.append("缺：" + "、".join(missing))
    if found := [m for m in q.get("must_not", []) if m in answer]:
        why.append("不该出现：" + "、".join(found))
    return why


def cost(usage: dict, price: tuple[float, float, float] | None) -> float | None:
    """元。price = (输入, 缓存命中, 输出) 元 / 百万 token；没有单价就是 None。"""
    if not price:
        return None
    p_in, p_cached, p_out = price
    return ((usage["in"] - usage["cached"]) * p_in + usage["cached"] * (p_cached or p_in) + usage["out"] * p_out) / 1e6


class Api:
    def __init__(self, base: str):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机服务，不走系统代理

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 30):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        return self.op.open(req, timeout=timeout)

    def json(self, method: str, path: str, body: dict | None = None):
        with self.call(method, path, body) as r:
            return json.loads(r.read())


def ask(api: Api, q: dict) -> dict:
    """问一道题，返回这一次的记录。对话问完就删。"""
    t0 = time.time()
    tid, first, tools, rewrites, error = None, None, 0, 0, None
    try:
        with api.call("POST", "/api/chat", {"message": q["q"]}, timeout=900) as r:
            for line in r:
                e = json.loads(line)
                if e["t"] == "thread":
                    tid = e["id"]
                elif e["t"] == "delta" and first is None:
                    first = time.time() - t0
                elif e["t"] == "tool_start":
                    tools += 1
                elif e["t"] == "notice" and "补读" in e["text"]:
                    rewrites += 1
                elif e["t"] == "error":
                    error = e["message"]
        sec = time.time() - t0
        d = api.json("GET", f"/api/threads/{tid}")["display"][-1]
    finally:
        if tid:
            api.call("DELETE", f"/api/threads/{tid}").close()
    answer, cites = d.get("answer") or "", d.get("citations") or []
    usage = d.get("usage") or {"in": 0, "out": 0, "cached": 0}
    return {"id": q["id"], "sec": round(sec, 1), "first": None if first is None else round(first, 1),
            "tools": tools, "rechecks": sum(1 for b in d.get("blocks", []) if b["type"] == "check"),
            "rewrites": rewrites, "usage": usage, "cites": len(cites),
            "weak": sum(1 for c in cites if c["status"] == "weak"),
            "fail": judge(q, answer, cites, error or d.get("error")), "answer": answer}


def previous(out_dir: Path, name: str, now: str) -> dict | None:
    files = sorted(f for f in out_dir.glob(f"{name}-*.json") if f.stem != f"{name}-{now}")
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def summary(runs: list[dict], price) -> dict:
    total = {"in": 0, "out": 0, "cached": 0}
    for r in runs:
        for k in total:
            total[k] += r["usage"][k]
    c = cost(total, price)
    return {"sec": round(sum(r["sec"] for r in runs), 1), "usage": total,
            "cost": None if c is None else round(c, 2),
            "hit": round(total["cached"] * 100 / total["in"]) if total["in"] else 0,
            "passed": sum(1 for r in runs if not r["fail"]), "runs": len(runs),
            "rechecks": sum(r["rechecks"] for r in runs), "rewrites": sum(r["rewrites"] for r in runs)}


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实模型跑固定评测题（花钱）")
    ap.add_argument("set", help="题集 JSON，例如 tests/evalsets/示例.json")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--price", help="输入,缓存命中,输出 单价（元/百万 token），不填用研读设置里的")
    ap.add_argument("--only", help="只跑这几道题的 id，逗号分隔")
    ap.add_argument("--note", default="", help="这次跑的说明，例如「补读改成核对之后」，存进结果")
    a = ap.parse_args()

    spec = json.loads(Path(a.set).read_text(encoding="utf-8"))
    api = Api(f"http://127.0.0.1:{a.port}")
    try:
        projects = api.json("GET", "/api/projects")
        settings = api.json("GET", "/api/settings")
    except (urllib.error.URLError, OSError) as e:
        print(f"连不上研读（端口 {a.port}）：{e}。先启动研读再跑。")
        return 2
    lib = next(p for p in projects["items"] if p["id"] == projects["active"])["library_dir"]
    if Path(lib).name != spec["library"]:
        print(f"当前项目的资料库是「{Path(lib).name}」，这套题是照「{spec['library']}」写的。先在研读里切到那个项目。")
        return 2
    if a.price:
        price = tuple(float(x) for x in a.price.split(","))
        if len(price) != 3:
            print("--price 要写三个数：输入,缓存命中,输出")
            return 2
    else:
        price = (settings.get("price_in", 0), settings.get("price_cached", 0), settings.get("price_out", 0))
        price = price if price[0] or price[2] else None

    only = set(a.only.split(",")) if a.only else None
    todo = [q for q in spec["questions"] if not only or q["id"] in only]
    plan = [q for q in todo for _ in range(q.get("repeat", 1))]
    print(f"评测「{spec['name']}」：{len(plan)} 次问答，模型 {settings.get('model')}，思考 {settings.get('thinking')}。会花真钱。")
    runs = []
    for i, q in enumerate(plan, 1):
        r = ask(api, q)
        runs.append(r)
        c = cost(r["usage"], price)
        print(f"  {i}/{len(plan)} {q['id']:<6} {r['sec']:>6.1f} 秒  首字 {r['first'] or '-':>5}  工具 {r['tools']:>2}"
              f"  输入 {r['usage']['in']:>6}（命中 {r['usage']['cached']:>6}）输出 {r['usage']['out']:>5}"
              + (f"  {c:.2f} 元" if c is not None else "")
              + f"  核对 {r['rechecks']} 重写 {r['rewrites']}  "
              + ("合格" if not r["fail"] else "不合格：" + "；".join(r["fail"])), flush=True)

    now = time.strftime("%Y%m%d-%H%M%S")
    s = summary(runs, price)
    print(f"合计 {s['sec']} 秒" + (f"，{s['cost']} 元" if s["cost"] is not None else "")
          + f"，输入命中 {s['hit']}%，合格 {s['passed']}/{s['runs']}，核对 {s['rechecks']} 次、整份重写 {s['rewrites']} 次")

    out_dir = store.DATA / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    prev = previous(out_dir, spec["name"], now)
    if prev:
        p = prev["summary"]
        print(f"上一次（{prev['at']}{'，' + prev['note'] if prev.get('note') else ''}）：{p['sec']} 秒"
              + (f"，{p['cost']} 元" if p.get("cost") is not None else "") + f"，合格 {p['passed']}/{p['runs']}")
        for qid in dict.fromkeys(r["id"] for r in runs):
            old = [r["sec"] for r in prev["runs"] if r["id"] == qid]
            new = [r["sec"] for r in runs if r["id"] == qid]
            if old:
                print(f"  {qid:<6} 平均 {sum(old) / len(old):.1f} → {sum(new) / len(new):.1f} 秒")
    out = out_dir / f"{spec['name']}-{now}.json"
    out.write_text(json.dumps({"set": spec["name"], "at": now, "note": a.note, "model": settings.get("model"),
                               "thinking": settings.get("thinking"), "price": price, "summary": s, "runs": runs},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"结果存在 {out}")
    return 0 if s["passed"] == s["runs"] else 1


if __name__ == "__main__":
    sys.exit(main())
