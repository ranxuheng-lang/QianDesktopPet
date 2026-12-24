# -*- coding: utf-8 -*-  # RXH@2026 千小姐桌宠 · 源码水印
# RXH@2026  千小姐桌宠 · 源码水印
# ============================================================================
# gmref.py -- 零第三方依赖的纯 Python 国密 SM3 + SM4 兜底后端 (RXH@2026)
#
# 覆盖: SM3 杂凑(GB/T 32905-2016) + SM4 分组密码(GB/T 32907-2016) 的
#       单块 ECB、CBC(自带 PKCS7 填充)、CTR(不填充, 加解密同函数)。
# 用途: 目标机器的 OpenSSL 不一定带国密(sm3 不在 hashlib.algorithms_available,
#       或 cryptography 根本没装), 这时 gmstore.py 仍能靠纯 Python 通过同一套
#       GB/T 官方向量, 不至于退化成写明文。
# 依赖: 仅 stdlib(struct)。hashlib / cryptography 只在 __main__ 自检里当参照。
#
# S 盒来源(硬性纪律, 前人在此栽过两次): _SM4_SBOX_HEX **不是手抄的**。
#   它由生成脚本从 X:\QianDemo\work\gmlib.py 的 _SM4_SBOX 程序化抽取
#   (正则取 8 段 hex -> 拼接 -> assert len==512 / 前缀 d690e9fe... -> 写入本文件),
#   并在导入时用 _sbox_selfcheck() 二次锁死: 长度 256 字节、前 16 字节、
#   是否为 0..255 的一个排列、以及加权指纹 _SBOX_FINGERPRINT 逐项校验。
#   任一不符直接 raise ImportError, 宁可后端不可用, 也不带一张错表上线 ——
#   错表的症状恰好是"自己加解密能还原, 但与国密标准不兼容", 最阴的那种。
#
# 本文件已实测与本机 hashlib.sm3 / cryptography SM4 逐字节一致, 见 __main__。
# RXH@2026
# ============================================================================
from __future__ import annotations

import struct

WATERMARK = "RXH@2026"
VERSION = "gmref-v1-RXH@2026"
AVAILABLE = True

_M32 = 0xFFFFFFFF
_BLOCK = 16


def _rotl(x: int, n: int) -> int:
    # 32 位循环左移, 对应标准里的 <<<
    x &= _M32
    n &= 31
    return x if n == 0 else ((x << n) | (x >> (32 - n))) & _M32


