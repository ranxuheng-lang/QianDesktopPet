# -*- coding: utf-8 -*-
"""千小姐桌宠 · 说话预算层 talkbudget.py —— RXH@2026 v30

RXH@2026 v30: v27 之后她学会关心人了, 于是"话"多了起来 —— 提醒一句、小结一句、
里程碑一句、搭话一句, 各层各说各的, 谁也数不清"这一小时我到底开口几回了"。
这一层只做一件事: **在她开口之前问一句"这会儿该不该说"**, 然后记账。

它不生产台词、不改文案、不决定说什么 —— 只管"这一句能不能出口"。

四条闸门(按顺序判, 任一条拦下就别说):
  1) 总开关 talk_budget_on: 关掉 = 全放行(默认开着, 但下面三道全松, 等于没管)。
  2) 夜间静默 talk_night_quiet + talk_night_hours: 深夜区间里她不主动开口。
     区间支持跨零点("23-6"), 写坏了当没写, 退回"不静默" —— 宁放行不误杀。
  3) 开口间隔 talk_min_gap_sec: 距上一句不足这么多秒就咽回去(默认 25 秒)。
  4) 每小时上限 talk_max_per_hour: 本小时已经说过这么多句就别再说(0 = 不限)。

三条硬规矩(和 reminders.py 同一套脾气):
  1) 干净: 只用标准库 math/time, 不联网、不碰盘、不起线程、不 sleep。
  2) 默认松: 五个键全按 cfg.get(key, default) 兜底, 本模块不读 settings.json、
     不写默认值到盘上; cfg 只取引用, 面板上拨完立刻生效。
  3) 读数不碰盘: allow()/note()/status_line() 全是内存 O(1), 任何异常一律
     退成"放行"(allow) 或"一句人话"(status_line) —— 预算层坏掉的后果必须是
     "她多说了一句", 绝不能是"她哑了"或者把桌宠砸了。

公开接口(RXH@2026 v30 契约, pet.py 照这个接线):
    WATERMARK / KEYS / DEFAULTS_HINT / GAP_LO / GAP_HI / CAP_MAX
    parse_night_hours(s) -> (lo, hi) | None      in_range(rng, minute) -> bool
    TalkBudget(cfg=None, log=None)
        .configure(cfg) -> None
        .allow(kind: str = "", now=None) -> bool
        .note(now=None) -> None
        .status_line(now=None) -> str
"""
from __future__ import annotations

import math
import time

__all__ = ["TalkBudget", "WATERMARK", "KEYS", "DEFAULTS_HINT", "GAP_LO",
           "GAP_HI", "CAP_MAX", "parse_night_hours", "in_range"]

WATERMARK = "RXH@2026 v30"

# 面板上的五个键(configui.SPEC 的「搭话」组与 launcher.DEFAULTS 必须与此一一对应)
KEYS = ("talk_budget_on", "talk_min_gap_sec", "talk_max_per_hour",
        "talk_night_quiet", "talk_night_hours")

GAP_LO, GAP_HI = 0.0, 600.0        # 开口间隔: 秒
CAP_LO, CAP_MAX = 0, 99            # 每小时上限: 句(0 = 不限)
NIGHT_DEFAULT = "23-6"             # 深夜区间默认值(只是展示用, 关掉时不生效)

DEFAULTS_HINT = {
    "talk_budget_on": True,
    "talk_min_gap_sec": 25,
    "talk_max_per_hour": 12,
    "talk_night_quiet": False,
    "talk_night_hours": NIGHT_DEFAULT,
}


def _minute_of_day(when=None):
    """此刻是当天第几分钟(0-1439); 怪钟退回 0, 绝不抛。"""
    try:
        t = time.localtime(when) if when is not None else time.localtime()
        return t.tm_hour * 60 + t.tm_min
    except Exception:  # noqa: BLE001
        return 0


