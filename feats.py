# -*- coding: utf-8 -*-
"""RXH@2026 v31: 成就册 + 纪念日 —— 纯文本里程碑, 一次播报, 永久留档。

设计口径(与 v27 生活层一致):
  · 只吃调用方递进来的读数 dict, 本模块不猜路径、不 import 桌宠;
  · 存档就一个 JSON + 一份人类可读 TXT, 删掉 TXT 不影响行为;
  · 每个成就一辈子只播报一次(记在 done 里), 脏读数一律夹掉;
  · 纪念日支持"当天"与"提前几天"两种念叨, 同一天不重复。
"""
from __future__ import annotations

import json
import os
import time

__all__ = ["Feats", "WATERMARK", "STATE_NAME", "LOG_NAME", "MILESTONES"]

WATERMARK = "RXH@2026 v31"
STATE_NAME = "千小姐成就.json"
LOG_NAME = "千小姐成就.txt"

# (键, 阈值, 中文名, 播报模板) —— 键名与 recap/raiser 的读数对齐
DAILY_KEYS = ("focus_today", "inter_today")   # 当日读数: 跨天要重新算

MILESTONES = (
    ("streak_days", 3, "三日连签", "连着来了三天, 有点样子了。"),
    ("streak_days", 7, "七日连签", "七天没断, 这本子我给你留着。"),
    ("streak_days", 30, "一月连签", "一个月了。你倒是真来。"),
    ("best_streak", 100, "百日连签", "最长一百天。这数字我抄进册子了。"),
    ("focus_today", 4, "一天四轮专注", "今天四轮番茄钟, 够了, 别再卷。"),
    ("inter_today", 50, "单日五十互动", "今天戳了我五十回, 很忙还是很想?"),
    ("coins", 50, "攒够五十乖点", "攒下五十乖点了, 换点什么吧。"),
    ("coins", 300, "乖点三百", "三百乖点。你打算让我安静多久?"),
)

BADGE_LINE = "%s [%s] %s\n"


def _num(v, default=0.0):
    try:
        if isinstance(v, bool) or v is None:
            return float(default)
        f = float(v)
        return f if f == f and abs(f) < 1e12 else float(default)
    except Exception:  # noqa: BLE001
        return float(default)


def _flag(cfg, key, default=False):
    try:
        v = cfg.get(key, default)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "on", "true", "yes", "y", "开", "开启", "启用", "是")
        return bool(v)
    except Exception:  # noqa: BLE001
        return bool(default)


def _is_day(bits):
    """三段(年-月-日)或两段(月-日), 且落得进真日历, 才算日期。"""
    try:
        nums = [int(b) for b in bits]
    except Exception:  # noqa: BLE001
        return None
    if len(nums) == 3:
        mi, di = nums[1], nums[2]
    elif len(nums) == 2:
        mi, di = nums[0], nums[1]
    else:
        return None
    if 1 <= mi <= 12 and 1 <= di <= 31:
        return (mi, di)
    return None


def parse_annivs(raw):
    """'认识=05-01; 生日=2024-03-09' -> {月: {日: 名字}}; 两个方向都认, 脏条目安静丢。"""
    out = {}
    for chunk in str(raw or "").replace(chr(0xff1b), ";").replace(",", ";").split(";"):
        day, sep, name = chunk.partition("=")
        if not sep:
            continue
        left, right = day.strip(), name.strip()
        # 哪一边像日期就按哪一边解析 —— 不逼用户记住"名字=日期"的方向
        bits = [b for b in right.replace("/", "-").split("-") if b]
        hit = _is_day(bits)
        flip = False
        if hit is None:
            bits = [b for b in left.replace("/", "-").split("-") if b]
            hit = _is_day(bits)
            flip = True
        if hit is None:
            continue
        mi, di = hit
        label = right if flip else left   # 日期占掉的那一边之外, 才是名字
        if label:
            out.setdefault(mi, {})[di] = label[:16]
    return out


