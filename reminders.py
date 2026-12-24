# -*- coding: utf-8 -*-
"""千小姐桌宠 · 日常提醒层 reminders.py —— RXH@2026 v27

RXH@2026 v27: 以前都是"他去戳她", 这一层让她学会主动催三件小事, 全部本地计时:

  water  喝水提醒: 每 remind_water_min 分钟(默认 45)催一口;
  sit    久坐提醒: 每 remind_sit_min 分钟(默认 60)催一次起身 —— 但只在"他确实在用电脑"
              的时候才催。人走开了还对着空椅子喊, 那是智能音箱干的事, 不是她;
  wrap   收工/睡前: 每天过了 remind_wrap_at("HH:MM", 默认 18:30) 之后的第一次催一次,
              一天只催一次, 催完就闭嘴。

RXH@2026 v27 的三条硬规矩(改这个文件之前先读三遍):
  1) 干净。只用标准库: json / math / os / random / threading / time / pathlib。
     不装钩子、不碰 ctypes 与 win32、不开 subprocess、不联网、不写注册表、不起线程、
     不 time.sleep —— 本模块从头到尾只做一件事: 拿两个时间戳做减法。
     她不知道也不想知道他敲了什么: 人在不在, 只问调用方注入的 idle_fn 要一个
     "空闲了几分钟"的数; 拿不到(没注入 / 抛异常 / 返回 None)就当作不知道, 照催 ——
     宁可多提醒一次, 也不能因为取不到数就把该催的久坐吞掉。
  2) 默认关。开不开由调用方的 cfg 说了算(remind_water_on / remind_sit_on /
     remind_wrap_on 三个键), 本模块自己不写默认值、不读 settings.json,
     一律 cfg.get(key, default) 兜底; cfg 只取引用, 面板上拨完立刻生效。
  3) 读数不碰盘。tick() / status_line() 只吃内存里的计时基准, 复杂度 O(1);
     存档「千小姐提醒.json」只在 save() / load() 里读写, 写盘原子(先写 .tmp 再
     os.replace), 任何异常统统吞掉并记进 self._errors —— 提醒层要坏就安静地坏,
     绝不能因为一个计时器把桌宠砸了。整份存档用户想删就删, 删了 = 全部重来。

跨天与补催(RXH@2026 v27): 收工按日戳记账, 一天最多一次; 电脑睡了一觉再醒, 距上次
催过的时间差远大于预期(超过 3 倍间隔)时只把基准拉到当下, 绝不连环补催 —— 她不是
闹钟, 不会因为你睡了一下午就连着喊三遍"该收工了"。

音效: 本模块绝不自己发声, 只在事件字典里留一个 "sound" 名字, 放不放、怎么放归
调用方与音效层(sfx.py)管。三个名字都取自 sfx.py 的 EVENTS(RXH@2026 v27 已核对):
  feed  咕嘟两连音 -> 喝水 / poke 轻快短促上扬 -> 久坐 / drop 落地低音 -> 收工。
万一将来音效层改了名, 取值处一律退到最通用的 "poke" —— 不编名字, 也不报错。

公开接口(RXH@2026 v27 契约, pet.py / petevents.py 照这个接线):
    STATE_NAME / KINDS / SOUNDS / SOUND_BY_KIND / DEFAULTS_HINT
    clamp_minutes(v) / parse_hhmm(s)
    Reminders(cfg=None, state_path=None, idle_fn=None, rng=None)
        .configure(cfg) -> None        .tick(now=None) -> list[dict]
        .toggle(kind, now=None) -> str .snooze(kind, minutes=None, now=None) -> str
        .fire(kind, now=None) -> dict | None
        .status_line(now=None) -> str  .save(now=None) -> None
        .load(now=None) -> None        .reset(kind=None) -> str
"""
from __future__ import annotations

import json
import math
import os
import random
import threading
import time
from pathlib import Path

__all__ = ["Reminders", "WATERMARK", "STATE_NAME", "KINDS", "LABEL_CN",
           "SOUNDS", "SOUND_BY_KIND", "DEFAULTS_HINT", "ON_KEYS", "INTERVAL_KEYS",
           "MEAL_AT_KEY", "clamp_minutes", "parse_hhmm", "parse_meal_at"]

WATERMARK = "RXH@2026 v27"      # RXH@2026 v27: 状态行与自检都以它为准

# ------------------------------------------------------------------ 三类提醒(RXH@2026 v27)
STATE_NAME = "千小姐提醒.json"   # 存档文件名: 目录由调用方给, 本模块不猜路径
KINDS = ("water", "sit", "wrap", "focus", "eyes", "meal")   # RXH@2026 v31: +护眼/饭点
LABEL_CN = {"water": "喝水", "sit": "久坐", "wrap": "收工", "focus": "专注",
            "eyes": "护眼", "meal": "饭点"}                     # RXH@2026 v31

# RXH@2026 v27: SFX_EVENT_NAMES 是 sfx.py 里 EVENTS 的手抄镜像(sfx 会拖 winsound 进来,
# 本模块不 import 它, 只核对名字)。三个提醒音逐个从那份名单里挑, 对不上就退 poke。
SFX_EVENT_NAMES = ("poke", "pet", "feed", "drag", "drop", "hello", "guess_ok", "guess_no")
SOUNDS = ("feed", "poke", "drop", "hello", "poke", "drop")   # 与 KINDS 同序(v31 加两枚)
SOUND_BY_KIND = {"water": "feed", "sit": "poke", "wrap": "drop", "focus": "hello",
                 "eyes": "poke", "meal": "drop"}            # RXH@2026 v31
SOUND_FALLBACK = "poke"                              # 最通用的一个, 兜底用

# 调用方 cfg 里的键名(RXH@2026 v27): 面板 / launcher 照这两张表读写就行。
ON_KEYS = {"water": "remind_water_on", "sit": "remind_sit_on",
           "wrap": "remind_wrap_on", "focus": "remind_focus_on",   # RXH@2026 v30
           "eyes": "remind_eyes_on", "meal": "remind_meal_on"}     # RXH@2026 v31
INTERVAL_KEYS = {"water": "remind_water_min", "sit": "remind_sit_min",
                 "focus": "remind_focus_min", "eyes": "remind_eyes_min"}
