"""Key 加密保存，都交给系统自带的钥匙串，不加依赖：

- Windows：DPAPI（CryptProtectData），经 ctypes 调用。密文绑在当前 Windows 账号上。
- macOS：「钥匙串访问」里存一把随机主密钥（security 命令），Key 用它加密后写进 settings.json。
- Linux：同样的主密钥存进桌面的 Secret Service（GNOME 钥匙圈 / KWallet，secret-tool 命令）。

settings.json 被拷走、被别的账号读到，都解不开；本人登录时程序解密不用输入任何口令。
代价是换电脑、换账号后旧 Key 解不开，要在设置里重填——load_settings 把解不开的 Key 当作没填，
unreadable_secrets 告诉界面是哪几个，不会悄悄失效。

没有钥匙串可用（Linux 没装 secret-tool、没有桌面会话）时 Key 是明文，写文件时把权限收成只有本人可读；
下次启动钥匙串可用了，load_settings 会把明文加密写回。

Mac / Linux 的加密只用标准库：主密钥派生出加密钥和校验钥，HMAC-SHA256 计数器模式生成密钥流异或加密，
再对随机数 + 密文算 HMAC 校验，被改过或换了主密钥都会校验失败。
"""

import base64
import binascii
import hmac
import os
import shutil
import subprocess
import sys
from functools import lru_cache

PREFIX = "dpapi:"   # Windows DPAPI 密文
KC_PREFIX = "kc:"   # 钥匙串主密钥加密的密文（macOS / Linux）
_ENTROPY = b"yandu-settings-v1"   # 附加熵：别的程序就算以同一账号运行，不知道它也解不开
_SERVICE, _ACCOUNT = "yandu", "settings-key"   # 主密钥在钥匙串里的名字
_NONCE = 16
_TAG = 16
PLATFORM = sys.platform   # 模块里只认这一个，自检能单独换掉它而不动整个进程的 sys.platform


def backend() -> str:
    """当前用哪种加密：dpapi / keychain；空字符串表示没有可用的钥匙串，Key 只能明文保存。"""
    if PLATFORM == "win32":
        return "dpapi"
    return "keychain" if _master() else ""


def available() -> bool:
    return bool(backend())


def is_sealed(value) -> bool:
    return isinstance(value, str) and value.startswith((PREFIX, KC_PREFIX))


def seal(plain: str) -> str:
    """加密成可以写进 JSON 的字符串。空值不加密；没有钥匙串时原样返回。"""
    if not plain:
        return plain
    kind = backend()
    if kind == "dpapi":
        return PREFIX + base64.b64encode(_crypt(plain.encode("utf-8"), protect=True)).decode("ascii")
    if kind == "keychain":
        return KC_PREFIX + base64.b64encode(_kc_seal(_master(), plain.encode("utf-8"))).decode("ascii")
    return plain


def reveal(value: str) -> str:
    """解密。解不开（换了电脑或账号、文件被改坏、钥匙串里的主密钥没了）抛 ValueError，原因写给用户看。"""
    if not is_sealed(value):
        return value
    if value.startswith(PREFIX):
        if PLATFORM != "win32":
            raise ValueError("这个 Key 是在 Windows 上加密保存的，这台电脑解不开，请在设置里重新填写")
        try:
            return _crypt(base64.b64decode(value[len(PREFIX):], validate=True), protect=False).decode("utf-8")
        except (OSError, binascii.Error, UnicodeDecodeError) as e:
            raise ValueError("这个 Key 是在另一台电脑或另一个 Windows 账号下保存的（或文件被改坏了），这里解不开，请在设置里重新填写") from e
    if PLATFORM == "win32":
        raise ValueError("这个 Key 是在 Mac 或 Linux 上加密保存的，这台电脑解不开，请在设置里重新填写")
    master = _master()
    if not master:
        raise ValueError("这个 Key 加密用的主密钥在系统钥匙串里，现在打不开钥匙串（没有桌面会话或钥匙串锁着），请解锁后重启研读，或在设置里重新填写")
    try:
        return _kc_reveal(master, base64.b64decode(value[len(KC_PREFIX):], validate=True)).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeDecodeError) as e:
        raise ValueError("这个 Key 是在另一台电脑或另一个账号下保存的（或文件被改坏了），这里解不开，请在设置里重新填写") from e


