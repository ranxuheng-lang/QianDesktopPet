# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""合规(v17) —— 需求书 §6 的「出门前先把话说干净」。

三条闸门, 全部只处理**要离开本机的那一份**, 本机上的 TXT/SQLite/zip 一律不动:

  1. sanitize()  脱敏: 手机号/身份证/邮箱/银行卡/IP/密钥/绝对路径里的用户名, 逐个替换。
     fileview 里那套 _SECRET_PATS 能复用就复用(它管密钥类), 这里补 PII 类。
  2. abstract()  抽象化: 面板 abstraction_level = 摘要/关键词/原话。默认"摘要" ——
     只把"他问了什么、她答了什么"压成一行, 不带走整段原文。
  3. anonymity_check()  匿名化校验: 还认不认得出是具体某个人。判据是"还有没有
     可指向个人的硬标识"(手机号/证件号/账号/路径/姓名), 过不了就不许往境外备份。

另外 summary_for_send() 给界面用: 发送前把"将要发出去的每一段"摊开给人过目,
需求书 §7 要求"发送前界面需显示将发送的内容摘要, 由用户确认"就是这个。
"""
from __future__ import annotations

import os
import re
import shutil
import time

try:                                    # fileview 没了也不能把合规模块一起带走
    import fileview as _fv
except Exception:                       # noqa: BLE001
    _fv = None

LEVELS = ("摘要", "关键词", "原话")
REGION_CN = {"domestic": "境内", "overseas": "境外"}

# 个人可识别信息(PII): 命中即替换, 不带走原文
_PII = [
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机]"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\w)"), "[证件]"),

    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]{2,}"), "[邮箱]"),
    (re.compile(r"(?<!\d)\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}(?!\d)"), "[卡号]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
    (re.compile(r"(?:[A-Za-z]:[\\/])(?:[^\\/\s]+[\\/])+[^\\/\s]*"), "[路径]"),
    (re.compile(r"(?:\\\\[^\\\s]+\\)[^\s]*"), "[共享路径]"),
    (re.compile(r"(?:sk-|AKID|LTAI|ghp_|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), "[密钥]"),
    (re.compile(r"(?i)(?:password|passwd|pwd|密码)\s*[:=：]\s*\S+"), "[密码]"),
    (re.compile(r"(?:身份证|护照|社保|学号|工号|学籍号)\s*号?\s*[:：]?\s*[A-Za-z0-9]{5,}"), "[证号]"),
    (re.compile(r"(?:微信|QQ|qq|微信号)\s*[:：]?\s*[A-Za-z0-9_\-]{5,}", re.I), "[账号]"),
]
# 六位连续数字: 只在带"码/编号/门牌/邮编/地址"语境时才当 PII, 免得把普通数字全糊掉
_CTX6 = re.compile(r"(?:邮编|邮政编码|验证码|动态码|工号|学号|门牌|室|号楼)[^0-9]{0,4}(\d{6})")
_NAME_PAT = re.compile(r"(?:我叫|他是|她是|我 called|名叫|名字叫)\s*([\u4e00-\u9fff]{2,4})")
_CN_SURNAME = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
_LEAK_WORDS = ("身份证", "银行卡", "密码", "住址", "宿舍", "工号", "学号", "手机号")


# --------------------------------------------------------------------- 小工具
def enabled(cfg) -> bool:
    return bool((cfg or {}).get("redact_enabled", True))


def level_of(cfg) -> str:
    lv = str((cfg or {}).get("abstraction_level") or "摘要").strip()
    return lv if lv in LEVELS else "摘要"


def _fv_redact(text: str) -> str:
    if _fv is None:
        return text
    try:
        cleaned, _hits = _fv.redact(text)
        return str(cleaned)
    except Exception:                   # noqa: BLE001
        return text


# ------------------------------------------------------------------ 1) 脱敏
def sanitize(text, cfg=None) -> tuple:
    """(干净文本, 命中说明列表)。关掉 redact_enabled 就原样返回(照实说明)。"""
    raw = "" if text is None else str(text)
    if not enabled(cfg):
        return raw, []
    out = _fv_redact(raw)
    hits = []
    for pat, rep in _PII:
        if rep is None:
            continue
        out, n = pat.subn(rep, out)
        if n:
            hits.append("%s x%d" % (rep, n))
    def _ctx(m):
        hits.append("[号码] x1")
        return m.group(0).replace(m.group(1), "[号码]")
    out = _CTX6.sub(_ctx, out)
    def _name(m):
        hits.append("[姓名] x1")
        return m.group(0).replace(m.group(1), "[姓名]")
    out = _NAME_PAT.sub(_name, out)
    if hits:
        out = out.replace("\n", " ")
    return out, hits


# ------------------------------------------------------------- 2) 抽象化
def _keywords(text: str, n: int = 8) -> str:
    words = re.findall(r"[\u4e00-\u9fff]{2,4}|[A-Za-z][A-Za-z0-9_\-]{2,}", text or "")
    seen, out = set(), []
    for w in words:
        if w in seen:
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= n:
            break
    return "、".join(out)


def abstract(text, cfg=None, limit: int = 120) -> str:
    """按面板的抽象化档位把一句话压成"可带走的最小信息"。"""
    clean, _hits = sanitize(text, cfg)
    one = re.sub(r"\s+", " ", clean).strip()
    lv = level_of(cfg)
    if lv == "原话":
        return one[:max(40, limit * 2)]
    if lv == "关键词":
        return _keywords(one, 8)[:max(20, limit)]
    return one[:limit]


# ------------------------------------------------------------ 3) 匿名化校验
def anonymity_check(text, cfg=None) -> tuple:
    """(能不能算匿名, 还差在哪)。判据: 脱敏后是否仍残留可指向个人的硬标识。"""
    body = _fv_redact("" if text is None else str(text))
    leaks = []
    for pat, rep in _PII:
        if rep is None:
            continue
        if pat.search(body):
            leaks.append(rep)
    if _CTX6.search(body):
        leaks.append("[号码]")
    if re.search(r"[%s][\u4e00-\u9fff]{1,3}" % _CN_SURNAME, body) and "我叫" in body:
        leaks.append("[姓名?]")
    for w in _LEAK_WORDS:
        if w in body:
            leaks.append("提到「%s」" % w)
    leaks = list(dict.fromkeys(leaks))
    if bool((cfg or {}).get("anonymize_check", True)) is False:
        return True, ["校验开关关着(面板 anonymize_check)"]
    return (not leaks), leaks


# ------------------------------------------------------- 发送前的内容摘要
def summary_for_send(items, cfg=None) -> dict:
    """items = [(标签, 文本)] -> {lines[], chars, anonymized, leaks, body}.

    body 才是真发出去的东西(逐条脱敏+抽象化); lines 是给人过目的清单。
    """
    lines, chunks, total = [], [], 0
    for tag, text in items or []:
        clean, hits = sanitize(text, cfg)
        ab = abstract(clean, cfg)
        total += len(ab)
        lines.append("· %s: %s%s" % (tag, ab,
                                     ("  [脱敏 %s]" % "/".join(hits)) if hits else ""))
        chunks.append("%s: %s" % (tag, ab))
    body = "\n".join(chunks)
    ok, leaks = anonymity_check(body, cfg)
    return {"lines": lines, "chars": total, "anonymized": ok,
            "leaks": leaks, "body": body}


# ----------------------------------------------------------------- 异地备份
def backup_copy(app_dir, cfg, files) -> dict:
    """把指定文件(桌宠自己下级目录里的产物)复制到异地备份目录。

    需求书 §6: 境内自由, 境外必须先过匿名化校验。只读源文件, 只在备份目录里写。
    """
    dest = str((cfg or {}).get("backup_path") or "").strip()
    region = str((cfg or {}).get("backup_region") or "domestic").strip().lower()
    if region not in REGION_CN:
        region = "domestic"
    if not dest:
        return {"ok": False, "why": "面板里没填备份目录(backup_path)"}
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "why": "备份目录建不出来: %r" % (exc,)}
    copied, skipped, blocked = [], [], []
    for src in files or []:
        # RXH@2026 v28: 异地备份只准带学习产物。配置/密钥一类的源文件写死拒收 ——
        # 面板的 backup_path 能指到任意目录, 不加这道闸就等于给凭据开了条合法外迁路。
        _bn = os.path.basename(str(src)).lower()
        if any(x in _bn for x in ("settings.json", ".dpapi", ".pem", "id_rsa",
                                  ".kdbx", "credentials", "auth.json",
                                  "login data", ".env")) or _bn.endswith((".bak", ".orig")):
            blocked.append("%s: 密钥铁闸拒收(凭据/配置不得进异地备份)" % os.path.basename(str(src)))
            continue
        try:
            with open(src, "r", encoding="utf-8", errors="replace") as fh:
                body = fh.read(200000)
        except OSError as exc:
            blocked.append("%s: 读不到(%r)" % (os.path.basename(str(src)), exc))
            continue
        if region == "overseas":
            ok, leaks = anonymity_check(body, cfg)
            if not ok:
                blocked.append("%s: 没过匿名化校验(%s)"
                               % (os.path.basename(str(src)), "/".join(leaks[:3])))
                continue
        name = "%s-%s%s" % (time.strftime("%Y%m%d%H%M%S"),
                            os.path.basename(str(src)), ".bak")
        try:
            shutil.copyfile(src, os.path.join(dest, name))
            copied.append(name)
        except OSError as exc:
            skipped.append("%s: %r" % (name, exc))
    return {"ok": bool(copied), "region": REGION_CN[region], "dest": dest,
            "copied": copied, "failed": skipped, "blocked": blocked}


def describe(items, cfg=None) -> str:
    """把"将要发出去的东西"压成气泡/面板能显示的一段(不超一行一条)。"""
    s = summary_for_send(items, cfg)
    head = ["要发出去 %d 字, 匿名化: %s" % (s["chars"], "通过" if s["anonymized"]
                                            else "没过 —— " + "/".join(s["leaks"][:3]))]
    return "\n".join(head + s["lines"][:12])


if __name__ == "__main__":
    import json
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    demo = ["我叫示例用户, 手机 00000000000, 邮箱 demo@example.invalid, 住在 D:\\Users\\demo\\Desktop\\secret.txt",
            "验证码 123456 别告诉别人, 我的身份证 号:000000000000000000"]
    cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "settings.json"), encoding="utf-8-sig"))
    for d in demo:
        c, h = sanitize(d, cfg)
        print("脱敏 ->", c, h)
        print("摘要 ->", abstract(d, cfg), "| 匿名:", anonymity_check(c, cfg))
    print(json.dumps(summary_for_send([("他说", demo[0]), ("她答", "好的")], cfg),
                     ensure_ascii=False, indent=1))