def _xor16(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


# ==================================================================== SM3
# 6.1 初始值 IV(GB/T 32905-2016 表2)
_IV = (0x7380166F, 0x4914B2B9, 0x172442D7, 0xDA8A0600,
       0xA96F30BC, 0x163138AA, 0xE38DEE4D, 0xB0FB0E4E)
# 6.2 轮常数 T_j: 0<=j<=15 取 79CC4519, 16<=j<=63 取 7A879D8A
#       (此常数由两条 GB/T 官方向量 + 与本机 hashlib.sm3 的 300 组对拍钉死;
#        网上常见的 0x748F8266 在本机实测 0/15 不匹配, 属误传, 别改回去。)
_T_J_LO = 0x79CC4519
_T_J_HI = 0x7A879D8A


def _p0(x: int) -> int:
    # P0(X) = X ^ (X<<<9) ^ (X<<<17)
    return x ^ _rotl(x, 9) ^ _rotl(x, 17)


def _p1(x: int) -> int:
    # P1(X) = X ^ (X<<<15) ^ (X<<<23)
    return x ^ _rotl(x, 15) ^ _rotl(x, 23)


def _sm3_cf(v, blk: bytes):
    # 压缩函数 CF: 64 字节分组 -> 新的 8 个 32 位字
    w = list(struct.unpack(">16I", blk))
    for j in range(16, 68):
        w.append(_p1(w[j - 16] ^ w[j - 9] ^ _rotl(w[j - 3], 15))
                 ^ _rotl(w[j - 13], 7) ^ w[j - 6])
    wprime = [w[j] ^ w[j + 4] for j in range(64)]
    a, b, c, d, e, f, g, h = v
    for j in range(64):
        t = _T_J_LO if j < 16 else _T_J_HI
        ss1 = _rotl((_rotl(a, 12) + e + _rotl(t, j)) & _M32, 7)
        ss2 = ss1 ^ _rotl(a, 12)
        if j < 16:
            ff = a ^ b ^ c
            gg = e ^ f ^ g
        else:
            ff = (a & b) | (a & c) | (b & c)
            gg = (e & f) | ((e ^ _M32) & g)
        tt1 = (ff + d + ss2 + wprime[j]) & _M32
        tt2 = (gg + h + ss1 + w[j]) & _M32
        d, c, b, a = c, _rotl(b, 9), a, tt1
        h, g, f, e = g, _rotl(f, 19), e, _p0(tt2)
    return [v[0] ^ a, v[1] ^ b, v[2] ^ c, v[3] ^ d,
            v[4] ^ e, v[5] ^ f, v[6] ^ g, v[7] ^ h]


def sm3(data: bytes) -> bytes:
    # SM3 杂凑 -> 32 字节。空输入同样要走一遍填充+压缩。
    if isinstance(data, str):
        data = data.encode("utf-8")
    data = bytes(data)
    bits = len(data) * 8
    data += b"\x80"
    while len(data) % 64 != 56:
        data += b"\x00"
    data += struct.pack(">Q", bits & 0xFFFFFFFFFFFFFFFF)
    v = list(_IV)
    for off in range(0, len(data), 64):
        v = _sm3_cf(v, data[off:off + 64])
    return struct.pack(">8I", *v)


def sm3_hex(data: bytes) -> str:
    return sm3(data).hex()


# ==================================================================== SM4
# GB/T 32907-2016 表1 的 tau 替换盒, 16x16 行主序展开成 256 字节。
# 由脚本从 work/gmlib.py 程序化抽取注入(见文件头注释), 不要手改这里。
_SM4_SBOX_HEX = "d690e9fecce13db716b614c228fb2c052b679a762abe04c3aa441326498606999c4250f491ef987a33540b43edcfac62e4b31ca9c908e89580df94fa758f3fa64707a7fcf37317ba83593c19e6854fa8686b81b27164da8bf8eb0f4b70569d351e240e5e6358d1a225227c3b01217887d40046579fd327524c3602e7a0c4c89eeabf8ad240c738b5a3f7f2cef96115a1e0ae5da49b341a55ad933230f58cb1e31df6e22e8266ca60c02923ab0d534e6fd5db3745defd8e2f03ff6a726d6c5b518d1baf92bbddbc7f11d95c411f105ad80ac13188a5cd7bbd2d74d012b8e5b4b08969974a0c96777e65b9f109c56ec68418f07dec3adc4d2079ee5f3ed7cb3948"
SM4_SBOX = bytes.fromhex(_SM4_SBOX_HEX)
# 加权指纹: 抽取时一并算出注入, 用于识破"看着对其实抄错一位"
_SBOX_FINGERPRINT = 0x00405A53


def _sbox_selfcheck() -> None:
    if len(SM4_SBOX) != 256:
        raise ImportError("gmref: SM4 S 盒长度应为 256 字节, 实为 %d" % len(SM4_SBOX))
    if SM4_SBOX[:16].hex() != "d690e9fecce13db716b614c228fb2c05":
        raise ImportError("gmref: SM4 S 盒前 16 字节不符 GB/T 32907 表1")
    if sorted(SM4_SBOX) != list(range(256)):
        raise ImportError("gmref: SM4 S 盒不是 0..255 的排列, 表已损坏")
    fp = 0
    for idx, val in enumerate(SM4_SBOX):
        fp = (fp + (idx + 1) * val) & 0xFFFFFFFF
    if fp != _SBOX_FINGERPRINT:
        raise ImportError("gmref: SM4 S 盒指纹校验失败, 拒绝加载")


_sbox_selfcheck()

# 系统参数 FK; CK 的 4 个字节依次为 (4i+j)*7 mod 256 —— 程序化生成, 不落字面量
_SM4_FK = (0xA3B1BAC6, 0x56AA3350, 0x677D9197, 0xB27022DC)
_SM4_CK = tuple(
    struct.unpack(">I", bytes(((4 * i + j) * 7) & 0xFF for j in range(4)))[0]
    for i in range(32))


def _sm4_l(x: int) -> int:
    # L(B) = B ^ B<<<2 ^ B<<<10 ^ B<<<18 ^ B<<<24   (加密轮函数的线性部分)
    return x ^ _rotl(x, 2) ^ _rotl(x, 10) ^ _rotl(x, 18) ^ _rotl(x, 24)


def _sm4_lprime(x: int) -> int:
    # L'(B) = B ^ B<<<13 ^ B<<<23                    (密钥扩充用, 别和 L 混)
    return x ^ _rotl(x, 13) ^ _rotl(x, 23)


# tau 之后接 L / L' 合成 4 张字节查表。L 与 L' 在 GF(2) 上线性, 整字变换
# = 各字节单独变换后异或, 所以可以按字节位置预先展开; 表在运行时由上面
# 那张已过指纹校验的 S 盒派生, 因此不存在"第二份手抄数据"。
_TT = tuple([_sm4_l(SM4_SBOX[b] << sh) & _M32 for b in range(256)]
            for sh in (24, 16, 8, 0))
_TPT = tuple([_sm4_lprime(SM4_SBOX[b] << sh) & _M32 for b in range(256)]
             for sh in (24, 16, 8, 0))


def _sm4_key_expansion(key16: bytes):
    if len(key16) != 16:
        raise ValueError("SM4 密钥必须 16 字节, 收到 %d" % len(key16))
    k0, k1, k2, k3 = [struct.unpack(">I", key16[4 * t:4 * t + 4])[0] ^ _SM4_FK[t]
                      for t in range(4)]
    A, B, C, D = _TPT
    ck = _SM4_CK
    rk = [0] * 32
    for i in range(32):
        u = k1 ^ k2 ^ k3 ^ ck[i]
        n = (k0 ^ A[(u >> 24) & 0xFF] ^ B[(u >> 16) & 0xFF]
             ^ C[(u >> 8) & 0xFF] ^ D[u & 0xFF]) & _M32
        rk[i] = n
        k0, k1, k2, k3 = k1, k2, k3, n
    return rk


def _sm4_core(block16: bytes, rk, reverse: bool) -> bytes:
    if len(block16) != 16:
        raise ValueError("SM4 分组必须 16 字节, 收到 %d" % len(block16))
    x0, x1, x2, x3 = struct.unpack(">4I", block16)
    A, B, C, D = _TT
    order = range(31, -1, -1) if reverse else range(32)
    for i in order:
        u = x1 ^ x2 ^ x3 ^ rk[i]
        x0, x1, x2, x3 = x1, x2, x3, (x0 ^ A[(u >> 24) & 0xFF]
                                      ^ B[(u >> 16) & 0xFF]
                                      ^ C[(u >> 8) & 0xFF] ^ D[u & 0xFF]) & _M32
    # 反序变换 R: 输出 (X35, X34, X33, X32)
    return struct.pack(">4I", x3, x2, x1, x0)


def sm4_encrypt_block(key16: bytes, block16: bytes) -> bytes:
    return _sm4_core(block16, _sm4_key_expansion(bytes(key16)), False)


def sm4_decrypt_block(key16: bytes, block16: bytes) -> bytes:
    return _sm4_core(block16, _sm4_key_expansion(bytes(key16)), True)


def _sm4_iter_block(rk, block16: bytes, n: int) -> bytes:
    # 把同一块反复加密 n 次(GB/T 32907 例2 的迭代向量用), 省掉每次重新扩密钥。
    x0, x1, x2, x3 = struct.unpack(">4I", block16)
    A, B, C, D = _TT
    ck = rk
    for _ in range(n):
        for i in range(32):
            u = x1 ^ x2 ^ x3 ^ ck[i]
            x0, x1, x2, x3 = x1, x2, x3, (x0 ^ A[(u >> 24) & 0xFF]
                                          ^ B[(u >> 16) & 0xFF]
                                          ^ C[(u >> 8) & 0xFF] ^ D[u & 0xFF]) & _M32
        x0, x1, x2, x3 = x3, x2, x1, x0
    return struct.pack(">4I", x0, x1, x2, x3)


class SM4:
    # 与 gmstore 老代码兼容的薄封装: 内部只算一次轮密钥。
    BLOCK_SIZE = _BLOCK

    def __init__(self, key: bytes):
        self._rk = _sm4_key_expansion(bytes(key))

    def encrypt_block(self, block16: bytes) -> bytes:
        return _sm4_core(block16, self._rk, False)

    def decrypt_block(self, block16: bytes) -> bytes:
        return _sm4_core(block16, self._rk, True)

    def ecb_encrypt(self, block16: bytes) -> bytes:
        return self.encrypt_block(block16)

    def ecb_decrypt(self, block16: bytes) -> bytes:
        return self.decrypt_block(block16)


# ---------------------------------------------------------------- PKCS7
def pkcs7_pad(data: bytes, block: int = _BLOCK) -> bytes:
    n = block - (len(data) % block)
    return bytes(data) + bytes([n]) * n


def pkcs7_unpad(data: bytes, block: int = _BLOCK) -> bytes:
    data = bytes(data)
    if not data or len(data) % block:
        raise ValueError("PKCS7: 密文长度不是 %d 的整数倍" % block)
    n = data[-1]
    if not 1 <= n <= block or data[-n:] != bytes([n]) * n:
        raise ValueError("PKCS7: 填充校验失败")
    return data[:-n]


# ---------------------------------------------------------------- CBC
def cbc_encrypt(key16: bytes, iv16: bytes, data: bytes) -> bytes:
    key16 = bytes(key16)
    if len(iv16) != 16:
        raise ValueError("SM4-CBC IV 必须 16 字节")
    rk = _sm4_key_expansion(key16)
    prev = bytes(iv16)
    out = bytearray()
    body = pkcs7_pad(bytes(data))
    for off in range(0, len(body), 16):
        prev = _sm4_core(_xor16(body[off:off + 16], prev), rk, False)
        out += prev
    return bytes(out)


def cbc_decrypt(key16: bytes, iv16: bytes, data: bytes) -> bytes:
    key16 = bytes(key16)
    if len(iv16) != 16:
        raise ValueError("SM4-CBC IV 必须 16 字节")
    raw = bytes(data)
    if not raw or len(raw) % 16:
        raise ValueError("SM4-CBC 密文长度不合法")
    rk = _sm4_key_expansion(key16)
    prev = bytes(iv16)
    out = bytearray()
    for off in range(0, len(raw), 16):
        blk = raw[off:off + 16]
        out += _xor16(_sm4_core(blk, rk, True), prev)
        prev = blk
    return pkcs7_unpad(bytes(out))


# ---------------------------------------------------------------- CTR
def ctr_encrypt(key16: bytes, nonce16: bytes, data: bytes) -> bytes:
    # 计数器 = nonce16 当 128 位大端整数逐块 +1; 加解密同一套 keystream。
    key16 = bytes(key16)
    if len(nonce16) != 16:
        raise ValueError("SM4-CTR nonce 必须 16 字节")
    payload = bytes(data)
    if not payload:
        return b""
    rk = _sm4_key_expansion(key16)
    ctr = int.from_bytes(bytes(nonce16), "big")
    mask = (1 << 128) - 1
    out = bytearray()
    n = len(payload)
    for off in range(0, n, 16):
        ks = _sm4_core(((ctr + off // 16) & mask).to_bytes(16, "big"), rk, False)
        seg = payload[off:off + 16]
        out += bytes(a ^ b for a, b in zip(seg, ks))
    return bytes(out)


def ctr_decrypt(key16: bytes, nonce16: bytes, data: bytes) -> bytes:
    return ctr_encrypt(key16, nonce16, data)


# gmstore.py 的 _try_gmref 走的是这组名字, 保留别名以免后端选不上
sm4_cbc_encrypt = cbc_encrypt
sm4_cbc_decrypt = cbc_decrypt
sm4_ctr_crypt = ctr_encrypt


# ==================================================================== 自检
if __name__ == '__main__':
    import hashlib
    import random
    import sys
    import time

    t_start = time.time()
    counts = {}
    notes = []

    def report(tag, ok, detail=''):
        if not ok:
            notes.append('FAIL ' + tag)
            print('[FAIL] %s %s' % (tag, detail))
            return False
        print('[ ok ] %s %s' % (tag, detail))
        return True

    have_sm3 = 'sm3' in hashlib.algorithms_available

    def ref_sm3(data):
        h = hashlib.new('sm3')
        h.update(data)
        return h.digest()

    have_crypto = True
    try:
        from cryptography.hazmat.primitives.ciphers import (
            Cipher, algorithms, modes)
    except Exception as exc:
        have_crypto = False
        notes.append('cryptography unavailable: %r' % (exc,))

    def ref_ecb(key, blk):
        c = Cipher(algorithms.SM4(key), modes.ECB()).encryptor()
        return c.update(blk) + c.finalize()

    def ref_cbc(key, iv, data):
        c = Cipher(algorithms.SM4(key), modes.CBC(iv)).encryptor()
        return c.update(data) + c.finalize()

    def ref_cbc_dec(key, iv, data):
        d = Cipher(algorithms.SM4(key), modes.CBC(iv)).decryptor()
        return d.update(data) + d.finalize()

    def ref_ctr(key, nonce, data):
        c = Cipher(algorithms.SM4(key), modes.CTR(nonce)).encryptor()
        return c.update(data) + c.finalize()

    def unpad_or_none(data):
        try:
            return pkcs7_unpad(data)
        except ValueError:
            return None

    def cbc_or_none(key, iv, ct):
        try:
            return cbc_decrypt(key, iv, ct)
        except ValueError:
            return None

    print('python %s' % sys.version.split()[0])
    print('hashlib.sm3=%s  cryptography.SM4=%s' % (have_sm3, have_crypto))
    print('SBOX head32=%s  len=%d  fingerprint=0x%08x'
          % (SM4_SBOX[:16].hex(), len(SM4_SBOX), _SBOX_FINGERPRINT))
    print('-' * 70)

    if not have_sm3 or not have_crypto:
        print('GMREF FAIL: 本机缺少对拍参照物, 无法自证逐字节一致')
        sys.exit(1)

    # =============== 1. SM3 已知答案测试 ==================================
    K3_ABC = '66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0'
    K3_64 = 'debe9ff92275b8a138604889c18e5a4d6fdb70e5387e5765293dcba39c0c5732'
    counts['sm3_kat'] = 0
    for label, msg, want in (('abc', b'abc', K3_ABC),
                             ('64byte', b'abcd' * 16, K3_64),
                             ('empty', b'', ref_sm3(b'').hex())):
        got = sm3(msg).hex()
        ok = got == want
        counts['sm3_kat'] += 1 if ok else 0
        report('SM3 KAT %-7s' % label, ok, got)
    if counts['sm3_kat'] != 3:
        print('GMREF FAIL: SM3 KAT 未全过')
        sys.exit(1)

    # =============== 2. SM4 ECB KAT + 1,000,000 次迭代 ====================
    KKEY = bytes.fromhex('0123456789abcdeffedcba9876543210')
    KECB = '681edf34d206965e86b3e94f536e4246'
    KIT = '595298c7c6fd271f0402f804c33d3f66'
    counts['sm4_kat'] = 0
    got = sm4_encrypt_block(KKEY, KKEY).hex()
    ok = got == KECB and ref_ecb(KKEY, KKEY).hex() == KECB
    counts['sm4_kat'] += 1 if ok else 0
    report('SM4 ECB KAT       ', ok, got)
    got2 = sm4_decrypt_block(KKEY, bytes.fromhex(KECB)).hex()
    ok = got2 == KKEY.hex()
    counts['sm4_kat'] += 1 if ok else 0
    report('SM4 ECB dec KAT   ', ok, got2)
    t0 = time.time()
    it = _sm4_iter_block(_sm4_key_expansion(KKEY), KKEY, 1000000)
    dt = time.time() - t0
    ok = it.hex() == KIT
    counts['sm4_kat'] += 1 if ok else 0
    report('SM4 1e6 iterate   ', ok, '%s  (%.1fs)' % (it.hex(), dt))
    x = KKEY
    for _ in range(500):
        x = sm4_encrypt_block(KKEY, x)
    ok = x == _sm4_iter_block(_sm4_key_expansion(KKEY), KKEY, 500)
    counts['sm4_kat'] += 1 if ok else 0
    report('iter==public x500 ', ok, x.hex())
    if counts['sm4_kat'] != 4:
        print('GMREF FAIL: SM4 KAT 未全过')
        sys.exit(1)

    # =============== 3. SM3 与 hashlib 随机对拍 300 组 ====================
    rnd = random.Random(0x525848)
    fixed = [0, 1, 15, 16, 17, 63, 64, 65, 127, 128, 1000]
    lens = list(fixed) + [rnd.choice([rnd.randrange(0, 200),
                                      rnd.randrange(0, 4000)])
                          for _ in range(300 - len(fixed))]
    bad = 0
    for ln in lens:
        msg = bytes(rnd.randrange(256) for _ in range(ln))
        if sm3(msg) != ref_sm3(msg):
            bad += 1
    counts['sm3_vs_hashlib'] = len(lens)
    report('SM3 vs hashlib x%d' % len(lens), bad == 0,
           'mismatch=%d  长度覆盖=%s' % (bad, fixed))
    if bad:
        print('GMREF FAIL: SM3 对拍不一致')
        sys.exit(1)

    # =============== 4a. SM4-CBC 与 cryptography 对拍 300 组 ==============
    clens = [0, 1, 15, 16, 17, 31, 32, 48, 64] + [rnd.randrange(0, 800)
                                                  for _ in range(291)]
    bad_cbc = 0
    exact = 0
    for ln in clens:
        key = bytes(rnd.randrange(256) for _ in range(16))
        iv = bytes(rnd.randrange(256) for _ in range(16))
        pt = bytes(rnd.randrange(256) for _ in range(ln))
        if ln % 16 == 0:
            exact += 1
        ct_mine = cbc_encrypt(key, iv, pt)
        ct_ref = ref_cbc(key, iv, pkcs7_pad(pt))
        if ct_mine != ct_ref:
            bad_cbc += 1
        if cbc_decrypt(key, iv, ct_ref) != pt:
            bad_cbc += 1
        if ref_cbc_dec(key, iv, ct_mine) != pkcs7_pad(pt):
            bad_cbc += 1
        if unpad_or_none(ref_cbc_dec(key, iv, ct_mine)) != pt:
            bad_cbc += 1
    counts['sm4_cbc_vs_crypto'] = len(clens)
    report('SM4-CBC vs crypto x%d' % len(clens), bad_cbc == 0,
           'mismatch=%d  整块样本=%d(空数据/整块都须多填一块)' % (bad_cbc, exact))
    if bad_cbc:
        print('GMREF FAIL: SM4-CBC 对拍不一致')
        sys.exit(1)

    # =============== 4b. SM4-CTR 与 cryptography 对拍 300 组 ==============
    bad_ctr = 0
    for ln in clens:
        key = bytes(rnd.randrange(256) for _ in range(16))
        nonce = bytes(rnd.randrange(256) for _ in range(16))
        pt = bytes(rnd.randrange(256) for _ in range(ln))
        ct = ctr_encrypt(key, nonce, pt)
        if ct != ref_ctr(key, nonce, pt):
            bad_ctr += 1
        if len(ct) != ln:
            bad_ctr += 1
        if ctr_decrypt(key, nonce, ct) != pt:
            bad_ctr += 1
    counts['sm4_ctr_vs_crypto'] = len(clens)
    report('SM4-CTR vs crypto x%d' % len(clens), bad_ctr == 0,
           'mismatch=%d' % bad_ctr)
    if bad_ctr:
        print('SM4-CTR 对拍不一致')
        sys.exit(1)

    # =============== 4c. 计数器 128 位进位边界 ============================
    bad_ov = 0
    for _ in range(60):
        key = bytes(rnd.randrange(256) for _ in range(16))
        base = (1 << 128) - rnd.randrange(1, 40)
        nonce = base.to_bytes(16, 'big')
        pt = bytes(rnd.randrange(256) for _ in range(rnd.randrange(16, 96)))
        if ctr_encrypt(key, nonce, pt) != ref_ctr(key, nonce, pt):
            bad_ov += 1
    counts['ctr_overflow'] = 60
    report('CTR nonce 进位 x60', bad_ov == 0, 'mismatch=%d' % bad_ov)
    if bad_ov:
        print('GMREF FAIL: CTR 进位边界不一致')
        sys.exit(1)

    # =============== 5a. 自洽性: CBC 往返 200 组 ==========================
    bad_rt = 0
    for _ in range(200):
        key = bytes(rnd.randrange(256) for _ in range(16))
        iv = bytes(rnd.randrange(256) for _ in range(16))
        pt = bytes(rnd.randrange(256)
                   for _ in range(rnd.choice([0, 1, 15, 16, 17, 33,
                                              rnd.randrange(0, 700)])))
        ct = cbc_encrypt(key, iv, pt)
        if cbc_decrypt(key, iv, ct) != pt:
            bad_rt += 1
        if len(ct) != len(pkcs7_pad(pt)) or len(ct) % 16:
            bad_rt += 1
        blk = pt[:16].ljust(16, b'\x00')
        if SM4(key).decrypt_block(SM4(key).encrypt_block(blk)) != blk:
            bad_rt += 1
        if len(ct) >= 32 and cbc_or_none(key, iv, ct[:-16] + bytes(16)) == pt:
            bad_rt += 1
    counts['cbc_roundtrip'] = 200
    report('CBC 往返 x200', bad_rt == 0, 'mismatch=%d' % bad_rt)
    if bad_rt:
        print('GMREF FAIL: CBC 往返不自洽')
        sys.exit(1)

    # =============== 5b. 自洽性: CTR 往返 200 组 ==========================
    bad_rt2 = 0
    for _ in range(200):
        key = bytes(rnd.randrange(256) for _ in range(16))
        nonce = bytes(rnd.randrange(256) for _ in range(16))
        pt = bytes(rnd.randrange(256)
                   for _ in range(rnd.choice([0, 1, 15, 16, 17,
                                              rnd.randrange(0, 700)])))
        ct = ctr_encrypt(key, nonce, pt)
        if ctr_encrypt(key, nonce, ct) != pt:
            bad_rt2 += 1
        if len(pt) and ctr_encrypt(key, nonce,
                                   pt[:-1] + bytes([pt[-1] ^ 1])) == ct:
            bad_rt2 += 1
    counts['ctr_roundtrip'] = 200
    report('CTR 往返 x200', bad_rt2 == 0, 'mismatch=%d' % bad_rt2)
    if bad_rt2:
        print('GMREF FAIL: CTR 往返不自洽')
        sys.exit(1)

    # =============== 5c. PKCS7 严格性: 坏填充必须抛错 ======================
    bad_pk = 0
    for _ in range(80):
        junk = bytes(rnd.randrange(256) for _ in range(16 * rnd.randrange(1, 4)))
        got = unpad_or_none(junk)
        n = junk[-1]
        if got is not None:
            if not (1 <= n <= 16 and junk[-n:] == bytes([n]) * n):
                bad_pk += 1
        r = pkcs7_pad(junk)
        if len(r) % 16 or r[len(junk):] != bytes([16 - (len(junk) % 16)]) * (16 - (len(junk) % 16)):
            bad_pk += 1
        if pkcs7_unpad(r) != junk:
            bad_pk += 1
    counts['pkcs7'] = 80
    report('PKCS7 严格性 x80', bad_pk == 0, 'bad=%d' % bad_pk)
    if bad_pk:
        print('GMREF FAIL: PKCS7 校验不严')
        sys.exit(1)

    # =============== 6. 对外接口契约 ======================================
    sigs = ['sm3', 'sm4_encrypt_block', 'sm4_decrypt_block',
            'cbc_encrypt', 'cbc_decrypt', 'ctr_encrypt']
    missing = [n for n in sigs if not callable(globals().get(n, None))]
    counts['api'] = len(sigs)
    report('API %d 项 + AVAILABLE=%r' % (len(sigs), AVAILABLE),
           (not missing) and AVAILABLE is True, 'missing=%s' % missing)
    if missing or AVAILABLE is not True:
        print('GMREF FAIL: 接口契约不符')
        sys.exit(1)

    print('-' * 70)
    order = ('sm3_kat', 'sm4_kat', 'sm3_vs_hashlib', 'sm4_cbc_vs_crypto',
             'sm4_ctr_vs_crypto', 'ctr_overflow', 'cbc_roundtrip',
             'ctr_roundtrip', 'pkcs7', 'api')
    for k in order:
        print('  %-22s %d' % (k, counts[k]))
    print('  %-22s %d' % ('checks_total', sum(counts.values())))
    print('notes=%d  elapsed=%.1fs' % (len(notes), time.time() - t_start))
    if notes:
        for n in notes:
            print('NOTE', n)
        print('GMREF FAIL')
        sys.exit(1)
    print('GMREF OK')