MEAL_AT_KEY = "remind_meal_at"           # RXH@2026 v31: 饭点对表时刻, 逗号分隔
MEAL_DAY_MINUTES = 1440.0                # 与收工同理: 饭点是一天一次的事
# ------------------------------------------------------------------ 数值边界(RXH@2026 v27)
MIN_LO, MIN_HI = 0.01, 1440.0    # 间隔区间: 下限留给自检的亚分钟值, 上限一天
WATER_DEFAULT = 45.0             # 下面几个只是 cfg 缺键时的兜底, 不等于"模块自己开提醒"
SIT_DEFAULT = 60.0
FOCUS_DEFAULT = 25.0           # RXH@2026 v30: 一轮番茄钟默认 25 分钟
EYES_DEFAULT = 20.0            # RXH@2026 v31: 20-20-20 护眼法, 默认 20 分钟一轮
MEAL_SPAN_MINUTES = 240.0      # RXH@2026 v31: 饭点的"周期"只用来判睡眠唤醒
MEAL_LATE_GRACE = 90.0                 # RXH@2026 v31: 过了点超过 90 分钟不补催
STATE_VER = 2                          # RXH@2026 v31: 存档多了 meal_hit/meal_at
MEAL_AT_DEFAULT = "12:00,18:30"   # RXH@2026 v31: 默认催两顿, 写一个也行
MEAL_LATE_GRACE = 90.0            # RXH@2026 v31: 过期太久的一顿不补催
CFG_FLAG_BASE = 7                 # RXH@2026 v31: 指纹里开关的起始槽(前面 7 个数值)
SIT_IDLE_DEFAULT = 10.0          # 空闲超过这个分钟数 = 人不在椅子上
WRAP_AT_DEFAULT = "18:30"
WRAP_AT_DEFAULT_MIN = 18 * 60 + 30
WRAP_DAY_MINUTES = 1440.0        # 收工的意义是"一天一次", 延后再催按天尺度算
WRAP_SNOOZE_MINUTES = 15.0       # 收工不填分钟: 再等一刻, 而不是干脆推到明天
SLEEP_FACTOR = 3.0               # 距上次催 > 3 倍间隔 = 睡眠/停机, 只拉基准不补催
MAX_BUBBLE = 24                  # 一句气泡文案的字数上限(RXH@2026 v27)
_TRUTHY_WORDS = ("1", "on", "true", "yes", "y", "开", "开启", "启用", "是")

# RXH@2026 v27: 面板/launcher 写 settings.json 时照这三张表, 本模块不读盘也不建默认值。
WRAP_AT_KEY = "remind_wrap_at"          # 收工对表时刻, "HH:MM"
SIT_IDLE_KEY = "remind_sit_idle_min"    # 人离椅的空闲门槛(分钟)

# RXH@2026 v27: 纯参考数据, 给面板和 launcher 用。开关一律 False = 默认关,
# 这里的默认分钟/时刻只作为 cfg.get(key, default) 的兜底。
DEFAULTS_HINT = {
    "water": {"label": "喝水", "on_key": "remind_water_on", "on_default": False,
              "cfg_key": "remind_water_min", "default_min": 45},
    "sit": {"label": "久坐", "on_key": "remind_sit_on", "on_default": False,
            "cfg_key": "remind_sit_min", "default_min": 60,
            "idle_key": "remind_sit_idle_min", "idle_default_min": 10},
    "wrap": {"label": "收工", "on_key": "remind_wrap_on", "on_default": False,
             "cfg_key": "remind_wrap_at", "default_at": "18:30", "daily": True},
    # RXH@2026 v30: 专注番茄钟 —— 开着就一轮一轮报"这轮坐完了", 不看内容只看时长
    "focus": {"label": "专注", "on_key": "remind_focus_on", "on_default": False,
              "cfg_key": "remind_focus_min", "default_min": 25},
    # RXH@2026 v31: 护眼 20-20-20 + 饭点(对表, 一天各一次)
    "eyes": {"label": "护眼", "on_key": "remind_eyes_on", "on_default": False,
             "cfg_key": "remind_eyes_min", "default_min": 20},
    "meal": {"label": "饭点", "on_key": "remind_meal_on", "on_default": False,
             "cfg_key": MEAL_AT_KEY, "default_at": MEAL_AT_DEFAULT, "daily": True},
}
# ------------------------------------------------------------------ 台词池(RXH@2026 v27)
# 傲娇但关心人: 嘴硬的是语气, 心软的是内容。
# RXH@2026 v27 三条口径: 每句 <= 24 字、不带换行、可以直接当气泡文本贴上去。
WATER_LINES = [
    "杯子空了。当我没看见? 看见了。",
    "喝一口。别等我第二遍。",
    "水都不喝, 键盘要替你写投诉信了。",
    "哼, 我又不是来催水的……去喝。",
    "嗓子干了吧, 我替你听着呢。",
    "抿一口就好, 剩下的我监督你。",
    "你盯着屏幕, 我盯着你——先喝水。",
    "缺水的人最容易犯困, 别不认。",
]
SIT_LINES = [
    "坐成这样, 椅子都替你委屈。",
    "起来两步。我数三下, 别装听不见。",
    "腰不是这么用的, 所以我来提醒。",
    "动一下, 就一下。剩下的我看着。",
    "你不动, 我就一直说, 说到你站起来。",
    "肩放下来, 又没人给你打分。",
    "椅子不是牢房, 起来走走。",
    "一整天不动, 亏的是你自己。",
]
WRAP_LINES = [
    "到点了。今天的份够了, 收工。",
    "哼, 又熬到这个点……去睡。",
    "关电脑。明天的我也不会跑掉。",
    "该收了, 你不去睡我也不安静。",
    "今天已经很好了, 剩下明天再说。",
    "灯还亮着, 人也该暗下来了。",
    "再熬, 明天要我叫两次才起。",
    "熬夜赢不了明天。去睡, 我看着关。",
]
FOCUS_LINES = [
    "这一轮到点了。剩下的时间还是你的。",
    "25 分钟了, 抬头看一眼远处。",
    "这一段你坐住了, 我替你记着。",
    "轮次到了, 要不要起来走两步?",
    "别急着开下一轮, 先喘口气。",
    "哼, 我又不是来催工的……到点了。",
    "这一轮干得不错, 歇完接着来。",
    "时间被我切了一块给你, 用掉了。",
]
# RXH@2026 v31: 护眼 20-20-20
EYES_LINES = [
    "看远处二十秒。别眯眼装看了。",
    "眨眨眼。屏幕不欠你的, 眼睛欠。",
    "该离开屏幕, 看一眼窗外了。",
    "肩膀松一点, 眼睛也松一点。",
    "盯这么久, 视力要跟我告状了。",
    "哼, 我不是心疼你——是你的眼睛。",
    "那点蓝光, 别当成养生。",
    "歇二十秒, 剩下的我看着。",
]
# RXH@2026 v31: 饭点(对表催, 一顿一次)
MEAL_LINES = [
    "到点了。饭不吃, 胃会替你说话。",
    "别拿咖啡当午饭, 我不信那一套。",
    "去吃饭。凉了我更不想说第二遍。",
    "忙可以, 嘴不能一直空着。",
    "我不管你想不想, 这顿得吃。",
    "饿着手抖, 错的是你自己的活。",
    "饭点都过了。下一顿别拖成这样。",
    "吃点热的。我替你记着呢。",
]
TEXT_BY_KIND = {"water": WATER_LINES, "sit": SIT_LINES, "wrap": WRAP_LINES,
                "focus": FOCUS_LINES, "eyes": EYES_LINES, "meal": MEAL_LINES}

# toggle / snooze / reset 回的话也要有她的腔调(RXH@2026 v27)
OFF_LINES = {"water": "行, 喝水我不念了, 杯子你自己盯。",
             "sit": "好, 久坐我不催了, 腰是你的, 随你。",
             "wrap": "知道了, 收工的事以后你自己记。",
             "focus": "好, 番茄钟我停了, 节奏你自己拿。",
             "eyes": "行, 护眼我不念了, 眼睛你自己疼。",
             "meal": "好, 饭点我不管了, 胃是你的。"}