# ---------- macOS / Linux：钥匙串里的主密钥 + 标准库加密 ----------

def _keys(master: bytes) -> tuple[bytes, bytes]:
    return hmac.digest(master, b"enc", "sha256"), hmac.digest(master, b"mac", "sha256")


def _stream(key: bytes, nonce: bytes, n: int) -> bytes:
    out = b"".join(hmac.digest(key, nonce + i.to_bytes(4, "big"), "sha256") for i in range((n + 31) // 32))
    return out[:n]


def _kc_seal(master: bytes, data: bytes) -> bytes:
    enc, mac = _keys(master)
    nonce = os.urandom(_NONCE)
    ct = bytes(a ^ b for a, b in zip(data, _stream(enc, nonce, len(data))))
    return nonce + ct + hmac.digest(mac, nonce + ct, "sha256")[:_TAG]


def _kc_reveal(master: bytes, blob: bytes) -> bytes:
    if len(blob) < _NONCE + _TAG:
        raise ValueError("密文太短")
    enc, mac = _keys(master)
    nonce, ct, tag = blob[:_NONCE], blob[_NONCE:-_TAG], blob[-_TAG:]
    if not hmac.compare_digest(tag, hmac.digest(mac, nonce + ct, "sha256")[:_TAG]):
        raise ValueError("校验不通过")
    return bytes(a ^ b for a, b in zip(ct, _stream(enc, nonce, len(ct))))


@lru_cache(maxsize=1)
def _master() -> bytes | None:
    """钥匙串里的主密钥，没有就生成一把存进去。钥匙串用不了返回 None。每个进程只问一次钥匙串。"""
    if PLATFORM == "win32":
        return None
    hexkey = _keychain_read()
    if hexkey is None:
        fresh = os.urandom(32).hex()
        if not _keychain_write(fresh):
            return None
        hexkey = _keychain_read()          # 读回来确认真存进去了，再拿它加密
        if hexkey != fresh:
            return None
    try:
        key = bytes.fromhex(hexkey)
    except ValueError:
        return None
    return key if len(key) == 32 else None


def _run(args: list[str], stdin: str = "") -> subprocess.CompletedProcess | None:
    """调钥匙串命令。主密钥只走标准输入输出，不出现在命令行参数里（别的进程用 ps 能看到参数）。
    钥匙串锁着时系统可能弹窗等解锁，限时 30 秒，超时当作用不了。"""
    try:
        return subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _keychain_read() -> str | None:
    if PLATFORM == "darwin":
        r = _run(["security", "find-generic-password", "-s", _SERVICE, "-a", _ACCOUNT, "-w"])
    elif shutil.which("secret-tool"):
        r = _run(["secret-tool", "lookup", "service", _SERVICE, "account", _ACCOUNT])
    else:
        return None
    value = (r.stdout.strip() if r and r.returncode == 0 else "")
    return value or None


def _keychain_write(hexkey: str) -> bool:
    if PLATFORM == "darwin":
        # security -i 从标准输入读命令，主密钥不进命令行参数
        r = _run(["security", "-i"], f"add-generic-password -U -s {_SERVICE} -a {_ACCOUNT} -l 研读设置密钥 -w {hexkey}\n")
    elif shutil.which("secret-tool"):
        r = _run(["secret-tool", "store", "--label=研读设置密钥", "service", _SERVICE, "account", _ACCOUNT], hexkey)
    else:
        return False
    return bool(r and r.returncode == 0)


# ---------- Windows：DPAPI ----------

def _crypt(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes) -> Blob:
        buf = ctypes.create_string_buffer(b, len(b))
        return Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    src, entropy, out = blob(data), blob(_ENTROPY), Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    UI_FORBIDDEN = 0x1   # 不许弹任何对话框：服务在后台运行
    if not fn(ctypes.byref(src), None, ctypes.byref(entropy), None, None, UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
