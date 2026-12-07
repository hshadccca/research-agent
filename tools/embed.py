"""本地向量模型 bge-small-zh-v1.5：自动下载，用 numpy 做推理。

不用 onnxruntime，是因为它的新版本在旧 VC++ 运行库上一 import 就崩溃（0xC0000005），
而普通用户不一定有权限升级运行库。这个模型只有 4 层、宽 512，numpy 足够快，
只依赖 numpy 和 tokenizers，在哪台电脑上都能跑。
"""

import json
import math
import struct
import threading
from pathlib import Path

import httpx
import numpy as np

from store import DATA

MODEL_NAME = "bge-small-zh-v1.5"
MODEL_DIR = DATA / "models" / MODEL_NAME
FILES = {"tokenizer.json": 439_125, "model.safetensors": 95_827_648}  # 文件名: 字节数（用于校验完整性）
# 按顺序尝试的下载源：魔搭在国内通常最快，hf-mirror 备用
MIRRORS = [
    "https://www.modelscope.cn/models/BAAI/bge-small-zh-v1.5/resolve/master/{name}",
    "https://hf-mirror.com/BAAI/bge-small-zh-v1.5/resolve/main/{name}",
]
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："  # bge 中文模型官方建议的查询前缀
MAX_TOKENS = 512
DIM = 512


def model_ready() -> bool:
    return all((MODEL_DIR / n).is_file() and (MODEL_DIR / n).stat().st_size == size
               for n, size in FILES.items())


def download(progress=lambda done, total: None) -> None:
    """下载缺失的模型文件到 data/models/。progress(已下载字节, 总字节) 用于界面显示进度。"""
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    total = sum(FILES.values())
    done = sum(size for n, size in FILES.items()
               if (MODEL_DIR / n).is_file() and (MODEL_DIR / n).stat().st_size == size)
    progress(done, total)
    for name, size in FILES.items():
        target = MODEL_DIR / name
        if target.is_file() and target.stat().st_size == size:
            continue
        errors = []
        for tpl in MIRRORS:
            part = target.with_suffix(target.suffix + ".part")
            got = 0
            try:
                with httpx.stream("GET", tpl.format(name=name), timeout=60,
                                  follow_redirects=True) as r:
                    r.raise_for_status()
                    with open(part, "wb") as f:
                        for chunk in r.iter_bytes(1 << 20):
                            f.write(chunk)
                            got += len(chunk)
                            progress(done + got, total)
            except httpx.HTTPError as e:
                errors.append(f"{httpx.URL(tpl).host}：{e}")
                part.unlink(missing_ok=True)
                continue
            if got != size:
                errors.append(f"{httpx.URL(tpl).host}：文件大小不对（{got}/{size}）")
                part.unlink(missing_ok=True)
                continue
            part.replace(target)
            done += size
            break
        else:
            raise RuntimeError(f"模型文件 {name} 下载失败：" + "；".join(errors))


# ---------- 推理 ----------

def _load_safetensors(path: Path) -> dict[str, np.ndarray]:
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(n))
        raw = f.read()
    out = {}
    for name, info in header.items():
        if name == "__metadata__":
            continue
        a, b = info["data_offsets"]
        dtype = {"F32": np.float32, "I64": np.int64}[info["dtype"]]  # I64 是 position_ids 之类的缓冲区
        out[name.removeprefix("bert.")] = np.frombuffer(raw[a:b], dtype=dtype).reshape(info["shape"])
    return out


def _layer_norm(x, w, b, eps=1e-12):
    mu = x.mean(-1, keepdims=True)
    var = ((x - mu) ** 2).mean(-1, keepdims=True)
    return (x - mu) / np.sqrt(var + eps) * w + b


def _gelu(x: np.ndarray) -> np.ndarray:
    """GELU 的 tanh 近似，原地计算以减少临时数组。
    与精确的 erf 版相比误差 < 5e-4，对检索排序没有影响，速度约快一倍（GELU 是推理里最慢的一步）。"""
    i = x * x
    i *= x
    i *= np.float32(0.044715)
    i += x
    i *= np.float32(math.sqrt(2 / math.pi))
    np.tanh(i, out=i)
    i += 1
    i *= x
    i *= np.float32(0.5)
    return i


