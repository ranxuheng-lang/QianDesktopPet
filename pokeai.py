# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
r"""戳一戳现编一句(v18) —— 他每戳一下, 她照着"此刻的真实环境"现想一句再说出口。

这本台词本是一张人可读、人手可改的 TXT, **一行就是她说过的两句里的一句**:

    2026-11-10 01:12:03 | 0.93 | 1 | 你连着戳我, 窗外的雨也停不下来。  # 当时: 深夜 · 晴天

    · 第一列是**这台机器上的时间**(本机时间, 不是 UTC) —— 这句是在哪一刻说出口的;
    · 第二列是这句此刻的**记忆深浅**(0~1), 按艾宾浩斯遗忘曲线自己往下掉;
    · 第三列是她把这句**说过几次**(再提起一次就 +1, 也顺手加深一点);
    · 最后一列才是那句话本身; 行尾 " # 当时:" 往后是那句出口时的环境, 嫌占地方可以删。

他可以随手改这本 TXT, 程序不吵架:

    · 删掉一行 = 她彻底忘了那句, 以后不会再拿出来讲;
    · 把第二列改大改小 = 改这句在她心里的分量(超过 1 就按 1 算);
    · 认不出来的行(比如他自己手写进去的一句话)原样留着, 她只当笔记, 不会自动忘;
    · 整本删掉 = 她重新开始, 以后戳她照样一句句现编。

程序这边只做三件事: **现编一句 -> 追加一行 -> 按遗忘曲线一轮只忘掉最生疏的那一条**
(是"慢慢忘", 不是"一夜之间清空"; 条数或体积超过上限时也一样, 一次只丢一条)。

环境变量全在配置面板「戳一戳」那一页(23 项), 这里一个都不硬编码。
只发环境状态, **不带上他和她讲过的任何一句对话**(最小信息原则);
唯一例外是 pokeai_send_recent 开着时带一句他说过的话, 且先经 compliance 脱敏。

现编那一句不再由本模块自己发请求(v18b 起): 条子由 poke_topic 拼好, 真发和收货
全走 chat.proactive —— 那是全项目唯一的嘴。本模块只剩拼条子、读写台词本、
按遗忘曲线算深浅这三件事, 一个网络都不发。
"""
from __future__ import annotations

import contextlib
import os
import random
import re
import time
from pathlib import Path

import compliance
import quota

FILE_DEFAULT = "千小姐戳一戳.txt"
TS_FMT = "%Y-%m-%d %H:%M:%S"
SEP = " | "
ENV_MARK = "  # 当时:"
DOW_CN = "一二三四五六日"
MAX_ENV_CHARS = 260               # 环境那一段最多带多少字出去
MAX_TEXT_CHARS = 160              # 台词本身在 TXT 里最多留多少字
DEFAULT_PARTS = ("nature", "machine", "weather", "mood")
PART_CN = {"nature": "自然环境", "machine": "电脑环境",
           "weather": "外面天气", "mood": "她的心情"}

HEADER = (
    "# 千小姐 · 戳一戳台词本(她每被你戳一下, 照着当时的情景现编的那一句)\n"
    "#\n"
    "#   · 一行一句, 列的含义:  本机时间 | 记忆深浅(0~1) | 说过几次 | 那句话  # 当时:环境\n"
    "#   · 记忆深浅按遗忘曲线自己往下掉; 每轮清扫只忘掉**分数最低的那一条**(不是整本清空)。\n"
    "#   · 同一句被她重新提起时, 分数会加一点、次数加一、时间戳挪到现在(等于重新记牢)。\n"
    "#   · 删掉一行 = 她忘了那句; 改第二列 = 你替她改记忆的分量; 整本删掉 = 她重新开始。\n"
    "#   · 看不懂的行(比如你自己手写的一句)她会原样留着当笔记, 但不会拿出来讲, 也不会自动忘。\n"
    "#   · 想让哪一类环境不进来: 配置面板「戳一戳」页的「带哪些环境」。\n"
    "# ---------------------------------------------------------- 以下由千小姐自己维护\n"
)