class Feats:
    def __init__(self, cfg=None, app_dir=None, log=None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.log = log if callable(log) else (lambda _t: None)
        self.dir = str(app_dir or os.getcwd())
        self.done = []
        self._anniv_day = ""
        self._last_sig = None
        self._cday = ""

    def configure(self, cfg):
        if isinstance(cfg, dict):
            self.cfg = cfg

    def enabled(self) -> bool:
        return _flag(self.cfg, "feats_on", True)

    # ---------------------------------------------------------------- 存档
    def _state_path(self):
        return os.path.join(self.dir, STATE_NAME)

    def load(self):
        try:
            with open(self._state_path(), "r", encoding="utf-8-sig") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                got = d.get("done")
                self._cday = str(d.get("day") or "")
                legal = set()
                for _k, _thr, _cn, _ln in MILESTONES:
                    legal.add("%s>=%d" % (_k, _thr))
                # 纪念日 tag 带年份、条数不固定, 下面按前缀放行
                keep = []
                today = time.strftime("%Y-%m-%d", time.localtime())
                rolled = bool(self._cday) and self._cday != today   # RXH@2026 v31: 只有跨天才剥当日徽章
                self._cday = today
                for x in (got if isinstance(got, list) else []):
                    if not isinstance(x, str):
                        continue
                    if (x not in legal) and not x.startswith("anniv:"):
                        continue
                    if rolled and any(x.startswith(k + ">=") for k in DAILY_KEYS):
                        continue          # 当日型: 新的一天重新点亮, 同一天重启不重复报
                    keep.append(x)
                self.done = keep
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001
            self.log("成就档读不动: %r" % (exc,))

    def _append_log(self, cn, text):
        """留档失败不影响播报 —— TXT 只是给人看的副本。"""
        try:
            p = os.path.join(self.dir, LOG_NAME)
            new = not os.path.exists(p)
            with open(p, "a", encoding="utf-8") as fh:
                if new:
                    fh.write("千小姐成就册\n================\n")
                fh.write(BADGE_LINE % (time.strftime("%Y-%m-%d %H:%M"), cn, text))
        except Exception as exc:  # noqa: BLE001
            self.log("成就留档失败: %r" % (exc,))

    def _save(self):
        try:
            tmp = self._state_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"ver": 2, "done": self.done, "day": self._cday,
                           "updated": round(time.time(), 2)}, fh,
                          ensure_ascii=False, indent=2)
            os.replace(tmp, self._state_path())
        except Exception as exc:  # noqa: BLE001
            self.log("成就档写不下去: %r" % (exc,))

    # ---------------------------------------------------------------- 主流程
    def check(self, reads=None, now=None):
        """吃读数, 返回这一刻该播报的句子列表(通常 0~1 条)。"""
        try:
            if not self.enabled():
                return []
            stamp = _num(now, time.time()) or time.time()
            rd = reads if isinstance(reads, dict) else {}
            out = []
            hit = False
            # 跨天了: 当日型徽章的"已获得"标记要抹掉, 否则一辈子只亮一次
            day = time.strftime("%Y-%m-%d", time.localtime(stamp))
            if self._cday != day:
                first = self._cday
                self._cday = day
                keep = [x for x in self.done
                        if not any(x.startswith(k + ">=") for k in DAILY_KEYS)]
                if first and len(keep) != len(self.done):
                    hit = True
                self.done = keep
            for key, thr, cn, line in MILESTONES:
                tag = "%s>=%d" % (key, thr)
                if tag in self.done:
                    continue
                if _num(rd.get(key)) >= thr:
                    self.done.append(tag)
                    out.append(line)
                    self._append_log(cn, line)
                    hit = True
            out.extend(self._check_anniv(stamp))
            if hit:
                self._save()
            return out
        except Exception as exc:  # noqa: BLE001
            self.log("成就层不干活: %r" % (exc,))
            return []

    def _check_anniv(self, stamp):
        """纪念日: 当天必说, 提前 1~3 天预告(一年一次, 靠 last_sig 记档)。"""
        out = []
        try:
            if not _flag(self.cfg, "anniv_on", False):
                return out
            table = parse_annivs(self.cfg.get("anniv_list", ""))
            if not table:
                return out
            lt = time.localtime(stamp)
            today = "%02d-%02d" % (lt.tm_mon, lt.tm_mday)
            if self._anniv_day == today:
                return out
            name = table.get(lt.tm_mon, {}).get(lt.tm_mday)
            if name:
                self._anniv_day = today
                tag = "anniv:%04d-%02d-%02d" % (
                    lt.tm_year, lt.tm_mon, lt.tm_mday)   # 带年份: 今年一次, 明年还能说
                if tag in self.done:
                    return out
                self.done.append(tag)
                self._save()
                out.append("今天是%s的日子, 你没忘吧。" % name)
                return out
            lead = int(_num(self.cfg.get("anniv_lead_days", 1), 1.0))
            lead = 0 if lead < 0 else (3 if lead > 3 else lead)
            for back in range(1, lead + 1):
                p = time.localtime(stamp - back * 86400.0)
                pn = table.get(p.tm_mon, {}).get(p.tm_mday)
                if pn:
                    self._anniv_day = today
                    out.append("提醒一句: %d 天后是%s的日子。" % (back, pn))
                    break
            return out
        except Exception:  # noqa: BLE001
            return out

    # ---------------------------------------------------------------- 读数
    def list_lines(self):
        lines = []
        got = set(self.done)
        for key, thr, cn, _line in MILESTONES:
            lines.append("%s %s" % ("[*]" if "%s>=%d" % (key, thr) in got else "[ ]", cn))
        return lines

    def status_line(self) -> str:
        try:
            if not self.enabled():
                return "%s 成就: 关" % WATERMARK
            return "%s 成就: %d/%d · 纪念日%s" % (
                WATERMARK, len(self.done), len(MILESTONES),
                "开" if _flag(self.cfg, "anniv_on", False) else "关")
        except Exception:  # noqa: BLE001
            return "%s 成就: 读数失败" % WATERMARK