class Encoder:
    def __init__(self):
        from tokenizers import Tokenizer
        self.tok = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
        self.tok.no_padding()
        self.tok.enable_truncation(MAX_TOKENS)
        w = _load_safetensors(MODEL_DIR / "model.safetensors")
        self.word = w["embeddings.word_embeddings.weight"]
        self.pos = w["embeddings.position_embeddings.weight"]
        self.type0 = w["embeddings.token_type_embeddings.weight"][0]
        self.ln0 = (w["embeddings.LayerNorm.weight"], w["embeddings.LayerNorm.bias"])
        self.layers = []
        i = 0
        while f"encoder.layer.{i}.attention.self.query.weight" in w:
            p = f"encoder.layer.{i}."
            g = lambda k: w[p + k]  # noqa: E731
            qkv_w = np.concatenate([g("attention.self.query.weight"), g("attention.self.key.weight"),
                                    g("attention.self.value.weight")]).T.copy()
            qkv_b = np.concatenate([g("attention.self.query.bias"), g("attention.self.key.bias"),
                                    g("attention.self.value.bias")])
            self.layers.append((qkv_w, qkv_b,
                                g("attention.output.dense.weight").T.copy(), g("attention.output.dense.bias"),
                                g("attention.output.LayerNorm.weight"), g("attention.output.LayerNorm.bias"),
                                g("intermediate.dense.weight").T.copy(), g("intermediate.dense.bias"),
                                g("output.dense.weight").T.copy(), g("output.dense.bias"),
                                g("output.LayerNorm.weight"), g("output.LayerNorm.bias")))
            i += 1
        self.heads = 8
        self.lock = threading.Lock()  # 推理时的中间矩阵很大，同一时间只跑一批

    def _forward(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        B, T = ids.shape
        H, D = self.heads, DIM // self.heads
        x = self.word[ids] + self.pos[:T] + self.type0
        x = _layer_norm(x, *self.ln0)
        bias = ((1.0 - mask) * -1e9)[:, None, None, :].astype(np.float32)
        x = x.reshape(B * T, DIM)  # 二维矩阵乘法走 BLAS，比三维快约 3 倍
        for qkv_w, qkv_b, ow, ob, l1w, l1b, iw, ib, o2w, o2b, l2w, l2b in self.layers:
            qkv = (x @ qkv_w + qkv_b).reshape(B, T, 3, H, D).transpose(2, 0, 3, 1, 4)
            q, k, v = qkv[0], qkv[1], qkv[2]
            s = q @ k.transpose(0, 1, 3, 2)
            s *= np.float32(1 / math.sqrt(D))
            s += bias
            s -= s.max(-1, keepdims=True)
            np.exp(s, out=s)
            s /= s.sum(-1, keepdims=True)
            ctx = (s @ v).transpose(0, 2, 1, 3).reshape(B * T, DIM)
            x = _layer_norm(x + ctx @ ow + ob, l1w, l1b)
            x = _layer_norm(x + _gelu(x @ iw + ib) @ o2w + o2b, l2w, l2b)
        x = x.reshape(B, T, DIM)
        cls = x[:, 0]
        return cls / np.linalg.norm(cls, axis=1, keepdims=True)

    def encode(self, texts: list[str], batch: int = 16) -> np.ndarray:
        """返回 L2 归一化的向量（float32，形状 [n, 512]），点积即余弦相似度。"""
        encs = self.tok.encode_batch(texts)
        order = sorted(range(len(texts)), key=lambda i: len(encs[i].ids))  # 长度相近的放一批，少补齐
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        with self.lock:
            for s in range(0, len(order), batch):
                idx = order[s:s + batch]
                T = max(len(encs[i].ids) for i in idx)
                ids = np.zeros((len(idx), T), dtype=np.int64)
                mask = np.zeros((len(idx), T), dtype=np.float32)
                for r, i in enumerate(idx):
                    n = len(encs[i].ids)
                    ids[r, :n] = encs[i].ids
                    mask[r, :n] = 1
                out[idx] = self._forward(ids, mask)
        return out

    def encode_query(self, query: str) -> np.ndarray:
        return self.encode([QUERY_PREFIX + query])[0]


_encoder: Encoder | None = None
_encoder_lock = threading.Lock()


def encoder() -> Encoder:
    """模型已下载时返回编码器（首次调用加载约 1 秒）。"""
    global _encoder
    with _encoder_lock:
        if _encoder is None:
            _encoder = Encoder()
        return _encoder
