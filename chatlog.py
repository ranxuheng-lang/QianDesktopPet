# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""千小姐的对话日志 —— 桌宠的「记忆本体」。

规则(就三条):
  1. 所有对话(你一句、她一句)都抄进桌宠本体所在文件夹里的一个 TXT;
  2. TXT 里留着的话她都记得 —— 删掉某一条就是忘掉那一句, 删掉整个文件就是彻底失忆;
  3. 可以直接用记事本编辑这个 TXT, 存盘后桌宠约 1~2 秒内自动同步, 不用重启。

TXT 是唯一事实源。老版本的 chat_history.json 退化成镜像(只为一次性迁移存在)。

格式(人眼可读、手改友好):
    [2026-11-05 19:30:12] 我: 晚上好
    [2026-11-05 19:30:13] 千小姐: 晚上好呀，星盘显示你今晚脑力在线。
  · 以 `[时间] 说话人:` 开头的行是一条记录的开始;
  · 后面不匹配这个样式的行, 一律算上一条记录的续行(所以回复可以换行);
  · `#` 开头的说明头在第一条记录之前, 解析时自然被忽略。
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

DEFAULT_NAME = "千小姐对话日志.txt"
RAM_LIMIT = 4000          # 内存里最多留多少条(TXT 本身不限长度)
MAX_LINE = 160            # 长期记忆摘要里单条的字符上限

USER_TOKENS = ("我", "用户", "user", "me", "you")
ASSISTANT_TOKENS = ("千小姐", "小千", "TA", "她", "assistant", "bot", "ai")

HEADER = (
    "# 千小姐 · 对话日志(桌宠的记忆本体)\n"
    "#\n"
    "#   · 这里留着的话, 千小姐都记得; 删掉某一条 = 忘掉那一句, 删掉整个文件 = 彻底失忆。\n"
    "#   · 可以直接用记事本编辑, 存盘后桌宠约 1~2 秒内自动同步, 不需要重启。\n"
    "#   · 一条记录 = 一行 [时间] 说话人: 内容; 内容可以换行, 直到下一条 [时间] 为止。\n"
    "#   · 右键菜单「打开对话日志」就是打开这个文件; 「清空对话」会先备份再清空。\n"
    "# ------------------------------------------------------------ 以下是对话正文\n"
)

_ENTRY = re.compile(
    r"^\s*\[\s*(\d{4})-(\d{2})-(\d{2})[ T_,]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*\]"
    r"\s*([^\s:：]{1,24}?)\s*[:：]\s?(.*)$"
)


# --------------------------------------------------------------------- 小工具
def path_for(app_dir, cfg=None) -> Path:
    """TXT 永远放在桌宠本体(exe / pet.py)所在文件夹里。"""
    name = str((cfg or {}).get("chat_log_name") or DEFAULT_NAME).strip() or DEFAULT_NAME
    name = re.sub(r'[/\\?*:"<>|]', "", name)          # 去掉不能进文件名的字符
    if not name.lower().endswith(".txt"):
        name += ".txt"
    return Path(app_dir) / name


def stat(path) -> tuple:
    """(字节数, mtime_ns) —— 靠它判断用户是不是在外面改过文件。"""
    try:
        st = Path(path).stat()
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return (0, 0)


def role_of(token: str, name: str = "千小姐"):
    t = str(token or "").strip().strip("*_`<>")
    if not t:
        return None
    low = t.lower()
    if t in USER_TOKENS or low in USER_TOKENS:
        return "user"
    if t in ASSISTANT_TOKENS or low in ASSISTANT_TOKENS:
        return "assistant"
    if name and t == name:
        return "assistant"
    return None


def label(role: str, name: str = "千小姐") -> str:
    return "我" if role == "user" else (name or "TA")


def _stamp_ts(y, mo, d, h, mi, s) -> float:
    try:
        return time.mktime((int(y), int(mo), int(d), int(h or 0), int(mi or 0),
                            int(s or 0), 0, 0, -1))
    except (TypeError, ValueError, OverflowError):
        return 0.0


def one_line(text: str, limit: int = MAX_LINE) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= limit else (s[:limit].rstrip() + "…")


# --------------------------------------------------------------------- 写日志
def fmt_entry(role: str, content: str, ts=None, name: str = "千小姐") -> str:
    body = str(content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts or time.time()))
    return "[%s] %s: %s\n" % (t, label(role, name), body)