SYSTEM = (
    "你是常驻用户桌面的桌宠「千小姐」, 一位嘴上不饶人但很贴心的占星术士。"
    "他刚刚用指尖戳了你一下, 你要**只回一句话**应他。规矩: "
    "①中文口语, 不超过 %d 个字, 一句话写完, 不要句号以外的标点堆砌; "
    "②这句话必须贴着下面这份「此刻的真实环境」现编, 让人一看就知道是这一刻才会说的话; "
    "环境里写出的数字、时长和钟点照原样用, 不许自己换算、改写或另编一个; "
    "③每次都要不一样, 不许用万能套话, 也不许把环境清单原样念一遍; "
    "④不要引号、不要 Markdown、不要列表、不要表情、不要解释; "
    "⑤不许自报是 AI 或模型, 也不要提你和他说过的任何话。"
)


# ------------------------------------------------------------------ 配置取值
def enabled(cfg) -> bool:
    """总开关: 关掉之后戳她还是走 v13/v17 那句本地台词, 一个字都不多问。"""
    return bool((cfg or {}).get("pokeai_enabled", True))


def _int_cfg(cfg, key, default, lo, hi) -> int:
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return max(lo, min(hi, int(default)))
    return max(lo, min(hi, v))


def _float_cfg(cfg, key, default, lo, hi) -> float:
    try:
        v = float((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return max(lo, min(hi, float(default)))
    if v != v:                      # NaN 也当没配过
        return max(lo, min(hi, float(default)))
    return max(lo, min(hi, v))


def _list_cfg(cfg, key, default) -> list:
    """没配过这一项才回默认值; 明确配成空 = 一个都不带(面板里全不勾时的口径)。

    和 quota.list_cfg 口径**不同**: 那边空名单要兜回默认 —— 勿合并。
    """
    raw = (cfg or {}).get(key)
    if raw is None:
        return list(default)
    if isinstance(raw, str):
        raw = re.split(r"[,;、\s]+", raw)
    if not isinstance(raw, (list, tuple)):
        return list(default)
    return [str(x).strip() for x in raw if str(x).strip()]


def say_chars(cfg) -> int:
    return _int_cfg(cfg, "pokeai_say_chars", 60, 10, 120)


def say_seconds(cfg) -> float:
    return _float_cfg(cfg, "pokeai_say_seconds", 6.0, 2.0, 20.0)


def cooldown_sec(cfg) -> float:
    return _float_cfg(cfg, "pokeai_cooldown_sec", 8.0, 0.0, 600.0)


def max_per_hour(cfg) -> int:
    return _int_cfg(cfg, "pokeai_max_per_hour", 12, 1, 200)


def reuse_saved(cfg) -> bool:
    return bool((cfg or {}).get("pokeai_reuse_saved", True))


def keep_env(cfg) -> bool:
    return bool((cfg or {}).get("pokeai_keep_env_in_txt", True))


def want_write(cfg) -> bool:
    return bool((cfg or {}).get("pokeai_write_txt", True))


# ------------------------------------------------------------------ 台词本的路径与读写
INITIAL_STRENGTH = 1.0        # 刚说出口的那句在她心里是满的, 之后按曲线自己往下掉

_HEADER_LINES = frozenset(x.strip() for x in HEADER.split("\n") if x.strip())


def path_for(app_dir, cfg=None) -> Path:
    """台词本永远落在桌宠文件夹本层(和见闻/对话日志同一层, 由 quota 计入原始数据库池)。"""
    name = str((cfg or {}).get("pokeai_file_name") or FILE_DEFAULT).strip() or FILE_DEFAULT
    name = re.sub(r'[/\\?*:"<>|]', "", name)
    if not name.lower().endswith(".txt"):
        name += ".txt"
    return Path(app_dir) / name


def now_time() -> float:
    """时间戳一律取本机时间 —— 需求里的"可来自本机时间"就是这台表现在的读数。"""
    return time.time()


def stamp(ts) -> str:
    try:
        return time.strftime(TS_FMT, time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return time.strftime(TS_FMT)


def _unstamp(text) -> float:
    """TXT 第一列 -> 本机时间轴上的秒; 认不出来回 0(那一行就会被当成手写的笔记留着)。"""
    s = str(text or "").strip()
    for fmt in (TS_FMT, "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except (TypeError, ValueError, OverflowError):
            continue
    return 0.0


def one_line(text, limit: int = MAX_TEXT_CHARS) -> str:
    """压成一行并按字数收口 —— 气泡和 TXT 都只装得下一行。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t[:max(1, int(limit))]


def norm_key(text) -> str:
    """判"这句讲过没讲过": 抹掉空白和标点, 只比剩下的字。"""
    s = re.sub(r"\s+", "", str(text or ""))
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s).lower()
    return s[:80]


def make_entry(text, env: str = "", ts=None, strength=INITIAL_STRENGTH) -> dict:
    return {"ts": float(ts if ts is not None else now_time()),
            "strength": max(0.0, min(1.0, float(strength))),
            "reps": 1,
            "text": one_line(text, MAX_TEXT_CHARS),
            "env": one_line(env, MAX_ENV_CHARS)}


def is_text(e) -> bool:
    """是能拿出来讲的一句吗(手写笔记/看不懂的行一律回 False)。"""
    return isinstance(e, dict) and "raw" not in e and bool(str(e.get("text") or "").strip())


def count(entries) -> int:
    return len([e for e in (entries or []) if is_text(e)])


def line_of(e, cfg=None) -> str:
    """一条记忆 -> TXT 里的一行。笔记类原样吐回去, 一个字的改动都没有。"""
    if not is_text(e):
        return str((e or {}).get("raw") or "").rstrip("\n")
    head = SEP.join([
        stamp(e.get("ts")),
        "%.2f" % max(0.0, min(1.0, float(e.get("strength") or 0.0))),
        str(max(1, int(e.get("reps") or 1))),
        one_line(e.get("text"), MAX_TEXT_CHARS),
    ])
    if keep_env(cfg) and str(e.get("env") or "").strip():
        head += ENV_MARK + one_line(e.get("env"), MAX_ENV_CHARS)
    return head


def _entry_of(line: str) -> dict:
    """TXT 里的一行 -> 一条记忆; 四列对不上就整行留成笔记(绝不丢他手写的东西)。"""
    s = str(line or "").strip()
    if not s:
        return {"raw": ""}
    body, env = s, ""
    i = s.find(ENV_MARK)
    if i > 0:
        body, env = s[:i], s[i + len(ENV_MARK):]
    cols = body.split(SEP, 3)
    if len(cols) == 4:
        ts = _unstamp(cols[0])
        text = one_line(cols[3], MAX_TEXT_CHARS)
        try:
            strength = max(0.0, min(1.0, float(cols[1])))
            reps = max(1, int(float(cols[2])))
        except (TypeError, ValueError):
            ts, strength, reps = 0.0, 0.0, 0
        if ts > 0 and text and reps:
            return {"ts": ts, "strength": strength, "reps": reps,
                    "text": text, "env": one_line(env, MAX_ENV_CHARS)}
    return {"raw": s}


def read_entries(path, cfg=None, now=None) -> list:
    """整本读进来。文件不在/编码坏了都只回空列表 —— 一本 TXT 不许把桌宠带崩。"""
    out = []
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return out
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = line.strip()
        if not s or s in _HEADER_LINES:      # 文件头是我们自己写的, 重写时还会再生成一遍
            continue
        e = _entry_of(s)
        if str(e.get("raw") or "").strip() or is_text(e):
            out.append(e)
    return out


def size_kb(path) -> float:
    try:
        return Path(path).stat().st_size / 1024.0
    except OSError:
        return 0.0


def write_entries(path, entries, cfg=None) -> tuple:
    """整本重写(临时文件 + fsync + 原子替换)。装不下就一口回绝, 旧本子原样留着。"""
    body = [HEADER]
    for e in entries or []:
        ln = line_of(e, cfg)
        if ln.strip():
            body.append(ln + "\n")
    text = "".join(body)
    need = len(text.encode("utf-8-sig"))
    p = Path(path)
    hint = ""
    try:
        ok, hint = quota.can_write(str(p.parent), cfg, quota.POOL_RAW, need)
    except Exception as exc:  # noqa: BLE001 - 配额算不成也不该让台词本从此写不了
        ok, hint = True, "空间配额没算成: %s" % repr(exc)[:40]
    if not ok:
        return False, hint or "「原始数据库」池装不下这本台词本了 —— 先在面板里调额度或压缩"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
    except OSError as exc:
        return False, "写台词本失败: %s" % (str(exc)[:60],)
    return True, hint


def ensure_file(path, cfg=None) -> bool:
    """第一次用到才落一本带头说明的空本子(和见闻/对话日志同一个套路)。"""
    try:
        if Path(path).exists():
            return False
    except OSError:
        return False
    ok, _ = write_entries(path, [], cfg)
    return ok


# ------------------------------------------------------------------ 遗忘曲线
def max_lines(cfg) -> int:
    return _int_cfg(cfg, "pokeai_max_lines", 80, 5, 2000)


def max_kb(cfg) -> int:
    return _int_cfg(cfg, "pokeai_max_kb", 64, 4, 512)


def forget_threshold(cfg) -> float:
    return _float_cfg(cfg, "pokeai_forget_threshold", 0.3, 0.05, 0.9)


def sweep_minutes(cfg) -> int:
    """遗忘曲线多久走一遍: 每一轮最多只忘掉一条, 所以这个"轮"就是曲线的一格。"""
    return _int_cfg(cfg, "pokeai_sweep_minutes", 15, 1, 720)


def effective(e, cfg=None, now=None) -> float:
    """这一句此刻还记得多牢 = 当时的分量 x 衰减系数^(过了几轮半衰期)。

    每行按**自己的时间戳**折算(不是整本按文件修改时间), 所以每一句的深浅是各走各的。
    """
    if not is_text(e):
        return 0.0
    n = float(now if now is not None else now_time())
    ts = float(e.get("ts") or 0.0)
    if ts <= 0:
        return 0.0
    s = max(0.0, min(1.0, float(e.get("strength") or 0.0)))
    age_h = max(0.0, (n - ts)) / 3600.0
    factor = _float_cfg(cfg, "pokeai_decay_factor", 0.95, 0.5, 0.995)
    hours = max(0.001, _float_cfg(cfg, "pokeai_decay_hours", 12.0, 1.0, 720.0))
    return max(0.0, min(1.0, s * (factor ** (age_h / hours))))


def decay(entries, cfg=None, now=None, size_kb: float = 0.0) -> tuple:
    """按曲线忘掉**一条**: 每轮只丢分数最低的那一句, 不是整本清空。

    三个触发条件里任一个成立才动手: 最低分已经低于遗忘阈值 / 条数超过上限 /
    本子体积超过上限。动手也只 pop 一条, 下一轮(默认 15 分钟)再看要不要丢第二条。
    """
    out = list(entries or [])
    live = [i for i, e in enumerate(out) if is_text(e)]
    if not live:
        return out, None
    scored = sorted((effective(out[i], cfg, now), -float(out[i].get("ts") or 0.0), i)
                    for i in live)
    worst_eff, _, worst_i = scored[0]
    over = len(live) > max_lines(cfg) or float(size_kb) > max_kb(cfg)
    if not (worst_eff < forget_threshold(cfg) or over):
        return out, None
    return out, out.pop(worst_i)


def reinforce(entries, text, cfg=None, now=None) -> tuple:
    """她把同一句重新说出口: 时间戳挪到现在、分量加一点、次数加一(等于重新记牢)。"""
    key = norm_key(text)
    if not key:
        return list(entries or []), False
    n = float(now if now is not None else now_time())
    add = _float_cfg(cfg, "pokeai_reinforce", 0.1, 0.0, 0.5)
    out, hit = [], False
    for e in entries or []:
        if is_text(e) and norm_key(e.get("text")) == key:
            out.append({"ts": n,
                        "strength": max(0.0, min(1.0, effective(e, cfg, n) + add)),
                        "reps": int(e.get("reps") or 1) + 1,
                        "text": e["text"], "env": e.get("env") or ""})
            hit = True
        else:
            out.append(e)
    return out, hit


def find_saved(entries, text, cfg=None) -> dict | None:
    key = norm_key(text)
    if not key:
        return None
    for e in entries or []:
        if is_text(e) and norm_key(e.get("text")) == key:
            return e
    return None


def is_duplicate(entries, text, cfg=None, now=None):
    """dup_hours 内这句已经说过 -> 返回那条旧记忆(不再追加新的一行, 只把它重新记牢)。"""
    hours = _float_cfg(cfg, "pokeai_dup_hours", 24.0, 0.0, 168.0)
    if hours <= 0:
        return None
    e = find_saved(entries, text, cfg)
    if not e:
        return None
    n = float(now if now is not None else now_time())
    if n - float(e.get("ts") or 0.0) <= hours * 3600.0:
        return e
    return None


def choose_saved(entries, cfg=None, now=None, rnd=None):
    """路由没通时从旧台词里挑一句: 按"还记得多牢"加权, 越熟越容易被再提起。"""
    pool = [(effective(e, cfg, now), e) for e in (entries or []) if is_text(e)]
    pool = [(w, e) for w, e in pool if w > 0.0]
    if not pool:
        return None
    total = sum(w for w, _ in pool)
    pick = (rnd or random).random() * total
    acc = 0.0
    for w, e in pool:
        acc += w
        if pick <= acc:
            return e
    return pool[-1][1]


def append_entry(path, entry, cfg=None) -> tuple:
    """往本子末尾追加一句 -> (写成了吗, 一句话说明, 追加之后的全部条目)。"""
    if not want_write(cfg):
        return False, "面板里「写进台词本」是关的, 这一句只在气泡里说了一遍", read_entries(path, cfg)
    entries = read_entries(path, cfg)
    entries.append(entry)
    ok, why = write_entries(path, entries, cfg)
    return ok, why, entries


def dump_lines(entries, n: int = 10, cfg=None) -> list:
    """给 IPC / 命令行看: 末尾 n 条, 一行一条(带时间戳和分量)。"""
    rows = [line_of(e, cfg) for e in (entries or [])]
    rows = [r for r in rows if r.strip()]
    return rows[-max(1, int(n or 10)):]


# ------------------------------------------------------------------ 此刻的真实环境
SEASON_POS = ("初", "仲", "季")
SEASON_CN = ("春", "夏", "秋", "冬")


def season_of(month) -> str:
    """3~5 春 / 6~8 夏 / 9~11 秋 / 12~2 冬, 每季头中尾再分一刀。"""
    try:
        m = int(month)
    except (TypeError, ValueError):
        return ""
    if m < 1 or m > 12:
        return ""
    idx = (m - 3) % 12
    return "%s%s" % (SEASON_POS[idx % 3], SEASON_CN[idx // 3])


def clean_weather(text) -> str:
    """见闻里那条天气是 wttr.in 整页 HTML 抓回来的, 洗不干净就当今天没这条。"""
    s = re.sub(r"<[^>]+>", " ", str(text or ""))
    for a, b in (("&nbsp;", " "), ("&deg;", "°"), ("&plusmn;", "±"),
                 ("&amp;", "&"), ("&gt;", ">"), ("&lt;", "<")):
        s = s.replace(a, b)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) < 2 or len(s) > 30:
        return ""
    if "{" in s or "}" in s or "DOCTYPE" in s or "charset" in s or "http" in s:
        return ""
    return s


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def env_bits(cfg=None, smp=None, weather: str = "", mood_label: str = "",
             codex=None, now=None) -> dict:
    """把环境拆成四类短句。入参只有传感器读数, **没有任何一句对话进来**。"""
    smp = smp or {}
    n = float(now if now is not None else now_time())
    lt = time.localtime(n)
    want = _list_cfg(cfg, "pokeai_env_parts", list(DEFAULT_PARTS))
    out = {"nature": [], "machine": [], "weather": [], "mood": []}

    if "nature" in want:
        bits = ["%d月%d日" % (lt.tm_mon, lt.tm_mday), season_of(lt.tm_mon)]
        with contextlib.suppress(TypeError, ValueError, IndexError):
            bits.append("星期" + DOW_CN[int(smp.get("dow", lt.tm_wday))])
        bits += [str(smp.get("session") or ""),
                 str(smp.get("clock") or time.strftime("%H:%M", lt))]
        out["nature"] = [x for x in bits if x]

    if "machine" in want:
        bits = []
        ac, bat = smp.get("ac"), _num(smp.get("battery"))
        if ac is True:
            bits.append("电源接着电")
        elif ac is False and bat is not None:
            bits.append("电池还剩%d%%" % int(bat))
        for key, fmt in (("cpu", "CPU %d%%"), ("mem_pct", "内存用了%d%%")):
            v = _num(smp.get(key))
            if v is not None:
                bits.append(fmt % int(max(0.0, min(100.0, v))))
        free = _num(smp.get("disk_free_gb"))
        if free is not None:
            bits.append("系统盘剩%.1fG" % free)
        up = _num(smp.get("uptime_min"))
        if up is not None and up >= 0:
            bits.append(("开机%d小时" % (int(up) // 60)) if up >= 60 else ("开机%d分钟" % int(up)))
        idle = _num(smp.get("idle_min"))
        if idle is not None and idle >= 1:
            bits.append("键鼠已经%d分钟没动" % int(idle))
        app = one_line(str(smp.get("app_label") or smp.get("app") or ""), 24)
        if app:
            bits.append("他眼前开着「%s」" % app)
        if smp.get("fullscreen"):
            bits.append("还是全屏")
        cx = codex if codex is not None else smp.get("codex")
        if cx is True:
            bits.append("Codex 在跑")
        elif cx is False:
            bits.append("Codex 没开")
        out["machine"] = bits

    if "weather" in want:
        w = clean_weather(weather)
        if w:
            out["weather"] = [w]

    if "mood" in want:
        m = one_line(mood_label, 24)
        if m:
            out["mood"] = [m]
    return out


def env_text(cfg=None, smp=None, weather: str = "", mood_label: str = "",
             codex=None, now=None) -> str:
    """拼成给模型看的那一段"此刻"。里面只有状态, 没有他说过的任何一句话。"""
    bits = env_bits(cfg, smp, weather, mood_label, codex, now)
    want = _list_cfg(cfg, "pokeai_env_parts", list(DEFAULT_PARTS))
    segs = []
    for key in ("nature", "machine", "weather", "mood"):
        vals = [v for v in (bits.get(key) or []) if v]
        if key in want and vals:
            segs.append("%s: %s" % (PART_CN[key], " · ".join(vals)))
    return one_line("; ".join(segs), MAX_ENV_CHARS)


def recent_tail(cfg=None, rows=None) -> str:
    """默认空串 = 一个字都不带走。只有 pokeai_send_recent 开着才带**最后一句**, 且先脱敏。"""
    if not bool((cfg or {}).get("pokeai_send_recent", False)):
        return ""
    got = []
    for it in list(rows or [])[-1:]:
        if isinstance(it, dict):
            s = "%s: %s" % (it.get("who") or "他", it.get("text") or "")
        else:
            s = str(it or "")
        try:
            s = compliance.sanitize(s, cfg)[0]
        except Exception:  # noqa: BLE001 - 脱敏这一句失手就干脆不带, 宁缺毋滥
            s = ""
        s = one_line(s, 60)
        if s:
            got.append(s)
    return one_line(" ".join(got), 120)


def user_prompt(env: str, tail: str = "") -> str:
    body = "此刻的真实环境:\n%s" % (env or "(什么都没探到 —— 就按「她一个人待在桌面上」这一件事说)")
    if tail:
        body += "\n\n他刚刚说过的一句(只当背景, 不许复述): %s" % tail
    return body + "\n\n就照这个情景, 只回一句。"


# ------------------------------------------------------------------ 搭话引擎要吃的条子
def poke_topic(cfg, env: str, tail: str = "", local: str = "", at=None) -> dict:
    """把"这一戳想问的那一句"打包成主动搭话引擎认的那张条子。

    v18 原本自带第二张嘴(自己发 HTTP), v18b 把它并进了 chat.proactive ——
    全项目从此只有那一张嘴会发请求。戳一戳和"她自己看到点事想搭一句"走的是
    同一条流水线, 区别只在这张条子写明的口径:

      allow=True    不吃 chat_enabled / proactive_enabled —— 他戳一下她照样应;
      bare=True     不占对话状态机 —— 他戳完立刻提问不会被告知"在忙";
      record=False  不进 messages / 对话日志 / 学习 / 成长阶段;
      tight=True    收成一句话(气泡只装得下一句, 长了会撑大画布把她挤得挪位);
      sink="pokeai" 落地时交给 pet._pokeai_land 记台词本, 不走搭话那套记账。

    这里只拼数据: 一个请求都不发, 一个字节都不读写 —— 网络和磁盘都在那头。
    收口那套(剥 Markdown/只留第一句)也搬去了 chat.one_sentence, 勿在此复活。
    """
    cfg = cfg or {}
    return {"kind": "pokeai", "source": "pokeai", "label": "戳一戳",
            "material": env, "fallback": local,
            "at": float(at if at is not None else now_time()),
            "weight": 3, "key": "", "title": "",
            "sink": "pokeai", "allow": True, "bare": True,
            "record": False, "tight": True,
            "system": SYSTEM % say_chars(cfg),
            "guide": user_prompt(env, tail),
            "max_tokens": _int_cfg(cfg, "pokeai_max_tokens", 120, 32, 512),
            "temperature": _float_cfg(cfg, "pokeai_temperature", 1.05, 0.2, 1.6),
            "timeout": _float_cfg(cfg, "pokeai_timeout_sec", 10.0, 2.0, 60.0),
            "max_chars": say_chars(cfg)}


# ------------------------------------------------------------------ 一行读数
def status_line(cfg, path, entries=None, note: str = "", size=None) -> str:
    """配置面板/IPC 里那一行读数: 开关、条数、上限、节流、带上哪几类环境、最近一次的情况。

    size 传进来就不为这一行数去 stat 磁盘 —— 桌宠在主线程里报读数时靠这个。
    """
    n = count(entries)
    want = _list_cfg(cfg, "pokeai_env_parts", list(DEFAULT_PARTS))
    tags = "+".join(PART_CN.get(k, k) for k in want if k in PART_CN) or "没勾环境"
    seg = ["戳一戳=%s" % ("开" if enabled(cfg) else "关"),
           "台词%d条(上限%d条/%dKB)" % (n, max_lines(cfg), max_kb(cfg)),
           "冷却%ds·每小时%d句" % (int(cooldown_sec(cfg)), max_per_hour(cfg)),
           "带%s" % tags,
           "%s" % ("换掉本地句" if bool((cfg or {}).get("pokeai_replace", False)) else "本地句之后再补一句"),
           "写本=%s" % ("开" if want_write(cfg) else "关"),
           "旧句顶上=%s" % ("开" if reuse_saved(cfg) else "关")]
    try:
        seg.append("本子=%.1fKB" % (size_kb(path) if size is None else float(size)))
    except Exception:  # noqa: BLE001
        pass
    if note:
        seg.append("最近: %s" % one_line(note, 46))
    return " ".join(seg)