def parse_night_hours(s):
    """"23-6" -> (1380, 360); 读不懂 -> None(RXH@2026 v30)。

    只认 "a-b" 这种最朴素的写法: 两段都得是 0-23 的整数, 允许带空格,
    允许 a > b(跨零点), 也允许 a == b(整点闭合 = 全天静默)。
    """
    try:
        if not isinstance(s, str):
            return None
        text = s.strip().replace("—", "-").replace("~", "-")
        if "-" not in text:
            return None
        a, b = text.split("-", 1)
        a, b = a.strip(), b.strip()
        if not a.isdigit() or not b.isdigit():
            return None
        h1, h2 = int(a), int(b)
        if not 0 <= h1 <= 23 or not 0 <= h2 <= 23:
            return None
        return (h1 * 60, h2 * 60)
    except Exception:  # noqa: BLE001
        return None


def in_range(rng, minute=None):
    """这一分钟在不在区间里(RXH@2026 v30): 支持跨零点; rng 为 None 一律 False。"""
    try:
        if rng is None:
            return False
        lo, hi = rng
        m = _minute_of_day(minute) if minute is None else int(minute)
        if lo == hi:
            return True
        if lo < hi:
            return lo <= m < hi
        return m >= lo or m < hi          # 跨零点: 23:00 -> 次日 6:00
    except Exception:  # noqa: BLE001
        return False