def ensure(path, name: str = "千小姐") -> bool:
    """没有就建一个带说明头的空日志; 返回是否新建。"""
    try:
        p = Path(path)
        if p.exists():
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(HEADER)
        return True
    except OSError:
        return False


def append(path, role: str, content: str, ts=None, name: str = "千小姐") -> bool:
    """追加一条。写完就 fsync —— 记忆不能指望操作系统帮忙缓存。"""
    if not str(content or "").strip():
        return False
    try:
        p = Path(path)
        ensure(p, name)
        with open(p, "a", encoding="utf-8", newline="") as fh:
            fh.write(fmt_entry(role, content, ts, name))
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except OSError:
        return False


def write_all(path, messages, name: str = "千小姐") -> bool:
    """整体重写(一次性迁移 / 重建时用心): 同样带头, 原子替换。"""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        rows = [HEADER]
        for m in messages or []:
            if isinstance(m, dict) and m.get("content"):
                rows.append(fmt_entry(m.get("role"), m.get("content"), m.get("ts"), name))
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("".join(rows))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
        return True
    except OSError:
        return False


def archive_and_reset(path, name: str = "千小姐"):
    """把现有日志备份成 千小姐对话日志.备份-20261105-193012.txt, 再把原文件清空。
    备份失败也得把原文件清干净 —— 「清空对话」的语义优先。返回备份 Path 或 None。"""
    try:
        p = Path(path)
    except (TypeError, ValueError):
        return None
    dst = None
    try:
        if p.exists() and stat(p)[0] > len(HEADER) + 8:
            dst = p.with_name("%s.备份-%s.txt" % (p.stem, time.strftime("%Y%m%d-%H%M%S")))
            shutil.copy2(str(p), str(dst))
    except OSError:
        dst = None
    try:
        with open(p, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(HEADER)
    except OSError:
        ensure(p, name)
    return dst


# --------------------------------------------------------------------- 读记忆
def parse(path, name: str = "千小姐") -> list:
    """把 TXT 读回成 [{role, content, ts}]; 文件不存在/读坏都当没记忆, 绝不抛。"""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return []
    out: list = []
    cur = None
    for line in raw.split("\n"):
        m = _ENTRY.match(line)
        if m:
            role = role_of(m.group(7), name)
            if role is None:
                # 说话人认不出来 -> 别丢内容, 当成上一条的续行
                if cur is not None:
                    cur["content"] = (cur["content"] + "\n" + line.strip()).strip()
                continue
            if cur is not None:
                out.append(cur)
            cur = {"role": role, "content": (m.group(8) or "").strip(),
                   "ts": _stamp_ts(*m.groups()[0:6])}
            continue
        if cur is None:
            continue                                   # 文件头的说明 / 空行
        if line.strip():
            cur["content"] = cur["content"] + "\n" + line.strip()
    if cur is not None:
        out.append(cur)
    msgs = [m for m in out if m["content"].strip()]
    return msgs[-RAM_LIMIT:]


def digest(messages, budget: int, name: str = "千小姐") -> str:
    """把上下文窗口之外的老对话压成一段「长期记忆」塞进 system。

    从最近的一条往前捡, 捡满字数预算为止 —— 这样记忆越老越模糊, 但不会把
    每次请求的 token 撑爆。budget<=0 就是关掉长期记忆。
    """
    if budget <= 0 or not messages:
        return ""
    picked = []
    used = 0
    for m in reversed(messages):
        line = "%s: %s" % (label(m.get("role"), name), one_line(m.get("content")))
        used += len(line) + 1
        picked.append(line)
        if used >= budget:
            break
    picked.reverse()
    head = ("【长期记忆 · 摘自桌宠文件夹里的对话日志; 你们之前一共聊过 %d 句, "
            "以下是较早的 %d 句, 请当作已经发生过的事来延续】" % (len(messages), len(picked)))
    return head + "\n" + "\n".join(picked)


if __name__ == "__main__":          # python chatlog.py [路径] -> 自检: 能不能解析回去
    import sys
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / DEFAULT_NAME
    rows = parse(target)
    print("file   = %s" % target)
    print("exists = %s" % target.exists())
    print("size   = %d bytes" % stat(target)[0])
    print("parsed = %d 条对话" % len(rows))
    for r in rows[-5:]:
        print("  %-9s %s" % (r["role"], one_line(r["content"], 60)))