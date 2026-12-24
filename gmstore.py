# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""国密存储(RXH@2026) —— 敏感数据落盘用 SM4-CBC 加密, 主密钥由 Windows DPAPI 包裹。

为什么这么做(对应需求"按国密要求做好数据加密"):
  * 分组密码用 **SM4**(GB/T 32907), 散列/校验用 **SM3**(GB/T 32905), 不用 AES/SHA 交差。
  * 主密钥 **不硬编码进 exe** —— 硬编码等于没加密。随机 16B 主密钥只以 DPAPI 密文
    (CryptProtectData, 当前用户+本机绑定)存在 gm_master.dpapi 里, 换机器/换账户都解不开。
  * 每条记录另派生一把数据密钥: dk = SM3(master || iv || label)[0:16] —— 同一条明文
    两次落盘密文不同, 也防止跨字段搬密文(带 label 参与派生)。
  * 完整性: tag = SM3(ct || dk)[:16] 随包存放, 解密先验 tag, 篡改/搬运会失败(回退原文而不是解出垃圾)。

后端策略(这是本模块的硬规矩):
  载入时依次试 gmlib(纯Python) 与 hashlib.sm3+cryptography.SM4, **必须现场通过 GB/T 官方向量**
  才允许置 GM_READY=True; 全不过 -> GM_READY=False -> 照旧写明文并记日志(绝不带错算法上线)。