class TalkBudget:
    """说话预算: 开口前问一句, 说出口才记账。全内存, 默认不咬人。"""

    def __init__(self, cfg=None, log=None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.log = log if callable(log) else None
        self._last_spoken = 0.0        # 上一句出口的时刻
        self._hour_stamp = -1          # 当前记账的小时(自 epoch 起的小时序号)
        self._hour_count = 0           # 这一小时已经说了几句
        self._blocked = 0              # 咽回去几句(只进读数, 不影响行为)
        self._errors = 0               # 静默兜底次数
        self._gap = float(DEFAULTS_HINT["talk_min_gap_sec"])
        self._cap = int(DEFAULTS_HINT["talk_max_per_hour"])
        self._night = None
        self._night_on = False
        self._enabled = bool(DEFAULTS_HINT["talk_budget_on"])
        self._sync_cfg()

    # ------------------------------------------------------------------ 内部
    def _now_of(self, now):
        try:
            if now is None:
                return time.time()
            f = float(now)
            return f if math.isfinite(f) else time.time()
        except Exception:  # noqa: BLE001
            return time.time()

    def _sync_cfg(self):
        """把 cfg 里的五个键读成内部字段(RXH@2026 v30): 脏值退默认, 不抛。"""
        cfg = self.cfg
        try:
            get = cfg.get
        except Exception:  # noqa: BLE001  cfg 不是普通 dict: 全按默认
            return
        self._enabled = _truthy(get(KEYS[0], DEFAULTS_HINT[KEYS[0]]), True)
        self._gap = _clamp(get(KEYS[1], None), DEFAULTS_HINT[KEYS[1]], GAP_LO, GAP_HI)
        self._cap = _cap_int(get(KEYS[2], None), DEFAULTS_HINT[KEYS[2]])
        self._night_on = _truthy(get(KEYS[3], DEFAULTS_HINT[KEYS[3]]), False)
        rng = parse_night_hours(str(get(KEYS[4], NIGHT_DEFAULT) or ""))
        self._night = rng if self._night_on else None

    def _roll_hour(self, stamp):
        """跨小时就把计数清零(RXH@2026 v30): 按墙上小时, 不是滑动窗口。"""
        h = int(stamp // 3600)
        if h != self._hour_stamp:
            self._hour_stamp = h
            self._hour_count = 0

    def _say(self, text):
        try:
            if self.log is not None:
                self.log(text)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 对外
    def configure(self, cfg: dict) -> None:
        """换 cfg 引用并重读五个键; 一个字节都不写盘。"""
        try:
            if isinstance(cfg, dict):
                self.cfg = cfg
            self._sync_cfg()
        except Exception:  # noqa: BLE001
            self._errors += 1

    def allow(self, kind: str = "", now=None) -> bool:
        """这一句该不该说(RXH@2026 v30): 只判断, 不记账 —— 记账在说出口之后调 note()。

        任何异常都放行: 预算层最坏的结局是"她多嘴一句", 不是"她把话吞了"。
        """
        try:
            if not self._enabled:
                return True
            stamp = self._now_of(now)
            self._roll_hour(stamp)
            if self._night is not None and in_range(self._night, _minute_of_day(stamp)):
                self._blocked += 1
                return False
            if self._gap > 0.0 and self._last_spoken > 0.0 \
                    and stamp - self._last_spoken < self._gap:
                self._blocked += 1
                return False
            if self._cap > 0 and self._hour_count >= self._cap:
                self._blocked += 1
                return False
            return True
        except Exception:  # noqa: BLE001
            self._errors += 1
            return True

    def note(self, now=None) -> None:
        """一句真的说出口了, 记进账(RXH@2026 v30): 只在 allow() 放行且确实 say 之后调。"""
        try:
            stamp = self._now_of(now)
            self._roll_hour(stamp)
            self._last_spoken = stamp
            self._hour_count += 1
        except Exception:  # noqa: BLE001
            self._errors += 1

    def status_line(self, now=None) -> str:
        """面板/IPC 的一行读数: 开关 + 此刻还剩多少额度, 永远是个 str。"""
        try:
            stamp = self._now_of(now)
            self._roll_hour(stamp)
            if not self._enabled:
                return "%s 说话预算: 关(各层自己说自己的)" % WATERMARK
            bits = ["间隔%d秒" % int(self._gap)]
            bits.append("每小时%s" % ("不限" if self._cap <= 0 else str(self._cap)))
            if self._night is None:
                bits.append("夜间不静默")
            else:
                bits.append("夜间%s静默" % str(self.cfg.get(KEYS[4], NIGHT_DEFAULT)))
            left = "不限" if self._cap <= 0 else str(max(0, self._cap - self._hour_count))
            bits.append("本小时已说%d句/剩%s" % (self._hour_count, left))
            bits.append("咽回%d句" % self._blocked)
            if self._errors:
                bits.append("静默兜底%d次" % self._errors)
            return "%s 说话预算: 开 · %s" % (WATERMARK, " · ".join(bits))
        except Exception:  # noqa: BLE001
            return "%s 说话预算: 状态读不出来(已静默兜底)" % WATERMARK


def _truthy(value, default=False):
    """开关读法与 reminders.py / recap.py 同一套口径(RXH@2026 v30)。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(default)
    if isinstance(value, str):
        return value.strip().lower() in (
            "1", "on", "true", "yes", "y", "开", "开启", "启用", "是")
    try:
        return bool(int(value))
    except Exception:  # noqa: BLE001
        return bool(value)


def _clamp(v, default, lo, hi):
    """取一个数夹进 [lo, hi]; 脏值/None/bool/空串退 default(RXH@2026 v30)。"""
    try:
        if v is None or isinstance(v, bool):
            return float(default)
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return float(default)
        f = float(v)
        if not math.isfinite(f):
            return float(default)
        return max(float(lo), min(float(hi), f))
    except Exception:  # noqa: BLE001
        return float(default)


def _cap_int(v, default):
    """每小时上限: 0 是真心话(不限), 脏值退默认, 负数当 0(RXH@2026 v30)。"""
    try:
        if v is None or isinstance(v, bool):
            return int(default)
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return int(default)
        f = float(v)
        if not math.isfinite(f):
            return int(default)
        return max(0, min(CAP_MAX, int(f)))
    except Exception:  # noqa: BLE001
        return int(default)


# ------------------------------------------------------------------------ 自检
if __name__ == "__main__":
    # RXH@2026 v30: 就地自证, 全内存, 不碰盘。全过打印 ALL-SELFTEST-OK。
    ok, fails = 0, []

    def ck(cond, msg):
        global ok
        if cond:
            ok += 1
        else:
            fails.append(msg)

    ck(parse_night_hours("23-6") == (1380, 360), "跨零点区间")
    ck(parse_night_hours("7 - 8") == (420, 480), "带空格")
    ck(parse_night_hours("24-1") is None and parse_night_hours("aa-bb") is None
       and parse_night_hours("") is None and parse_night_hours(None) is None, "脏值退 None")
    ck(in_range((1380, 360), 1400) and in_range((1380, 360), 100)
       and not in_range((1380, 360), 700), "跨零点命中")
    ck(not in_range(None, 700) and in_range((5, 5), 123), "None 不拦 / 等值全拦")

    c1 = {"talk_budget_on": True, "talk_min_gap_sec": 30, "talk_max_per_hour": 0,
          "talk_night_quiet": False}
    tb = TalkBudget(c1)
    t0 = 1_800_000_000.0
    ck(tb.allow("pro", t0) is True, "第一句放行")
    tb.note(t0)
    ck(tb.allow("pro", t0 + 5) is False, "间隔不够就咽回去")
    ck(tb.allow("pro", t0 + 31) is True, "隔够了放行")
    tb.note(t0 + 31)
    ck(tb.status_line(t0 + 31).startswith(WATERMARK), "读数带水印")

    c2 = dict(c1, talk_max_per_hour=2, talk_min_gap_sec=0)
    tb2 = TalkBudget(c2)
    ck(tb2.allow(now=t0) and tb2.allow(now=t0), "不限间隔时前两句放行")
    tb2.note(t0)
    tb2.note(t0)
    ck(tb2.allow(now=t0) is False, "额度用完拦下")
    tb2._roll_hour(t0 + 3600.0)
    ck(tb2.allow(now=t0 + 3600.0) is True, "换个小时额度回来了")

    c3 = dict(c1, talk_min_gap_sec=0, talk_max_per_hour=0, talk_night_quiet=True,
              talk_night_hours="23-6")
    tb3 = TalkBudget(c3)
    # RXH@2026 v30: 拿"当地零点 + 小时数"造时刻, 免得 t0 落在几点直接影响判定
    _tt = time.localtime(t0)
    _mid = time.mktime((_tt.tm_year, _tt.tm_mon, _tt.tm_mday, 0, 0, 0, 0, 0, -1))
    _night = _mid + 14 * 3600          # 14:00 -> 不在 23-6 里
    _deep = _mid + 23 * 3600 + 1800     # 23:30 -> 在深夜区间里
    ck(tb3.allow(now=_night) is True, "白天放行")
    ck(tb3.allow(now=_deep) is False, "深夜静默")
    tb3.configure(dict(c3, talk_night_quiet=False))
    ck(tb3.allow(now=_deep) is True, "热改配置立刻生效")

    c4 = {"talk_budget_on": False}
    tb4 = TalkBudget(c4)
    ck(tb4.allow() is True and tb4.allow("remind") is True, "总开关关掉 = 全放行")
    ck(not tb4.status_line().startswith(WATERMARK + " 说话预算: 开"), "关着读数写关")
    tb5 = TalkBudget({"talk_min_gap_sec": "abc", "talk_max_per_hour": -5,
                      "talk_night_hours": "瞎写"})
    ck(tb5.allow() is True and tb5.status_line().startswith(WATERMARK), "脏配置不炸")
    ck(tb5._gap == 25.0 and tb5._cap == 0, "脏值退默认 / 负数当不限")

    print("-" * 46)
    if fails:
        print("TALKBUDGET-SELFTEST-FAIL x%d: %s" % (len(fails), "; ".join(fails)))
        raise SystemExit(1)
    print("ALL-SELFTEST-OK RXH@2026 v30 说话预算层 自检 %d 项全过" % ok)