ON_LINES = {"water": "喝水提醒开了, 我会按点来烦你。",
            "sit": "久坐提醒开了, 你不在椅子上的时候我不喊。",
            "wrap": "收工提醒开了, 一天只催一次。",
            "focus": "番茄钟开了, 一轮一轮替你切时间。",
            "eyes": "护眼开了, 每轮我会喊你看远处。",
            "meal": "饭点提醒开了, 一顿只催一次。"}
BAD_KIND_LINE = "提醒有喝水、久坐、收工、专注、护眼、饭点六种, 名字写错了。"
# ------------------------------------------------------------------ 纯函数(RXH@2026 v27)
def clamp_minutes(v, lo=MIN_LO, hi=MIN_HI, default=WATER_DEFAULT):
    """把"间隔分钟数"夹进 [lo, hi]: 脏输入一律退回 default, 绝不抛。

    RXH@2026 v27 口径: None / 布尔 / "abc" / "" / NaN / inf 是脏值 -> default;
    0 和负数按"用户想关掉它"理解, 同样退回 default, 免得夹成下限连环催;
    正数才夹紧。"45"、"45.5" 这种数字字符串是用户真心想设的, 照收。
    """
    try:
        if v is None or isinstance(v, bool):
            return float(default)
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return float(default)
        f = float(v)
        if not math.isfinite(f) or f <= 0.0:
            return float(default)
        return max(float(lo), min(float(hi), f))
    except Exception:  # noqa: BLE001  RXH@2026 v27: 脏配置不许冒泡到桌宠
        return float(default)


def parse_hhmm(s, default=WRAP_AT_DEFAULT_MIN):
    """"HH:MM" -> 当天第几分钟; 读不懂就退回 default(18:30 -> 1110), 绝不抛。

    RXH@2026 v27: "25:99"、"8:30"、"18.5"、"18：30"(全角冒号)、None、"" 一律退回默认。
    时分都要求两位数字 —— 免得把 "830" 或 "18:5" 这种手抖当成用户本意。
    """
    try:
        if not isinstance(s, str):
            return int(default)
        text = s.strip().replace("：", ":")
        if ":" not in text:
            return int(default)
        hh, mm = text.split(":", 1)
        if len(hh) != 2 or not hh.isdigit() or len(mm) != 2 or not mm.isdigit():
            return int(default)
        h, m = int(hh), int(mm)
        if not 0 <= h <= 23 or not 0 <= m <= 59:
            return int(default)
        return h * 60 + m
    except Exception:  # noqa: BLE001
        return int(default)
def parse_meal_at(s, default=MEAL_AT_DEFAULT):
    """"HH:MM[,HH:MM...]" -> 升序去重的分钟列表(RXH@2026 v31), 最多四顿。

    全脏 / 空串 / None 一律退回默认的两顿; 逗号、顿号、分号、全角标点都认。
    单项交给 parse_hhmm 把关, 所以"25:99""18点30"这种直接丢掉不炸。
    """
    try:
        text = default if s is None else str(s)
    except Exception:  # noqa: BLE001
        text = default
    out = []
    try:
        for ch in ("，", "、", ";", "；", " ", "、"):
            text = text.replace(ch, "," if ch != " " else "")
        for piece in text.split(","):
            piece = piece.strip()
            if not piece:
                continue
            m = parse_hhmm(piece, -1)
            if 0 <= m < 24 * 60 and m not in out:
                out.append(m)
    except Exception:  # noqa: BLE001
        out = []
    if not out:
        m = parse_hhmm(default, WRAP_AT_DEFAULT_MIN)
        out = [m]
    out = sorted(out)[:4]
    return out


def _fmt_meal_at(mins) -> str:
    """分钟列表 -> "HH:MM,HH:MM"(存档与状态行用); 脏值退默认(RXH@2026 v31)。"""
    try:
        parts = [_fmt_at(m) for m in list(mins)]
    except Exception:  # noqa: BLE001
        return MEAL_AT_DEFAULT
    return ",".join(parts) if parts else MEAL_AT_DEFAULT