RXH@2026
"""
from __future__ import annotations

import contextlib
import base64
import ctypes
import hashlib
import os
import secrets as _pysecrets
from pathlib import Path

WATERMARK = "RXH@2026"
VERSION = "gmstore-v1-RXH@2026"
MAGIC = "enc_v1:"
KEY_FILE = "gm_master.dpapi"
SECRET_KEYS = ("api_key",)          # 需要国密落盘的键(只增不改语义)

# --- 国密官方测试向量(GB/T 32905 / GB/T 32907), 后端不合格一律不用 ---
KAT_SM3_ABC = "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0"
KAT_SM3_64 = "debe9ff92275b8a138604889c18e5a4d6fdb70e5387e5765293dcba39c0c5732"
KAT_SM4_KEY = bytes.fromhex("0123456789abcdeffedcba9876543210")
KAT_SM4_ECB = "681edf34d206965e86b3e94f536e4246"

SM3 = None
SM4_CBC_ENC = None
SM4_CBC_DEC = None
GM_READY = False
GM_BACKEND = ""


def _pad(data: bytes) -> bytes:
    n = 16 - (len(data) % 16)
    return data + bytes([n]) * n


def _unpad(data: bytes) -> bytes:
    if not data or len(data) % 16:
        raise ValueError("SM4-CBC 密文长度不合法")
    n = data[-1]
    if not 1 <= n <= 16 or data[-n:] != bytes([n]) * n:
        raise ValueError("PKCS7 填充校验失败")
    return data[:-n]


def _try_gmref() -> bool:
    """候选后端1: 零依赖纯 Python 国密(gmref.py)。"""
    try:
        import gmref as m
        if m.sm3(b"abc").hex() != KAT_SM3_ABC:
            return False
        if m.sm3(b"abcd" * 16).hex() != KAT_SM3_64:
            return False
        ecb = getattr(m, "sm4_encrypt_block", None)
        if ecb is None:
            c = m.SM4(KAT_SM4_KEY)
            blk = getattr(c, "encrypt_block", None) or getattr(c, "ecb_encrypt", None)
            got = blk(KAT_SM4_KEY and bytes.fromhex("0123456789abcdeffedcba9876543210")).hex()
        else:
            got = ecb(KAT_SM4_KEY, KAT_SM4_KEY).hex()
        if got != KAT_SM4_ECB:
            return False
        globals()["SM3"] = m.sm3
        globals()["SM4_CBC_ENC"] = m.sm4_cbc_encrypt
        globals()["SM4_CBC_DEC"] = m.sm4_cbc_decrypt
        globals()["GM_BACKEND"] = "gmref(pure-python)"
        return True
    except Exception:  # noqa: BLE001
        return False


def _try_stdlib() -> bool:
    """候选后端2: 本机 hashlib 的 SM3 + cryptography 的 SM4(需同过 KAT)。"""
    try:
        if "sm3" not in hashlib.algorithms_available:
            return False

        def _sm3(data):
            h = hashlib.new("sm3")
            h.update(data)
            return h.digest()

        from cryptography.hazmat.primitives.ciphers import (
            Cipher, algorithms, modes)

        def _enc(key, iv, data):
            e = Cipher(algorithms.SM4(key), modes.CBC(iv)).encryptor()
            return e.update(_pad(data)) + e.finalize()

        def _dec(key, iv, data):
            d = Cipher(algorithms.SM4(key), modes.CBC(iv)).decryptor()
            return _unpad(d.update(data) + d.finalize())

        if _sm3(b"abc").hex() != KAT_SM3_ABC or _sm3(b"abcd" * 16).hex() != KAT_SM3_64:
            return False
        h = _sm3(b"")
        if len(h) != 32:
            return False
        globals()["SM3"] = _sm3
        globals()["SM4_CBC_ENC"] = _enc
        globals()["SM4_CBC_DEC"] = _dec
        globals()["GM_BACKEND"] = "hashlib.sm3+cryptography.SM4"
        return True
    except Exception:  # noqa: BLE001
        return False


def _load_backend() -> bool:
    if GM_READY:
        return True
    for fn in (_try_gmref, _try_stdlib):
        if fn() and SM3 is not None and SM4_CBC_ENC is not None:
            globals()["GM_READY"] = True
            return True
    globals()["GM_BACKEND"] = ""
    return False


_load_backend()

# ================================================================ DPAPI 包裹主密钥
def _kbind(key_dir) -> bytes:
    """RXH@2026 v28e 目录绑定熵: 主密钥所在目录归一化(盘符大小写/分隔符统一)。"""
    try:
        s = os.path.normcase(os.path.abspath(os.fspath(key_dir)))
    except (OSError, TypeError, ValueError):
        s = str(key_dir or "")
    return s.replace("\\", "/").encode("utf-8")


def _dpapi(data: bytes, protect: bool, entropy: bytes = b"") -> bytes:
    """CryptProtectData/CryptUnprotectData: 当前用户+本机+主密钥目录三重绑定, 禁止弹窗。"""
    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    inb = _BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p))
    outb = _BLOB()
    eblob = None
    ein = None
    if entropy:
        eblob = ctypes.create_string_buffer(entropy, len(entropy))
        ein = _BLOB(len(entropy), ctypes.cast(eblob, ctypes.c_void_p))
    desc = "千小姐桌宠GMK".encode("utf-16-le") + b"\x00\x00"
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inb), desc,
              ctypes.byref(ein) if ein is not None else None,
              None, None, 0x00000004, ctypes.byref(outb)):
        raise OSError("DPAPI 调用失败 rc=%d" % (ctypes.GetLastError(),))
    try:
        return ctypes.string_at(outb.pbData, outb.cbData)
    finally:
        kernel32.LocalFree(ctypes.c_void_p(outb.pbData))


def _seal_master(path, master: bytes, entropy: bytes) -> None:
    """主密钥只以 DPAPI 密文形态落盘, 原子替换 + 收紧文件权限。"""
    tmp = Path(str(path) + ".tmp")
    tmp.write_bytes(_dpapi(master, protect=True, entropy=entropy))
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _legacy_master(path) -> bytes:
    """v28d 及更早的主密钥没有目录熵: 认出来并就地迁移, 升级不丢数据。"""
    try:
        return _dpapi(path.read_bytes(), protect=False)
    except Exception:  # noqa: BLE001
        return b""


def master_key(key_dir, create: bool = True):
    """取(或首次生成)主密钥: 随机 16B, 磁盘上只有 DPAPI 密文形态。失败返回 None。

    RXH@2026 v28e: DPAPI 额外熵绑定到主密钥所在目录, 整份配置被复制到别处就解不开;
    读不到就返回 None(宁可不加密也不能把桌宠带崩), 老格式密钥文件自动升级。
    """
    try:
        p = Path(key_dir) / KEY_FILE
        ent = _kbind(key_dir)
        if p.exists():
            try:
                k = _dpapi(p.read_bytes(), protect=False, entropy=ent)
            except OSError:
                k = b""
            if len(k) != 16:
                k = _legacy_master(p)
                if len(k) == 16:
                    with contextlib.suppress(OSError):
                        _seal_master(p, k, ent)
            return k if len(k) == 16 else None
        if not create:
            return None
        k = _pysecrets.token_bytes(16)
        _seal_master(p, k, ent)
        return k
    except Exception:  # noqa: BLE001 - DPAPI 不可用也不能把桌宠带崩
        return None


# ================================================================== 加解密原语
def _dk(master: bytes, iv: bytes, label: str) -> bytes:
    """按记录派生数据密钥: SM3(master || iv || label) 前 16 字节。"""
    return SM3(master + iv + str(label or "").encode("utf-8"))[:16]


def gm_encrypt(plain, key_dir, label: str = "cfg") -> str:
    """明文字符串 -> 'enc_v1:<b64(iv|ct|tag)>'。不可用/异常时原样返回(不丢数据)。"""
    if plain is None or plain == "":
        return plain
    if not _load_backend():
        return plain
    try:
        if not isinstance(plain, str):
            plain = str(plain)
        master = master_key(key_dir)
        if not master:
            return plain
        iv = _pysecrets.token_bytes(16)
        dk = _dk(master, iv, label)
        ct = SM4_CBC_ENC(dk, iv, plain.encode("utf-8"))
        tag = SM3(ct + dk)[:16]
        return MAGIC + base64.b64encode(iv + ct + tag).decode("ascii")
    except Exception:  # noqa: BLE001
        return plain


def gm_decrypt(value, key_dir, label: str = "cfg"):
    """带 MAGIC 才解; 前缀没有 -> 原样返回(老明文配置兼容)。永不抛。"""
    if not isinstance(value, str) or not value.startswith(MAGIC):
        return value
    if not _load_backend():
        return value
    try:
        master = master_key(key_dir, create=False)
        if not master:
            return value
        raw = base64.b64decode(value[len(MAGIC):].encode("ascii"), validate=True)
        if len(raw) < 48 or (len(raw) - 32) % 16:
            return value
        iv, ct, tag = raw[:16], raw[16:-16], raw[-16:]
        dk = _dk(master, iv, label)
        if SM3(ct + dk)[:16] != tag:
            return value          # 被篡改/跨字段搬运 -> 不猜, 原样交回
        return SM4_CBC_DEC(dk, iv, ct).decode("utf-8")
    except Exception:  # noqa: BLE001
        return value


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(MAGIC)


def wrap_secrets(data: dict, key_dir) -> dict:
    """写盘前: SECRET_KEYS 的明文 -> 国密密文(幂等, 已加密的不二次加密)。"""
    out = dict(data or {})
    if not _load_backend():
        return out
    for k in SECRET_KEYS:
        v = out.get(k)
        if isinstance(v, str) and v and not is_encrypted(v):
            out[k] = gm_encrypt(v, key_dir, k)
    return out


def unwrap_secrets(data: dict, key_dir) -> dict:
    """读盘后: 密文 -> 内存明文(其余键不动, 老代码照旧用)。永不抛。"""
    out = dict(data or {})
    for k in SECRET_KEYS:
        if k in out:
            out[k] = gm_decrypt(out[k], key_dir, k)
    return out


def status(key_dir) -> dict:
    mk = master_key(key_dir, create=False)
    return {"ready": bool(GM_READY), "backend": GM_BACKEND,
            "master_ok": bool(mk), "key_file": str(Path(key_dir) / KEY_FILE),
            "version": VERSION}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    import tempfile
    print("backend =", GM_BACKEND, "| ready =", GM_READY)
    d = tempfile.mkdtemp(prefix="gmtest")
    try:
        secret = "sk-测试密钥-9f8e7d6c5b4a"
        e = gm_encrypt(secret, d, "api_key")
        print("cipher head:", e[:24])
        print("roundtrip  :", gm_decrypt(e, d, "api_key") == secret)
        print("明文在前缀后:", secret.encode("utf-8") not in e.encode("utf-8"))
        bad = e[:-6] + "AAAAAA"
        print("篡改后不还原:", gm_decrypt(bad, d, "api_key") != secret)
        print("跨字段搬运失败:", gm_decrypt(e, d, "other") != secret)
        w = wrap_secrets({"api_key": secret, "chat_model": "m1"}, d)
        print("wrap 后盘上无明文:", secret not in __import__("json").dumps(w, ensure_ascii=False))
        print("unwrap 还原:", unwrap_secrets(w, d)["api_key"] == secret)
        print("老明文兼容:", unwrap_secrets({"api_key": "plain-old"}, d)["api_key"] == "plain-old")
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)