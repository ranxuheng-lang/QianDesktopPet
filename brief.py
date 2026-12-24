# -*- coding: utf-8 -*-
"""RXH@2026 v31: 晨间简报 —— 每天到点一句话: 时段 + 天气(吃见闻缓存) + 今日目标。

纯本地: 不联网、不读盘(天气只吃调用方递进来的缓存文本),
任何异常都吞成空串, 最坏结局是"今天没简报"。
"""
from __future__ import annotations

import time

__all__ = ["MorningBrief", "WATERMARK", "KEYS", "parse_hhmm"]

WATERMARK = "RXH@2026 v31"
KEYS = ("brief_on", "brief_at")
MAX_LEN = 56

OPEN_LINES = [
    "新的一天, 账本我翻页了。",
    "今天也一起把活干完。",
    "先深呼吸一口, 再开第一个网页。",
    "今天的我从零替你记账。",
]
LATE_LINES = [
    "这个点才开始? 早安就省了。",
    "一天过一半了, 简报改成补课。",
    "现在坐下, 今天还来得及。",
]


def parse_hhmm(s, default=(8, 0)):
    """"8:00" / "08:30" -> (时, 分); 读不懂退回 default, 绝不抛。"""
    try:
        text = str(s or "").strip().replace("：", ":")
        hh, _, mm = text.partition(":")
        hi, mi = int(hh), int(mm)
        if 0 <= hi <= 23 and 0 <= mi <= 59:
            return (hi, mi)
    except Exception:  # noqa: BLE001
        pass
    return default


class MorningBrief:
    """到点(默认 08:00)后的第一次 tick 说一句, 当天不再重复。"""

    def __init__(self, cfg=None, log=None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.log = log if callable(log) else (lambda _t: None)
        self._day = ""
        self._done = True          # 默认视为已说过: 开机错过早不补

    def configure(self, cfg):
        """热改配置: 只换引用, 一个字节都不写盘。"""
        if isinstance(cfg, dict):
            self.cfg = cfg

    def enabled(self) -> bool:
        try:
            v = self.cfg.get("brief_on", False)
            if isinstance(v, str):
                return v.strip().lower() in ("1", "on", "true", "yes", "y", "开", "开启", "启用")
            return bool(v)
        except Exception:  # noqa: BLE001
            return False

    def tick(self, now=None, weather_line="", focus_target=0, force=False):
        """返回一句该说的话; 没开/没到点/今天说过 -> 空串。"""
        try:
            stamp = float(now) if now is not None else time.time()
            if not self.enabled():
                return ""
            lt = time.localtime(stamp)
            day = "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday)
            if self._day == day and self._done and not force:   # RXH@2026 v31: force=点名要听
                return ""
            hi, mi = parse_hhmm(self.cfg.get("brief_at", "08:00"))
            minute = lt.tm_hour * 60 + lt.tm_min
            if minute < hi * 60 + mi and not force:
                return ""
            self._day = day
            self._done = True
            head = "早安" if minute < hi * 60 + 180 else "开工"
            pool = OPEN_LINES if minute < 12 * 60 else LATE_LINES
            bits = [head + "。" + pool[int(lt.tm_mday) % len(pool)]]
            w = str(weather_line or "").strip()
            if w:
                bits.append("外面 " + w[:28])
            try:
                ft = int(focus_target or 0)
            except Exception:  # noqa: BLE001
                ft = 0
            if ft > 0:
                bits.append("今天 %d 轮专注" % ft)
            line = " · ".join(bits)
            return line[: MAX_LEN - 1] + "。" if len(line) > MAX_LEN else line
        except Exception as exc:  # noqa: BLE001
            try:
                self.log("简报失败: %r" % (exc,))
            except Exception:  # noqa: BLE001
                pass
            return ""