# ------------------------------------------------------------------ 内部小工具(RXH@2026 v27)
# RXH@2026 v27 命名统一: 取数夹紧全文件只有一个名字 _to_float, 只有一个取数函数。
def _truthy(value) -> bool:
    """把 cfg 里的开关值翻成 bool: 支持 "on"/"开"/"true" 这类字符串写法(RXH@2026 v27)。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY_WORDS
    try:
        return bool(int(value))
    except Exception:  # noqa: BLE001
        return bool(value)


def _flag(cfg, key, default=False):
    """读一个开关: 键不存在就用 default(RXH@2026 v27 默认关由调用方的 cfg 决定)。"""
    try:
        raw = cfg.get(key, default)
    except Exception:  # noqa: BLE001  cfg 不是普通 dict 也别崩
        return bool(default)
    if raw is None:
        return bool(default)
    return _truthy(raw)


def _to_float(v, default, lo, hi):
    """通用取数并夹紧; 坏值退回 default(RXH@2026 v27)。

    RXH@2026 v27: default 给 None 表示"坏值就返回 None", 让调用方自己决定怎么兜底
    (读存档时用来区分"没有这个字段"和"字段是 0")。
    """
    try:
        if v is None or isinstance(v, bool):
            return None if default is None else float(default)
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return None if default is None else float(default)
        f = float(v)
        if not math.isfinite(f):
            return None if default is None else float(default)
        return max(float(lo), min(float(hi), f))
    except Exception:  # noqa: BLE001
        return None if default is None else float(default)


def _day_str(when=None) -> str:
    """日戳 YYYY-MM-DD(RXH@2026 v27): 收工一天只催一次就看它; 怪钟退回空串不抛。"""
    try:
        t = time.localtime(when) if when is not None else time.localtime()
        return "%04d-%02d-%02d" % (t.tm_year, t.tm_mon, t.tm_mday)
    except Exception:  # noqa: BLE001
        return ""


def _minutes_of_day(when=None) -> float:
    """此刻是当天第几分钟(RXH@2026 v27): _at_wall 失灵时的备用算法, 不抛。"""
    try:
        t = time.localtime(when) if when is not None else time.localtime()
        return t.tm_hour * 60.0 + t.tm_min + t.tm_sec / 60.0
    except Exception:  # noqa: BLE001
        return 0.0


def _at_wall(at_min, when=None) -> float:
    """当天 HH:MM 对应的时刻(秒); mktime 失灵就退回"此刻减去已过分钟数"。

    RXH@2026 v27: 收工的对表锚点走这里。当地当天不存在这个时刻(比如夏令时缺口里的
    02:30), mktime 会自己挪位, 最坏也只是"晚一点催", 不会崩。
    """
    if when is None:
        when = time.time()
    m = int(max(0, min(int(at_min), 24 * 60 - 1)))
    try:
        t = time.localtime(when)
        target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday,
                              m // 60, m % 60, 0, 0, 0, -1))
        if math.isfinite(target):
            return float(target)
    except Exception:  # noqa: BLE001
        pass
    return float(when) - _minutes_of_day(when) * 60.0 + m * 60.0
def _fmt_at(at_min) -> str:
    """分钟数 -> "HH:MM"(对表回写存档用); 怪值退回默认时刻(RXH@2026 v27), 不抛。"""
    try:
        m = int(at_min)
    except Exception:  # noqa: BLE001
        return WRAP_AT_DEFAULT
    if m < 0 or m >= 24 * 60:
        return WRAP_AT_DEFAULT
    return "%02d:%02d" % (m // 60, m % 60)


def _fmt_left(minutes) -> str:
    """把"还剩几分钟"说成人话(RXH@2026 v27): 纯格式化, 喂什么进来都不抛。"""
    try:
        m = float(minutes)
    except Exception:  # noqa: BLE001
        return "?"
    if not math.isfinite(m):
        return "?"
    if m <= 0.0:
        return "马上"
    if m < 60.0:
        return "%d分钟" % max(1, int(m))
    if m >= WRAP_DAY_MINUTES:
        return "明天"
    return "%d小时%d分" % (int(m // 60.0), int(m) % 60)


def _on_off(flag) -> str:
    """开关写成人话(RXH@2026 v27)。"""
    return "开" if flag else "关"


def _sound_for(kind) -> str:
    """这一类用哪个音效名(RXH@2026 v27): 只认 sfx.py 里真存在的名字, 否则退 poke。"""
    name = SOUND_BY_KIND.get(kind) or SOUND_FALLBACK
    return name if name in SFX_EVENT_NAMES else SOUND_FALLBACK


def _bubble(text) -> str:
    """出厂检查(RXH@2026 v27): 去换行、掐到 24 字, 保证能直接当气泡文本贴上去。

    文案池本身已经逐句数过字数, 这里只是最后一道保险: 万一将来有人往池子里塞了
    带换行的长句, 到这儿也会被裁成一条能显示的气泡, 而不是把桌面顶出一截空白。
    """
    try:
        t = str(text).replace(chr(13), " ").replace(chr(10), " ").strip()
    except Exception:  # noqa: BLE001
        return ""
    return t[:MAX_BUBBLE]
def _gap_minutes(v):
    """snooze 的"延后几分钟": 只认真心实意的正数, 脏值/0/负数一律 None(RXH@2026 v27)。

    为什么不直接套 _to_float: 夹下限会把 0 变成 MIN_LO(=差不了多少秒), 那不叫"延后",
    叫"马上再催一遍"。这里先把非正数挡在门外, 交回调用方去用该类自己的间隔。
    """
    try:
        if v is None or isinstance(v, bool):
            return None
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return None
        f = float(v)
    except Exception:  # noqa: BLE001
        return None
    if not math.isfinite(f) or f <= 0.0:
        return None
    return max(MIN_LO, min(MIN_HI, f))

# ================================================================ 提醒器(RXH@2026 v27)
class Reminders:
    """千小姐的日常提醒器: 三类全本地计时, 默认关, 只算时间差, 不听键盘不看内容。

    RXH@2026 v27 生命周期: 调用方 new 一个(给 cfg 引用 + 存档路径 + 可选 idle_fn),
    每帧 tick() 一次, 拿到事件自己贴气泡放音效, 退出前 save()。
    本类只保证两件事: 读数函数永远不抛, 写盘永远原子; 其余全交给调用方。
    """

    def __init__(self, cfg=None, state_path=None, idle_fn=None, rng=None):
        """cfg 只取引用(面板改完立刻生效); state_path 是 pathlib.Path 或等价路径。

        RXH@2026 v27: idle_fn 由调用方注入, 无参 -> "已经空闲了几分钟"的 float;
        没注入 / 返回 None / 抛异常, 一律当作"不知道人在不在", 久坐照常催 ——
        宁可多喊一句, 也不能因为取不到数就把该催的吞掉。
        """
        self.cfg = cfg if isinstance(cfg, dict) else {}   # 脏 cfg(None/字符串)退成空表
        self.state_path = state_path
        self.idle_fn = idle_fn if callable(idle_fn) else None
        self.rng = rng if isinstance(rng, random.Random) else random.Random()
        self._lock = threading.RLock()   # 可重入: 入口会先取锁再调 save()
        self._errors = 0                 # 吞掉的异常计数, 只进状态行, 不外抛
        # 计时基准: _last 是"上次催过的时刻", _next 是"下一次该催的时刻"
        self._last = {k: time.time() for k in KINDS}
        self._next = {k: 0.0 for k in KINDS}
        self._on = {k: False for k in KINDS}   # 运行时开关: cfg 没写时从存档恢复
        self.enabled = False             # 三类里至少有一类开着
        self._water_min = WATER_DEFAULT
        self._sit_min = SIT_DEFAULT
        self._focus_min = FOCUS_DEFAULT   # RXH@2026 v30
        self._eyes_min = EYES_DEFAULT     # RXH@2026 v31
        self._meal_at = parse_meal_at(MEAL_AT_DEFAULT)   # RXH@2026 v31
        self._meal_hit = {}              # 槽位分钟 -> 日戳: 一顿只催一次
        self._meal_defer = {}            # 槽位分钟 -> 推后的壁钟(RXH@2026 v31 snooze)
        self._meal_defer = {}            # 槽位分钟 -> snooze 后的时刻
        self._sit_idle = SIT_IDLE_DEFAULT
        self._wrap_at = WRAP_AT_DEFAULT_MIN
        self._wrap_day = ""              # 收工的跨天标记: 催过的那天写成日戳
        self._cfg_sig = None             # 上次读过的 cfg 指纹, 变了才重算
        self._cfg_stamp = None           # 上次指纹是在哪一刻读的(隔一会儿重读一次)
        try:
            self.load()
        except Exception:  # noqa: BLE001  RXH@2026 v27: 读档失败也不能把构造砸了
            self._errors += 1
            try:
                self._sync_baseline(time.time())
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 私有: 计时基准
    def _now_of(self, now):
        """把传进来的 now 规整成 float(RXH@2026 v27): None / 脏值 -> time.time()。"""
        try:
            if now is None:
                return time.time()
            f = float(now)
            if math.isfinite(f):
                return f
        except Exception:  # noqa: BLE001  脏时间戳当作"此刻"
            pass
        return time.time()

    def _span_for(self, kind):
        """这一类的一个周期是多少秒(RXH@2026 v27, v30 加专注): 收工按天, 其余按分钟。"""
        if kind == "wrap":
            return WRAP_DAY_MINUTES * 60.0
        return max(MIN_LO, float(self._interval_for(kind))) * 60.0

    def _interval_for(self, kind):
        """这一类自己的间隔分钟数(RXH@2026 v27): snooze 不填时长时按它推后。"""
        if kind == "wrap":
            return WRAP_DAY_MINUTES
        if kind == "water":
            return float(self._water_min)
        if kind == "focus":
            return float(self._focus_min)   # RXH@2026 v30
        if kind == "eyes":
            return float(self._eyes_min)    # RXH@2026 v31
        if kind == "meal":
            return MEAL_SPAN_MINUTES        # RXH@2026 v31: 对表类, 周期只用来判唤醒
        return float(self._sit_min)

    def _due(self, kind, stamp):
        """算出"下一次该催的时刻"(RXH@2026 v27): 只吃已夹紧的字段, 不抛。

        收工对的是墙钟: 今天到点没催 -> 今天的 HH:MM; 今天已经催过 -> 明天的 HH:MM。
        喝水/久坐对的是单调减法: 上次催过的时刻 + 间隔。
        """
        if kind == "wrap":
            target = _at_wall(self._wrap_at, stamp)
            if self._wrap_day and self._wrap_day == _day_str(stamp):
                target += WRAP_DAY_MINUTES * 60.0
            return target
        if kind == "meal":
            return self._meal_due(stamp)
        base = float(self._last.get(kind) or stamp)
        return base + self._span_for(kind)

    # ---------------------------------------------------------------- 饭点(RXH@2026 v31)
    def _meal_slots(self):
        """夹紧过的饭点列表, 永不为空(退默认一顿)。"""
        try:
            slots = [int(m) for m in self._meal_at if 0 <= int(m) < 24 * 60]
        except Exception:  # noqa: BLE001
            slots = []
        return slots or [WRAP_AT_DEFAULT_MIN]

    def _meal_slot_due(self, m, stamp, day):
        """某一顿今天该催的时刻(秒): 催过 -> 明天; snooze 过 -> 用推后的值。"""
        if self._meal_hit.get(m) == day:
            return _at_wall(m, stamp) + MEAL_DAY_MINUTES * 60.0
        try:
            d = self._meal_defer.get(m)
            if d is not None and float(d) > stamp:
                return float(d)
        except Exception:  # noqa: BLE001
            pass
        return _at_wall(m, stamp)

    def _meal_due(self, stamp):
        """最近一顿的应催时刻(RXH@2026 v31): 全催完就等明天的第一顿。"""
        day = _day_str(stamp)
        best = None
        for m in self._meal_slots():
            t = self._meal_slot_due(m, stamp, day)
            if best is None or t < best:
                best = t
        return best if best is not None else stamp + MEAL_SPAN_MINUTES * 60.0

    def _meal_due_slot(self, stamp):
        """此刻已经到点又没催过的那一顿; 过期太久的直接认了不补催。"""
        try:
            day = _day_str(stamp)
            best = None
            for m in self._meal_slots():
                t = self._meal_slot_due(m, stamp, day)
                if t > stamp:
                    continue
                if stamp - t > MEAL_LATE_GRACE * 60.0:
                    self._meal_hit[m] = day      # 睡过了/开机晚了: 不算漏催
                    continue
                if best is None or t < best[1]:
                    best = (m, t)
            return best[0] if best else None
        except Exception:  # noqa: BLE001
            return None

    def _meal_next_slot(self, stamp):
        """还没催过的最近一顿(snooze 用它定位目标)。"""
        try:
            day = _day_str(stamp)
            best = None
            for m in self._meal_slots():
                if self._meal_hit.get(m) == day:
                    continue
                t = self._meal_slot_due(m, stamp, day)
                if best is None or t < best[1]:
                    best = (m, t)
            return best[0] if best else None
        except Exception:  # noqa: BLE001
            return None

    def _left(self, kind, stamp):
        """还剩几分钟(RXH@2026 v27): 只读 _next, 到点给 0, 永远是个数。"""
        try:
            left = (float(self._next.get(kind) or stamp) - float(stamp)) / 60.0
            if not math.isfinite(left):
                return 0.0
            return max(0.0, left)
        except Exception:  # noqa: BLE001
            return 0.0

    def _make_event(self, kind):
        """造一条事件(RXH@2026 v27): 固定三键, 文案走 _bubble 出厂检查, 音效只给名字。"""
        pool = TEXT_BY_KIND.get(kind) or ()
        try:
            line = self.rng.choice(list(pool)) if pool else ""
        except Exception:  # noqa: BLE001  rng 被别人换成怪东西也不影响出事件
            line = pool[0] if pool else ""
        return {"kind": kind, "text": _bubble(line), "sound": _sound_for(kind)}

    def _idle_ok(self):
        """人在不在椅子上(RXH@2026 v27): 拿不到数就当作在 —— 退化成照常催, 不吞提醒。"""
        fn = self.idle_fn
        if fn is None:
            return True
        try:
            idle = _to_float(fn(), None, 0.0, 1e9)
        except Exception:  # noqa: BLE001  注入的探针坏掉不怪她
            return True
        if idle is None:
            return True
        return idle <= max(MIN_LO, float(self._sit_idle))

    def _read_on(self, kind):
        """这一类现在到底开没开(RXH@2026 v27): cfg 写了就以 cfg 为准, 否则用运行时值。"""
        key = ON_KEYS.get(kind)
        if key is None:
            return False
        try:
            if key in self.cfg:
                return _flag(self.cfg, key, False)
        except Exception:  # noqa: BLE001
            return bool(self._on.get(kind))
        return bool(self._on.get(kind))

    def _cfg_sig_now(self):
        """当前 cfg 里跟提醒有关的十三个值(RXH@2026 v31): 纯读内存, 变了才重算。

        槽位固定: 0-6 是数值(水/坐/空闲/对表/专注/护眼/饭点表),
        7-12 是开关(按 KINDS 顺序)。CFG_FLAG_BASE 一改两边都要跟着改。
        """
        try:
            cfg = self.cfg
            return (
                _to_float(cfg.get(INTERVAL_KEYS["water"], None), WATER_DEFAULT, MIN_LO, MIN_HI),
                _to_float(cfg.get(INTERVAL_KEYS["sit"], None), SIT_DEFAULT, MIN_LO, MIN_HI),
                _to_float(cfg.get(SIT_IDLE_KEY, None), SIT_IDLE_DEFAULT, MIN_LO, MIN_HI),
                parse_hhmm(cfg.get(WRAP_AT_KEY, WRAP_AT_DEFAULT)),
                _to_float(cfg.get(INTERVAL_KEYS["focus"], None), FOCUS_DEFAULT, MIN_LO, MIN_HI),
                _to_float(cfg.get(INTERVAL_KEYS["eyes"], None), EYES_DEFAULT, MIN_LO, MIN_HI),
                tuple(parse_meal_at(cfg.get(MEAL_AT_KEY, MEAL_AT_DEFAULT))),
                _flag(cfg, ON_KEYS["water"], False),
                _flag(cfg, ON_KEYS["sit"], False),
                _flag(cfg, ON_KEYS["wrap"], False),
                _flag(cfg, ON_KEYS["focus"], False),
                _flag(cfg, ON_KEYS["eyes"], False),
                _flag(cfg, ON_KEYS["meal"], False),
            )
        except Exception:  # noqa: BLE001  cfg 不是普通 dict: 当作全默认
            return (WATER_DEFAULT, SIT_DEFAULT, SIT_IDLE_DEFAULT,
                    WRAP_AT_DEFAULT_MIN, FOCUS_DEFAULT, EYES_DEFAULT,
                    tuple(parse_meal_at(MEAL_AT_DEFAULT)),
                    False, False, False, False, False, False)

    def _sync_cfg(self, stamp, force=False):
        """热同步 cfg(RXH@2026 v27): O(1), 只在数值/开关真的变了时才动磁盘以外的东西。

        RXH@2026 v27 要点: 不能每帧无脑重排 _next, 否则刚 snooze 完就被抹掉;
        只有"某一类的间隔或对表时刻变了"才重排那一类, 而"关 -> 开"额外把基准拉到此刻
        (重新打开不补旧账)。开关以 cfg 为准, 所以面板上关掉之后这里会同步把它按下去。
        """
        sig = self._cfg_sig_now()
        if (not force) and sig == self._cfg_sig \
                and self._cfg_stamp is not None and abs(stamp - self._cfg_stamp) < 1.0:
            return
        old_water, old_sit, old_idle = self._water_min, self._sit_min, self._sit_idle
        old_focus = self._focus_min            # RXH@2026 v30
        old_eyes = self._eyes_min              # RXH@2026 v31
        old_at = self._wrap_at
        old_meal = list(self._meal_at)         # RXH@2026 v31
        self._water_min = sig[0]
        self._sit_min = sig[1]
        self._sit_idle = sig[2]
        self._wrap_at = sig[3]
        self._focus_min = sig[4]               # RXH@2026 v30
        self._eyes_min = sig[5]                # RXH@2026 v31
        self._meal_at = list(sig[6]) or parse_meal_at(MEAL_AT_DEFAULT)   # RXH@2026 v31
        for k in KINDS:
            new = sig[CFG_FLAG_BASE + KINDS.index(k)]
            if new and not self._on.get(k):
                self._last[k] = stamp        # 关掉又打开: 从这一秒起算
                if k == "wrap":
                    self._wrap_day = ""
                if k == "meal":              # RXH@2026 v31: 重开不补旧账
                    self._meal_hit = {}
                    self._meal_defer = {}
            self._on[k] = new
        self.enabled = any(self._on[k] for k in KINDS)
        if self._water_min != old_water:
            self._next["water"] = self._due("water", stamp)
        if self._sit_min != old_sit or self._sit_idle != old_idle:
            self._next["sit"] = self._due("sit", stamp)
        if self._wrap_at != old_at:
            self._next["wrap"] = self._due("wrap", stamp)
        if self._focus_min != old_focus:       # RXH@2026 v30: 改时长就重排这一类
            self._next["focus"] = self._due("focus", stamp)
        if self._eyes_min != old_eyes:         # RXH@2026 v31
            self._next["eyes"] = self._due("eyes", stamp)
        if self._meal_at != old_meal:          # RXH@2026 v31: 改饭点 = 重排 + 清旧账
            self._meal_hit = {}
            self._meal_defer = {}
            self._next["meal"] = self._due("meal", stamp)
        self._cfg_sig = sig
        self._cfg_stamp = stamp

    def _sync_baseline(self, stamp):
        """把三类基准全部拉到此刻(RXH@2026 v27): 无档 / 坏档 / 睡眠唤醒都走这里。"""
        for k in KINDS:
            self._last[k] = stamp
            self._next[k] = self._due(k, stamp)

    # ---------------------------------------------------------------- 热改配置
    def configure(self, cfg: dict) -> None:
        """换 cfg 引用 + 夹紧数值; 一个字节都不写盘(RXH@2026 v27)。"""
        try:
            with self._lock:
                if isinstance(cfg, dict):
                    self.cfg = cfg               # 只换引用, 不拷贝
                self._sync_cfg(self._now_of(None))
        except Exception:  # noqa: BLE001  RXH@2026 v27: 配置炸了也不许影响桌宠
            pass

    # ---------------------------------------------------------------- 主循环入口
    def tick(self, now: float | None = None) -> list:
        """到点了返回事件列表(可以一次多条), 没到点返回空 list(RXH@2026 v27)。

        每帧调一次就行: 全程只做减法与比较, 不碰磁盘不碰网络; 任何异常都吞成空列表。
        提醒层最坏的结局应该是"今天没催", 而不是把桌宠砸了。
        """
        try:
            stamp = self._now_of(now)
            events: list = []
            with self._lock:
                self._sync_cfg(stamp)            # O(1): cfg 没改就什么也不做
                if not self.enabled:
                    return []
                for k in KINDS:
                    if not self._on[k]:
                        continue
                    # RXH@2026 v27 睡眠/停机: 距上次催过远大于一个周期 = 睡了一觉,
                    # 只把基准拉到当下重新计时, 绝不补催(睡一下午不会连着喊三遍)。
                    if stamp - float(self._last.get(k) or stamp) > self._span_for(k) * SLEEP_FACTOR:
                        self._last[k] = stamp
                        self._next[k] = self._due(k, stamp)
                        continue
                    if stamp < self._next[k]:
                        continue
                    if k == "wrap" and self._wrap_day == _day_str(stamp):
                        self._next[k] = self._due(k, stamp)   # 今天催过了, 等明天
                        continue
                    if k == "meal":                            # RXH@2026 v31: 一顿一签
                        slot = self._meal_due_slot(stamp)
                        if slot is None:
                            self._next[k] = self._due(k, stamp)
                            continue
                    if k in ("sit", "eyes") and not self._idle_ok():
                        self._next[k] = stamp + 60.0          # 人不在: 一分钟后再看一眼
                        continue
                    events.append(self._make_event(k))
                    self._last[k] = stamp
                    if k == "wrap":
                        self._wrap_day = _day_str(stamp)      # 跨天标记: 今天催过了
                    if k == "meal":                           # RXH@2026 v31
                        self._meal_hit[slot] = _day_str(stamp)
                        self._meal_defer.pop(slot, None)
                    self._next[k] = self._due(k, stamp)
            if events:
                self.save(stamp)                 # 只有真催了才落盘(RXH@2026 v27 读数不碰盘)
            return events
        except Exception:  # noqa: BLE001  读数函数永不把异常抛给主循环
            return []

    # ---------------------------------------------------------------- 手动操作
    # RXH@2026 v27: on/off 语义绝对化 —— 新增 _set(kind, flag)/set_on(kind, flag),
    # toggle 退化成"翻转后再落一次绝对值", 老调用方(菜单 54/55/56)行为不变。
    def _set(self, kind, want, stamp):
        """把某一类钉成开/关(RXH@2026 v27): kind 非法返回提示, 不抛。"""
        if kind not in KINDS:
            return BAD_KIND_LINE
        with self._lock:
            new = bool(want)
            if new == bool(self._read_on(kind)):
                return ON_LINES[kind] if new else OFF_LINES[kind]
            try:
                if isinstance(self.cfg, dict):
                    self.cfg[ON_KEYS[kind]] = new      # 写回同一个 cfg 引用
            except Exception:  # noqa: BLE001  cfg 只读也照样能玩, 只是存不下去
                pass
            self._on[kind] = new
            self.enabled = any(self._on[k] for k in KINDS)
            if new:
                self._last[kind] = stamp     # 重新打开从这一秒起算, 不补旧账
                if kind == "wrap":
                    self._wrap_day = ""
                if kind == "meal":       # RXH@2026 v31: 重新打开不补旧账
                    self._meal_hit = {}
                    self._meal_defer = {}
            self._next[kind] = self._due(kind, stamp)
        self.save(stamp)
        return ON_LINES[kind] if new else OFF_LINES[kind]

    def set_on(self, kind: str, flag: bool = True, now=None) -> str:
        """绝对开关(RXH@2026 v27): IPC 的 on/off 走这里, 幂等 —— 重复设同一个值不变形。"""
        try:
            return self._set(kind, bool(flag), self._now_of(now))
        except Exception:  # noqa: BLE001  开关绝不该把异常带给主循环
            return BAD_KIND_LINE

    def toggle(self, kind: str, now=None) -> str:
        """打开/关掉某一类(RXH@2026 v27), 回一句给用户看的话; kind 非法只提示不抛。

        开关写回调用方的 cfg(同一个引用), 面板读到的也是新值; 若 cfg 里本来就写死了
        这一项, 那儿的值仍然最大 —— 想长期生效请随 cfg 一起落盘(接线方决定)。
        """
        try:
            stamp = self._now_of(now)
            if kind not in KINDS:
                return BAD_KIND_LINE
            # RXH@2026 v27: 翻转语义仍然保留(菜单用它一键开关), 内核换成 _set。
            return self._set(kind, not self._read_on(kind), stamp)
        except Exception:  # noqa: BLE001
            return BAD_KIND_LINE

    # ---------------------------------------------------------------- 延后 / 立刻催
    def snooze(self, kind: str, minutes=None, now=None) -> str:
        """手动延后这一类(RXH@2026 v27): minutes 不填就用该类自己的间隔。

        延后是"从此刻再等 gap 分钟", 所以把 last 对齐成 next - 周期, 让 _due 自然算对;
        收工延后不改日戳 —— 今天已经催过, 延后的这一次照样只算今天这一次。
        """
        try:
            stamp = self._now_of(now)
            if kind not in KINDS:
                return BAD_KIND_LINE
            with self._lock:
                self._sync_cfg(stamp)
                gap = _gap_minutes(minutes)
                if gap is None or gap <= 0.0:
                    if kind == "wrap":
                        # 收工的"自己的间隔"是一整天, 直接推明天等于没提醒 -> 退到再等一刻
                        gap = min(self._interval_for(kind), WRAP_SNOOZE_MINUTES)
                    else:
                        gap = self._interval_for(kind)
                if kind == "meal":       # RXH@2026 v31: 饭点没有基准, 推的是下一顿
                    m = self._meal_next_slot(stamp)
                    if m is None:
                        m = self._meal_slots()[0]
                    self._meal_defer[m] = stamp + gap * 60.0
                else:
                    self._last[kind] = stamp - self._span_for(kind) + gap * 60.0
                self._next[kind] = self._due(kind, stamp)
                left = max(0.0, (self._next[kind] - stamp) / 60.0)
                label = LABEL_CN.get(kind, kind)
            self.save(stamp)
            return "行, %s的事 %s 之后再说, 这段时间我不提。" % (label, _fmt_left(left))
        except Exception:  # noqa: BLE001
            return "%s 的延后没记上, 你自己留意一下。" % LABEL_CN.get(kind, kind)

    def fire(self, kind: str, now=None) -> dict:
        """立刻催一次(右键菜单/命令行用), 同时把基准挪走避免连环催(RXH@2026 v27)。

        这是"人为催", 所以不管这一类开关开没开都给话 —— 用户点名要她说, 她就说;
        但 last/next 一律挪到未来, 免得刚手动催完下一帧又自动补一遍。
        """
        try:
            stamp = self._now_of(now)
            if kind not in KINDS:
                return None
            with self._lock:
                self._sync_cfg(stamp)
                event = self._make_event(kind)
                self._last[kind] = stamp
                if kind == "wrap":
                    self._wrap_day = _day_str(stamp)     # 今天这一遍算用掉了
                if kind == "meal":                       # RXH@2026 v31
                    m = self._meal_due_slot(stamp) or self._meal_next_slot(stamp)
                    if m is None:
                        m = self._meal_slots()[0]
                    self._meal_hit[m] = _day_str(stamp)
                    self._meal_defer.pop(m, None)
                self._next[kind] = self._due(kind, stamp)
            self.save(stamp)
            return event
        except Exception:  # noqa: BLE001
            return None

    # ---------------------------------------------------------------- 面板读数
    def status_line(self, now=None) -> str:
        """一行给面板 / IPC 读的状态(RXH@2026 v27): 开关 + 各类还剩多久, 永远是个 str。"""
        try:
            stamp = self._now_of(now)
            with self._lock:
                parts = []
                for k in KINDS:
                    label = LABEL_CN.get(k, k)
                    if not self._read_on(k):
                        parts.append("%s%s" % (label, _on_off(False)))
                        continue
                    parts.append("%s开·剩%s" % (label, _fmt_left(self._left(k, stamp))))
                tail = " 对表%s" % _fmt_at(self._wrap_at)
                if self._wrap_day:
                    tail += " 今日已催"
                tail += " 饭点%s" % ",".join(_fmt_at(m) for m in self._meal_slots())
                tail += " 已催%d顿" % len([1 for v in self._meal_hit.values() if v == _day_str(stamp)])
                tail += " 久坐%s" % ("看人" if self.idle_fn is not None else "不看人")
                if self._errors:
                    tail += " 静默兜底%d次" % self._errors
                return "%s 日常提醒: %s%s" % (WATERMARK, " | ".join(parts), tail)
        except Exception:  # noqa: BLE001  状态行是给人看的, 再坏也得是句话
            try:
                return "%s 日常提醒: 状态读不出来(已静默兜底)" % WATERMARK
            except Exception:  # noqa: BLE001
                return "日常提醒: ?"

    # ---------------------------------------------------------------- 存档
    def save(self, now=None) -> None:
        """落盘(RXH@2026 v27): 只存上次催过的时刻 + 三个开关 + 收工日戳, 原子写, 异常吞掉。

        先写 .tmp 再 os.replace, 断电也留不下半个 JSON; 写不了就安静算了, 顶多丢一次进度。
        整份文件用户想删就删, 删了 = 全部重来。
        """
        stamp = self._now_of(now)
        try:
            with self._lock:
                if self.state_path is None:
                    return
                data = {"ver": STATE_VER,
                        "wrap_day": self._wrap_day,
                        "wrap_at": _fmt_at(self._wrap_at),
                        # RXH@2026 v31: 饭点日戳 + 当时的饭点表(对不上就作废)
                        "meal_hit": {str(int(k)): v for k, v in self._meal_hit.items()},
                        "meal_at": ",".join(_fmt_at(m) for m in self._meal_slots()),
                        "saved": round(stamp, 2)}
                # RXH@2026 v30: last_* 按 KINDS 生成, 以后加一类不用再改这里。
                # 老档没有 last_focus: load 读不到就把基准拉到此刻 = 那一类重新开始。
                for k in KINDS:
                    data["last_" + k] = round(float(self._last.get(k) or 0.0), 2)
        except Exception:  # noqa: BLE001
            self._errors += 1
            return
        try:  # 磁盘 I/O 放在锁外(RXH@2026 v27): 慢盘/被占用不许拖住主循环
            p = Path(self.state_path)
            tmp = Path(str(p) + ".tmp")
            try:
                if tmp.parent and not tmp.parent.exists():
                    tmp.parent.mkdir(parents=True, exist_ok=True)
            except Exception:  # noqa: BLE001
                pass
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001  写不了就安静算了
            self._errors += 1

    def load(self, now=None) -> None:
        """读档(RXH@2026 v27): 没档 / 坏 JSON / 类型离谱 = 全部重来, 一律静默自愈。

        跨天与睡眠都在这一处对齐:
          · 距上次催过超过 3 倍间隔(或基准跑到未来去了 = 时钟倒走) -> 只把基准拉到当下;
          · 收工的日戳只在"同一天 + 同一个对表时刻"才算数, 改了 remind_wrap_at 即作废;
          · 开关只在 cfg 没写这一项时才从存档恢复, 免得用户已经关了又被档打开。
        """
        stamp = self._now_of(now)
        data: dict = {}
        try:
            if self.state_path is not None:
                with open(Path(self.state_path), "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                data = raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            data = {}                    # RXH@2026 v27: 删掉存档 = 全部重来, 不算异常
        except Exception:  # noqa: BLE001  坏 JSON / 权限 / 编码: 静默重建
            data = {}
            self._errors += 1
        try:
            with self._lock:
                self._sync_cfg(stamp)
                day = _day_str(stamp)
                # 只有"同一天 + 同一个对表时刻"的日戳才算今天催过(RXH@2026 v27)
                if day and data.get("wrap_day") == day \
                        and data.get("wrap_at") == _fmt_at(self._wrap_at):
                    self._wrap_day = day
                else:
                    self._wrap_day = ""
                # RXH@2026 v31: 饭点日戳同口径 —— 同日 + 同一张饭点表才算催过
                self._meal_hit = {}
                self._meal_defer = {}
                if day and data.get("meal_at") == \
                        ",".join(_fmt_at(m) for m in self._meal_slots()):
                    raw_hit = data.get("meal_hit")
                    if isinstance(raw_hit, dict):
                        for mk, mv in raw_hit.items():
                            try:
                                if mv == day:
                                    self._meal_hit[int(mk)] = day
                            except Exception:  # noqa: BLE001
                                pass
                for k in KINDS:
                    if ON_KEYS[k] not in self.cfg:
                        self._on[k] = bool(data.get(k + "_on", False))
                    base = _to_float(data.get("last_" + k), None, 0.0, 1e15)
                    if base is None or base <= 0.0:
                        self._last[k] = stamp
                    elif abs(stamp - base) > self._span_for(k) * SLEEP_FACTOR:
                        self._last[k] = stamp     # 睡太久/时钟倒走: 只拉基准不补催
                    else:
                        self._last[k] = base
                    self._next[k] = self._due(k, stamp)
                self.enabled = any(self._on[k] for k in KINDS)
        except Exception:  # noqa: BLE001  兜底: 回到"现在重新开始", 继续跑
            self._errors += 1
            try:
                self._sync_baseline(self._now_of(None))
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 重置
    def reset(self, kind=None) -> str:
        """清空计时(RXH@2026 v27): 不给 kind 就三类一起重来; 非法 kind 回一句提示不抛。"""
        try:
            stamp = self._now_of(None)
            if kind is None:
                targets = list(KINDS)
            elif kind in KINDS:
                targets = [kind]
            else:
                return BAD_KIND_LINE
            with self._lock:
                for k in targets:
                    self._last[k] = stamp
                    if k == "wrap":
                        self._wrap_day = ""
                    if k == "meal":      # RXH@2026 v31
                        self._meal_hit = {}
                        self._meal_defer = {}
                    self._next[k] = self._due(k, stamp)
            self.save(stamp)
            label = "全部提醒" if kind is None else LABEL_CN.get(kind, kind)
            return "好, %s从头计, 这一次我不催第二次。" % label
        except Exception:  # noqa: BLE001
            return "重置没成, 你直接删掉「%s」也一样。" % STATE_NAME


# ------------------------------------------------------------------------ 自检
if __name__ == "__main__":
    # RXH@2026 v27: 文件末尾就地自证, 只碰临时目录, 不动真实存档。全过打印 ALL-SELFTEST-OK。
    import tempfile as _tf

    _cfg = {"remind_water_on": True, "remind_sit_on": True, "remind_wrap_on": True,
            "remind_focus_on": True, "remind_eyes_on": True, "remind_meal_on": True,
            "remind_water_min": 0.05, "remind_sit_min": 0.05, "remind_focus_min": 0.05,
            "remind_eyes_min": 0.05}   # RXH@2026 v31: 眼底/饭点一起验
    with _tf.TemporaryDirectory(prefix="rxh_v27_rem_") as _td:
        _sp = Path(_td) / STATE_NAME
        _r = Reminders(_cfg, state_path=_sp, idle_fn=lambda: 0.0, rng=random.Random(7))
        _base = time.time()
        _got = _r.tick(_base) + _r.tick(_base + 5)
        _kinds = sorted({e["kind"] for e in _got})
        assert _kinds, "到点应催出事件: %r" % (_got,)
        for _e in _got:
            assert sorted(_e.keys()) == ["kind", "sound", "text"], "事件三键不齐: %r" % (_e,)
            assert _e["sound"] in SFX_EVENT_NAMES, "音效名不在 sfx.py 名单里: %r" % (_e,)
            assert "\n" not in _e["text"] and len(_e["text"]) <= MAX_BUBBLE, "文案不像气泡"
        assert "focus" in _kinds, "v30 番茄钟该出一轮事件: %r" % (_got,)
        assert "eyes" in _kinds, "v31 护眼该出一轮事件: %r" % (_got,)
        assert len(_r._cfg_sig_now()) == 13 and _r._cfg_sig == _r._cfg_sig_now()
        # RXH@2026 v31: 饭点对表 -> 把日内已过的一顿拿来验"一天只催一次"
        _nowt = time.localtime(_base)
        _cfg["remind_meal_at"] = "%02d:%02d" % (_nowt.tm_hour, _nowt.tm_min)
        _r.configure(_cfg)
        _m1 = _r.tick(_base + 7)
        _m2 = _r.tick(_base + 8) + _r.tick(_base + 30)
        assert sum(1 for e in _m1 if e["kind"] == "meal") == 1, "\u996d\u70b9\u5e94\u50ac\u4e00\u6b21: %r" % (_m1,)
        assert not [e for e in _m2 if e["kind"] == "meal"], "\u540c\u4e00\u987f\u4e0d\u80fd\u50ac\u4e24\u6b21: %r" % (_m2,)
        assert _r.snooze("meal", 5, _base + 40)
        _before = len(_r.tick(_base + 6))
        _r.reset("water")
        assert _r.toggle("water") and _r.toggle("water") and _r.toggle("nope")
        assert isinstance(_r.status_line(_base), str)
        _r.save()
        _r2 = Reminders(_cfg, state_path=_sp, idle_fn=lambda: 99.0, rng=random.Random(1))
        assert _r2.status_line().startswith(WATERMARK)
        print("自检:", _kinds, "| 重置前帧事件", _before)
        print("  " + _r2.status_line())
    print("ALL-SELFTEST-OK RXH@2026 v27/v30/v31 日常提醒层(六类)")
