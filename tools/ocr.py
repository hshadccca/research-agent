"""识别图片里的文字：扫描件、架构图、截图里的字写进抽取文本，才能被检索到。

都用系统自带或系统包管理器装的引擎，本地运行、不花钱、不用研读另外下载模型：
- Windows：系统自带的 OCR（Windows.Media.Ocr，经 pywinrt 调用），中文版 Windows 自带中文识别语言。
- macOS：系统自带的 Vision 框架（经 pyobjc 调用），中文识别要 macOS 11 及以上。
- Linux：tesseract 命令行（要自己用包管理器装上，连同中文语言包 chi_sim）。
引擎用不了时 available() 如实返回原因，界面上显示「这台电脑用不了：原因」，图照旧只留「[图 n]」占位、
用 view_image 看——这是设计好的退路，不是故障。
"""

import asyncio
import io
import shutil
import subprocess
import sys
from functools import lru_cache

from store import load_settings, settings_rev

MAX_SIDE = 4000      # Windows OCR 认的最大边长是 10000，再大也只是更慢；超过就等比缩小
MIN_SIDE = 800       # 太小的图字只有几个像素，放大一些识别率明显好


@lru_cache(maxsize=1)
def _engine():
    """返回 (识别函数 png -> 行列表, 不可用的原因)。引擎只找一次。"""
    if sys.platform == "win32":
        return _windows_engine()
    if sys.platform == "darwin":
        return _mac_engine()
    return _tesseract_engine()


def _windows_engine():
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
    except ImportError:
        return None, "缺少 winrt 组件，重新运行 start.bat 会自动安装"
    engine = OcrEngine.try_create_from_language(Language("zh-Hans-CN")) \
        or OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        return None, "系统里没有可用的识别语言：在「设置 → 时间和语言 → 语言」里给中文装上「光学字符识别」"
    return (lambda png: asyncio.run(_recognize_windows(engine, png))), ""


def _mac_engine():
    try:
        import Vision
        from Foundation import NSData
    except ImportError:
        return None, "缺少 pyobjc 的 Vision 组件，重新运行 start.sh 会自动安装"
    langs = ["zh-Hans", "en-US"]
    try:   # 中文从第 2 版识别开始支持（macOS 11）；macOS 10.15 只有第 1 版，认不了中文
        supported, _ = Vision.VNRecognizeTextRequest.supportedRecognitionLanguagesForTextRecognitionLevel_revision_error_(
            Vision.VNRequestTextRecognitionLevelAccurate, Vision.VNRecognizeTextRequestRevision2, None)
    except AttributeError:
        supported = []
    if "zh-Hans" not in (supported or []):
        return None, "这台 Mac 的系统版本认不了中文（要 macOS 11 及以上）"

    def recognize(png: bytes) -> list[str]:
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLanguages_(langs)
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(NSData.dataWithBytes_length_(png, len(png)), None)
        ok, err = handler.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError(f"系统识别文字出错：{err}")
        # 坐标原点在左下角：按行的上沿从上往下、同一行从左往右排
        obs = sorted(req.results() or [], key=lambda o: (-round(o.boundingBox().origin.y + o.boundingBox().size.height, 2),
                                                         o.boundingBox().origin.x))
        return [str(o.topCandidates_(1)[0].string()) for o in obs if o.topCandidates_(1)]
    return recognize, ""


TESSERACT_HINT = "Ubuntu / Debian：sudo apt install tesseract-ocr tesseract-ocr-chi-sim；Fedora：sudo dnf install tesseract tesseract-langpack-chi_sim"


def _tesseract_engine():
    exe = shutil.which("tesseract")
    if not exe:
        return None, f"没有装识别文字的引擎 tesseract（{TESSERACT_HINT}）"
    try:
        langs = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20).stdout.split()
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"tesseract 运行不了：{e}"
    if "chi_sim" not in langs:
        return None, f"tesseract 没有中文语言包 chi_sim（{TESSERACT_HINT}）"
    lang = "chi_sim+eng" if "eng" in langs else "chi_sim"

    def recognize(png: bytes) -> list[str]:
        r = subprocess.run([exe, "stdin", "stdout", "-l", lang], input=png, capture_output=True, timeout=120)
        if r.returncode:
            raise RuntimeError(f"tesseract 识别出错：{r.stderr.decode('utf-8', 'replace').strip()[:200]}")
        # tesseract 也会在汉字之间插空格，和 Windows 一样按词拼回去
        return [_join(line.split()) for line in r.stdout.decode("utf-8", "replace").splitlines()]
    return recognize, ""


def available() -> tuple[bool, str]:
    engine, reason = _engine()
    return engine is not None, reason


_on = {"rev": None, "value": False}


def enabled() -> bool:
    """引擎可用并且设置里开着。抽取缓存和索引的版本戳都带着它，所以每个文件都会问一次：
    设置没变就用上次的结果（store.settings_rev），免得检索时为每个文件读一遍 settings.json。"""
    rev = settings_rev()
    if _on["rev"] != rev:
        _on.update(rev=rev, value=bool(load_settings().get("ocr", True)) and available()[0])
    return _on["value"]


def _png(data: bytes) -> tuple[bytes, int, int]:
    """统一转成 RGB 的 PNG，并把边长调到识别合适的范围（CMYK JPEG、调色板图、超大扫描页都能处理）。"""
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert("RGB")
    w, h = im.size
    scale = min(MAX_SIDE / max(w, h), max(1.0, MIN_SIDE / max(w, h)))
    if scale != 1:
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), *im.size


def _join(words: list[str]) -> str:
    """Windows OCR 和 tesseract 都把汉字一个个隔开；拼回一行时只在两边都是字母数字时才保留空格。"""
    out = ""
    for w in words:
        if out and out[-1].isascii() and out[-1].isalnum() and w[:1].isascii() and w[:1].isalnum():
            out += " "
        out += w
    return out


async def _recognize_windows(engine, png: bytes) -> list[str]:
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    stream.seek(0)
    bitmap = await (await BitmapDecoder.create_async(stream)).get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    return [_join([w.text for w in line.words]) for line in result.lines]


def recognize(data: bytes) -> list[str]:
    """一张图里的文字，一行一项，按图里从上到下的顺序。没有字时返回空列表。"""
    engine, reason = _engine()
    if engine is None:
        raise RuntimeError(reason)
    png, _, _ = _png(data)
    return [line for line in engine(png) if line.strip()]
