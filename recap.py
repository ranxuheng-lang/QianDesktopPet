# -*- coding: utf-8 -*-
# RXH@2026 v27
r"""千小姐每日小结层(RXH@2026 v27) —— 把"今天我们一起干了什么"攒成一句话。

这一层不算数, 只**记账**: 数据全部由调用方(pet.py)以 provider 回调注进来,
本模块绝不 import 桌宠的任何其它模块, 也绝不在渲染帧里碰磁盘 —— 它是
"每 10 帧采一次、跨天才上盘"的廉价累加器, 主体框架一条没动。

可注入的字段(FIELDS):
  chat_lines  今天和我说话的句数
  tokens      今天烧掉的 token
  busy_min    今天陪你在键盘鼠标上花掉的分钟
  inter       今天的互动次数(投喂/抚摸/对话)
  feed        此刻的饱腹(0~100, 取最近一次采样)
  spirit      此刻的精神
  affinity    此刻的好感
  streak      连续养成天数
  news        今天聊过的见闻条数
  reminds     今天被我催过的提醒次数
  pokes       今天戳我的次数
provider 返回 None/脏值一律忽略; 累积型字段取"今天见过的最大值",
瞬时型字段(三个数值 + streak)取"最近一次有效值", 见 INSTANT_FIELDS。

到了 recap_at(默认 21:30)且今天还没播报过, due() 吐一条事件让调用方去说;
recap_file 打开时另把当天记账追加进「千小姐日报.txt」(纯文本, 随时可删)。
账本落在调用方给的绝对路径上; 路径不合法就拒写(绝不去 CWD 造目录 ——
这是 v27 在 persona.py 上刚踩过的坑, 这里从设计就堵死)。
recap_enabled=False -> 整层空转: 不采样、不播报、不落盘、不建文件。
所有公开方法异常不外抛(RXH@2026 v27 铁律)。
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from pathlib import Path

WATERMARK = "RXH@2026 v27"      # RXH@2026 v27: 状态行与自检都以它为准
STATE_NAME = "千小姐小结.json"   # 记账本: 路径由调用方给, 本模块不猜
REPORT_NAME = "千小姐日报.txt"   # 可选的纯文本日报(和记账本同目录)
MAX_RECORDS = 120                # 内存里最多留多少天的账, 多出来的从最旧丢
ACCUM_FIELDS = ("chat_lines", "tokens", "busy_min", "inter", "news",
                 "reminds", "pokes", "focus_rounds")   # RXH@2026 v30: 番茄钟轮数
INSTANT_FIELDS = ("feed", "spirit", "affinity", "streak")
FIELDS = ACCUM_FIELDS + INSTANT_FIELDS
MAX_LINE = 90                    # 一句播报的字数封顶(气泡装不下就难看了)
DEFAULT_AT = 21 * 60 + 30        # 默认 21:30 播报
MIN_AT = 0
MAX_AT = 24 * 60 - 1
FILE_CAP_LINES = 900             # 日报文本封顶行数, 超了从最旧裁
UNIT_CHARS = 14                  # RXH@2026 v27: "日报"一列的视觉宽度(中文按字算)
RECAP_SOUND = "pet"              # 播报音效: 必须是 sfx.EVENTS 里的真名
SFX_EVENT_NAMES = ("poke", "pet", "feed", "drag", "drop", "hello",
                   "guess_ok", "guess_no")   # 与 sfx.py 对齐, 自检据此断言
EMPTY_LINE = "今天账上空空的, 一句也没记上。"   # 凑不出一句话时的唯一台词
TEXT_HEADS = ("今天这样过的：", "给你记了一笔：", "收工前对个账：",
              "今天大概是：")             # RXH@2026 v27: 播报开场词, 换着说
LABELS = {                       # 字段 -> 中文短名(播报/日报/面板共用一张表)
    "chat_lines": "说话", "tokens": "Token", "busy_min": "陪伴分",
    "inter": "互动", "feed": "饱腹", "spirit": "精神",
    "affinity": "好感", "streak": "连续天", "news": "见闻",
"reminds": "提醒", "pokes": "戳", "focus_rounds": "专注轮",
}
WEEK_DAYS = 7
MONTH_DAYS = 30                    # RXH@2026 v31: 月报的窗口                    # week_lines 最多回看几天

_INT_RE = re.compile(r"^[-+]?\d+$")


def _day_str(when: float | None = None) -> str:
    """今天是哪一天(YYYY-MM-DD, 本地日)。RXH@2026 v27: 只认墙钟, 和 raising 同一把尺。"""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(
            time.time() if when is None else float(when)))
    except Exception:                            # noqa: BLE001
        return "1970-01-01"


def _minutes_of_day(when: float | None = None) -> float:
    """此刻是今天第几分钟: 播报时刻用墙钟比, 不用累计秒数(合盖会骗人)。"""
    try:
        st = time.localtime(time.time() if when is None else float(when))
        return st.tm_hour * 60.0 + st.tm_min + st.tm_sec / 60.0
    except Exception:                            # noqa: BLE001
        return 0.0


def _as_num(value) -> float | None:
    """脏值防线: 只吃真数字(int/float/纯数字串/bool 不算), nan/inf 不要。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            f = float(value)
        except Exception:                        # noqa: BLE001
            return None
        return f if f == f and abs(f) != float("inf") and -1e15 < f < 1e15 else None
    if isinstance(value, str) and _INT_RE.match(value.strip()):
        try:
            return float(value.strip())
        except Exception:                        # noqa: BLE001
            return None
    return None


def _fmt_num(value: float | None) -> str:
    """给人看的数: 整数不带小数点, token 过万说万。"""
    if value is None:
        return "0"
    if abs(value) >= 10000:
        return "%.1f万" % (value / 10000.0)
    if abs(value - round(value)) < 0.05:
        return "%d" % round(value)
    return "%.1f" % value


def _clip(value, limit: int = MAX_LINE) -> str:
    """字数封顶(RXH@2026 v27): 非字符串先转字符串, 超了截断加省略号。"""
    try:
        s = value if isinstance(value, str) else str(value)
    except Exception:                        # noqa: BLE001
        return ""
    s = s.strip()
    lim = int(limit) if isinstance(limit, (int, float)) and limit > 0 else MAX_LINE
    return s if len(s) <= lim else s[:max(1, lim - 1)] + "\u2026"


def _hhmm_to_min(text, default: float = DEFAULT_AT) -> float:
    """'21:30' -> 1290.0; 脏值退回默认。RXH@2026 v27: 与 reminders 的收工时刻同写法。"""
    try:
        s = str(text).strip()
        if ":" not in s:
            return float(default)
        hh, mm = s.split(":", 1)
        h = int(re.sub(r"\D", "", hh) or "0")
        m = int(re.sub(r"\D", "", mm) or "0")
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return float(default)
        return h * 60.0 + m
    except Exception:                            # noqa: BLE001
        return float(default)


def parse_hhmm(text, default: str = "21:30") -> float:
    """面板写回用的对外别名: 脏值退回 default 字符串换算的分钟。"""
    return _hhmm_to_min(text, _hhmm_to_min(default, DEFAULT_AT))


def _truthy(value, default: bool = True) -> bool:
    """cfg 里的开关读法: 缺省按 default; 字符串认 '0/off/false/关'。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if not s:
            return default
        return s not in ("0", "off", "false", "no", "n", "关", "关闭", "否", "不开")
    return default


def _state_path_for(app_dir) -> Path | None:
    """记账本该落在哪(RXH@2026 v27): 只认绝对路径的 str/PathLike。
    类型不对、空串、含控制字符、相对路径 -> None(= 不落盘)。绝不退到 CWD。"""
    try:
        if isinstance(app_dir, bool) or not isinstance(app_dir, (str, os.PathLike)):
            return None
        s = str(app_dir).strip()
        if not s or any(ord(c) < 32 or ord(c) == 127 for c in s):
            return None
        p = Path(s)
        return p / STATE_NAME if p.is_absolute() else None
    except Exception:                            # noqa: BLE001
        return None

# ------------------------------------------------------------------ 记账层
class Recap:
    """今天一起干了什么(RXH@2026 v27)。

    状态全在这一个对象里: 今天的累加值、最近一次瞬时值、历史账本、今天报过没。
    一把可重入锁; 采样(sample)只读 provider 的内存缓存, 上盘只发生在 save /
    write_report 两处, 且都由调用方挑时机(跨天、播报后、退出前)。
    所有公开方法异常不外抛 —— 这层宁可一句都不说, 也不能把桌宠带崩。
    """

    def __init__(self, cfg: dict | None = None, state_path=None,
                 providers: dict | None = None, rng=None, log=None):
        self._lock = threading.RLock()
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.providers = providers if isinstance(providers, dict) else {}
        self.log = log if callable(log) else (lambda s: None)
        self.rng = rng if isinstance(rng, random.Random) else random.Random()
        self.state_path = self._fix_path(state_path)   # 不合法 -> None(纯内存)
        self.enabled = _truthy(self.cfg.get("recap_enabled"), True)
        self.file_on = _truthy(self.cfg.get("recap_file"), True)
        self.at_min = _hhmm_to_min(self.cfg.get("recap_at", "21:30"), DEFAULT_AT)
        self.day = _day_str()
        self.today = {k: None for k in ACCUM_FIELDS}   # 累加: 没采到就是 None
        self.instant = {k: None for k in INSTANT_FIELDS}
        self.records: dict[str, dict] = {}
        self.done_today = False                        # 今天已经播报过
        self.last_text = ""                            # 最近一次真正说出口的那句
        self._errors = 0
        self._samples = 0
        self._reads = 0

    # ---------------------------------------------------------------- 小工具
    @staticmethod
    def _fix_path(state_path) -> Path | None:
        """记账本路径: 收 str/PathLike 的绝对路径; 脏值一律 None(只走内存)。"""
        try:
            if isinstance(state_path, bool) or not isinstance(
                    state_path, (str, os.PathLike)):
                return None
            s = str(state_path).strip()
            if not s or any(ord(c) < 32 or ord(c) == 127 for c in s):
                return None
            p = Path(s)
            return p if p.is_absolute() else None
        except Exception:                            # noqa: BLE001
            return None

    def _roll(self, stamp: float) -> None:
        """换天了(RXH@2026 v27): 把昨天的账归档, 今天从零开始。调用方需持锁。"""
        d = _day_str(stamp)
        if d == self.day:
            return
        if self.day and any(v is not None for v in self.today.values()):
            self.records[self.day] = self._merged()
        self.today = {k: None for k in ACCUM_FIELDS}
        self.done_today = False
        self.day = d
        while len(self.records) > MAX_RECORDS:       # 老账丢掉, 别让内存无限长
            self.records.pop(min(self.records))

    def _merged(self, day: str | None = None) -> dict:
        """某天完整的一份账: 累加项补 0, 瞬时项原样(None 也留着)。"""
        out = {"day": day or self.day}
        for k in ACCUM_FIELDS:
            out[k] = self.today.get(k)
        for k in INSTANT_FIELDS:
            out[k] = self.instant.get(k)
        return out

    def _value(self, src: dict, k: str, day: str | None = None):
        """取数: 今天看现账, 其他天翻归档; 拿不到给 None。"""
        if day is None or day == self.day:
            return src.get(k)
        rec = self.records.get(day)
        return rec.get(k) if isinstance(rec, dict) else None


    # ---------------------------------------------------------------- 取数
    def today_fields(self) -> dict:
        """今天完整的一份账(RXH@2026 v30): 成长卡要读 focus_rounds, 别再翻私有字段。"""
        with self._lock:
            return self._merged()


    # ---------------------------------------------------------------- 配置
    def configure(self, cfg: dict) -> None:
        """面板热改: 只换开关与时刻, 已记的账不清(RXH@2026 v27)。"""
        try:
            with self._lock:
                if isinstance(cfg, dict):
                    self.cfg = cfg
                self.enabled = _truthy(self.cfg.get("recap_enabled"), True)
                self.file_on = _truthy(self.cfg.get("recap_file"), True)
                self.at_min = _hhmm_to_min(
                    self.cfg.get("recap_at", "21:30"), DEFAULT_AT)
        except Exception as exc:                     # noqa: BLE001
            self._errors += 1
            self.log("小结配置没吃下去: %r" % (exc,))

    def set_providers(self, providers: dict | None) -> None:
        """换一批数据源(pet.py 接线用): 只收 dict, 值必须可调用。"""
        try:
            with self._lock:
                if isinstance(providers, dict):
                    self.providers = dict(providers)
                else:
                    self.providers = {}
        except Exception:                            # noqa: BLE001
            pass
    # ---------------------------------------------------------------- 采样
    def add(self, field, n: float = 1, now: float | None = None) -> bool:
        """调用方主动记一笔(RXH@2026 v27): 提醒催了一次、戳了一下、看了条见闻。
        只吃 FIELDS 里的名字和真数字; 非法输入静默 False, 不抛。"""
        try:
            if field not in FIELDS:
                return False
            v = _as_num(n)
            if v is None:
                return False
            stamp = time.time() if now is None else float(now)
            with self._lock:
                if not self.enabled:
                    return False
                self._roll(stamp)
                if field in INSTANT_FIELDS:
                    self.instant[field] = v
                    return True
                cur = self.today.get(field)
                self.today[field] = (cur or 0.0) + v
                self._samples += 1
                return True
        except Exception:                          # noqa: BLE001
            self._errors += 1
            return False

    def sample(self, now: float | None = None) -> dict:
        """采一次账(RXH@2026 v27): 只调 provider 的内存读法, 一次磁盘都不碰。
        provider 由接线方给(见 set_providers), 本模块不认识桌宠的其它部分。"""
        try:
            stamp = time.time() if now is None else float(now)
        except Exception:                          # noqa: BLE001
            stamp = time.time()
        try:
            with self._lock:
                if not self.enabled:
                    return {}
                self._roll(stamp)
                for key in FIELDS:
                    src = self.providers.get(key)
                    if src is None:
                        continue
                    try:                           # RXH@2026 v27: 可直接给数值, 也可给回调
                        v = _as_num(src() if callable(src) else src)
                    except Exception:              # noqa: BLE001
                        self._errors += 1
                        continue
                    if v is None:
                        continue
                    if key in INSTANT_FIELDS:
                        self.instant[key] = v      # 瞬时值: 最近一次说话算数
                    else:
                        cur = self.today.get(key)
                        if cur is None or v > cur:  # 累加值: 取今天见过的最高
                            self.today[key] = v
                self._samples += 1
                return self._merged()
        except Exception as exc:                   # noqa: BLE001
            self._errors += 1
            self.log("小结采样没成: %r" % (exc,))
            return {}

    # ---------------------------------------------------------------- 播报
    def _has_data(self) -> bool:
        """今天账上有没有东西: 全 None/0 就别硬凑一句话。"""
        # RXH@2026 v27: 只认"今天"的累加账。instant 跨天不清零,
        # 拿昨天的 streak 顶数会让小结在毫无新账的日子也开口。
        for k in ACCUM_FIELDS:
            v = self.today.get(k)
            if v:
                return True
        return False

    def due(self, now: float | None = None) -> dict | None:
        """到点没到点(RXH@2026 v27): 过了 recap_at、今天还没报过、账上有货 -> 事件。
        只回答不消耗, 真正取走用 fire(); 调用方没取也不会漏(下一帧还会问)。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                if not self.enabled:
                    return None
                # RXH@2026 v27: 必须先换日再看"报过没" —— 顺序反了的话, 昨天报过一次
                # 就把今天也一起堵死, 每日小结会变成"一辈子只说一次"。
                self._roll(stamp)
                if self.done_today:
                    return None
                if _minutes_of_day(stamp) < self.at_min:
                    return None
                if not self._has_data():
                    return None
                return {"kind": "recap", "day": self.day,
                        "sound": RECAP_SOUND, "text": self.build_text(stamp)}
        except Exception:                          # noqa: BLE001
            self._errors += 1
            return None

    def fire(self, now: float | None = None) -> dict | None:
        """取走今天这条小结: 吐出事件并记账"今天报过了"。"""
        try:
            with self._lock:
                ev = self.due(now)
                if ev is None:
                    return None
                self.done_today = True
                return ev
        except Exception:                          # noqa: BLE001
            self._errors += 1
            return None

    def build_text(self, now: float | None = None) -> str:
        """一条气泡文案(RXH@2026 v27): 挑今天最有分量的一两件事说, 不报流水账。"""
        try:
            with self._lock:
                if not self._has_data():
                    return EMPTY_LINE
                lines = self._lines_locked()
                if not lines:
                    return EMPTY_LINE
                pick = lines[:2] if len(lines) > 2 else lines
                text = "；".join(pick)
                head = self.rng.choice(TEXT_HEADS) if len(lines) > 1 else "今天这样过的："
                return _clip(head + text, MAX_LINE)
        except Exception:                          # noqa: BLE001
            return "今天的小结我算岔了, 明天再补上。"

    def lines(self, day: str | None = None, now: float | None = None) -> list:
        """完整账目(菜单/IPC 用, 多行短句): 不截成一句, 一行一项。"""
        try:
            with self._lock:
                return self._lines_locked(day=day)
        except Exception:                          # noqa: BLE001
            return []

    def _lines_locked(self, *, day: str | None = None) -> list:
        src = self.today
        inst = self.instant
        if day is not None and day != self.day:
            rec = self.records.get(day)
            if not isinstance(rec, dict):
                return []
            src = rec
            inst = rec
        out = []
        cl = _as_num(self._value(src, "chat_lines", day))
        it = _as_num(self._value(src, "inter", day))
        if cl or it:
            out.append("说话 %s 句, 互动 %s 次" % (_fmt_num(cl), _fmt_num(it)))
        tk = _as_num(self._value(src, "tokens", day))
        if tk:
            out.append("token 走了 %s" % _fmt_num(tk))
        bm = _as_num(self._value(src, "busy_min", day))
        if bm:
            out.append("陪你在键盘上坐了 %s 分钟" % _fmt_num(bm))
        ns = _as_num(self._value(src, "news", day))
        rm = _as_num(self._value(src, "reminds", day))
        pk = _as_num(self._value(src, "pokes", day))
        tail = []
        if ns:
            tail.append("见闻 %s 条" % _fmt_num(ns))
        if rm:
            tail.append("催了 %s 次" % _fmt_num(rm))
        fr = _as_num(self._value(src, "focus_rounds", day))
        if pk:
            tail.append("被我戳了 %s 下" % _fmt_num(pk))
        # RXH@2026 v30: 番茄钟跑了几轮, 和小结记在同一本账上
        if fr:
            tail.append("番茄钟 %s 轮" % _fmt_num(fr))
        if tail:
            out.append(", ".join(tail))
        fd = _as_num(self._value(inst, "feed", day))
        sp = _as_num(self._value(inst, "spirit", day))
        af = _as_num(self._value(inst, "affinity", day))
        if fd is not None or sp is not None or af is not None:
            out.append("我现在 饱腹%s 精神%s 好感%s" % (
                _fmt_num(fd or 0), _fmt_num(sp or 0), _fmt_num(af or 0)))
        sk = _as_num(self._value(inst, "streak", day))
        if sk:
            out.append("连着 %s 天了" % _fmt_num(sk))
        if not out:
            out.append(EMPTY_LINE)
        return [_clip(s, MAX_LINE) for s in out][:6]

    def status_line(self, now: float | None = None) -> str:
        """面板一行读数(RXH@2026 v27): 开关/时刻/今天的数, 不碰磁盘。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                if not self.enabled:
                    return "每日小结: 关"
                self._roll(stamp)
                at = "%02d:%02d" % (int(self.at_min) // 60, int(self.at_min) % 60)
                bits = []
                for key, label in (("chat_lines", "话"), ("inter", "互动"),
("tokens", "token"), ("busy_min", "陪伴分"), ("focus_rounds", "专注轮")):
                    v = self.today.get(key)
                    if v:
                        bits.append("%s%s" % (label, _fmt_num(v)))
                got = "今天 " + "/".join(bits) if bits else "今天还空着"
                return "每日小结: 开 %s报 %s (%s%s)" % (
                    at, got, "已报" if self.done_today else "未报",
                    ", 坏%d次" % self._errors if self._errors else "")
        except Exception as exc:                   # noqa: BLE001
            return "小结读数算不出来: %r" % (exc,)
    # ---------------------------------------------------------------- 落盘
    @property
    def errors(self) -> int:
        """异常台账计数(RXH@2026 v27): 自检和面板读数都看它, 不改行为。"""
        try:
            with self._lock:
                return int(self._errors)
        except Exception:                            # noqa: BLE001
            return 0

    def reset(self, now: float | None = None) -> str:
        """重开今天的账(RXH@2026 v27): 只清今天与"报过没", 历史归档留着。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                self.today = {k: None for k in ACCUM_FIELDS}
                self.done_today = False
                self.last_text = ""
                self.day = _day_str(stamp)
                self._roll(stamp)
            return "好, 今天重新记。"
        except Exception:                            # noqa: BLE001
            self._errors += 1
            return ""

    def save(self, now: float | None = None) -> bool:
        """记账本上盘(RXH@2026 v27): 关着 / 没有合法绝对路径 -> 直接 False, 不建目录。"""
        tmp = None
        try:
            with self._lock:
                if not self.enabled or self.state_path is None:
                    return False
                stamp = time.time() if now is None else float(now)
                self._roll(stamp)
                recs = {k: self.records[k] for k in sorted(self.records)[-MAX_RECORDS:]}
                d = {"ver": 1, "watermark": WATERMARK, "day": self.day,
                     "today": {k: self.today.get(k) for k in ACCUM_FIELDS},
                     "instant": {k: self.instant.get(k) for k in INSTANT_FIELDS},
                     "done": bool(self.done_today), "at": round(self.at_min, 2),
                     "last_text": self.last_text,
                     "records": recs}
                p = self.state_path
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".tmp")
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(d, fh, ensure_ascii=False, indent=1)
                os.replace(str(tmp), str(p))
                return True
        except Exception as exc:                     # noqa: BLE001
            self._errors += 1
            self.log("小结账本没写下去: %r" % (exc,))
            if tmp is not None:
                try:
                    if tmp.exists():
                        os.remove(str(tmp))
                except Exception:                    # noqa: BLE001
                    pass
            return False

    def load(self, now: float | None = None) -> bool:
        """读回记账本(RXH@2026 v27): 读不到/坏了 -> False, 一切按内存现值继续。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                if self.state_path is None or not self.state_path.is_file():
                    return False
                d = json.loads(self.state_path.read_text(encoding="utf-8"))
                if not isinstance(d, dict):
                    return False
                recs = d.get("records")
                if isinstance(recs, dict):
                    clean = {}
                    for k, v in recs.items():
                        if isinstance(v, dict):
                            clean[str(k)] = {f: _as_num(v.get(f))
                                             for f in FIELDS if _as_num(v.get(f)) is not None}
                    self.records = dict(sorted(clean.items())[-MAX_RECORDS:])
                # RXH@2026 v27: 必须先按 stamp 换日, 再比对 d["day"]。
                # __init__ 把 self.day 设成"真实今天", 顺序反了模拟日期永远对不上,
                # 今天的账/播报状态/last_text 就再也读不回来。
                self._roll(stamp)
                today = d.get("today")
                if isinstance(today, dict) and str(d.get("day") or "") == self.day:
                    for k in ACCUM_FIELDS:
                        v = _as_num(today.get(k))
                        cur = self.today.get(k)
                        if v is not None and (cur is None or v > cur):
                            self.today[k] = v
                    self.done_today = bool(d.get("done"))
                    lt = d.get("last_text")
                    if isinstance(lt, str):
                        self.last_text = _clip(lt, MAX_LINE)
                inst = d.get("instant")
                if isinstance(inst, dict):
                    for k in INSTANT_FIELDS:
                        v = _as_num(inst.get(k))
                        if v is not None and self.instant.get(k) is None:
                            self.instant[k] = v
                self._reads += 1
                return True
        except Exception as exc:                     # noqa: BLE001
            self._errors += 1
            self.log("小结账本读不动: %r" % (exc,))
            return False

    def report_path(self) -> Path | None:
        """「千小姐日报.txt」在哪(RXH@2026 v27): 跟着记账本走, 没合法路径就没日报。"""
        try:
            return self.state_path.parent / REPORT_NAME if self.state_path else None
        except Exception:                            # noqa: BLE001
            return None

    def write_report(self, now: float | None = None) -> bool:
        """把今天这本账追加进「千小姐日报.txt」(RXH@2026 v27)。
        recap_file 关着 / 没合法路径 / 今天已经写过 -> False, 一个字节都不动。
        写法: 先整读回来判重, 再整体写回(顺带把超过 FILE_CAP_LINES 的老账从头部裁掉),
        单次替换走 .tmp + os.replace, 不把半截文件留在桌上。"""
        try:
            with self._lock:
                if not self.enabled or not self.file_on:
                    return False
                p = self.report_path()
                if p is None:
                    return False
                stamp = time.time() if now is None else float(now)
                self._roll(stamp)
                day = self.day
                body = self._lines_locked(day=None)
                head = "=== %s  每日小结 (RXH@2026 v27) ===" % day
                old = ""
                if p.is_file():
                    try:
                        old = p.read_text(encoding="utf-8", errors="ignore")
                    except Exception:                # noqa: BLE001
                        old = ""
                    if head in old:                  # 今天已经写过了
                        return False
                block = head + "\n" + "\n".join("  " + s for s in body) + "\n"
                if old:
                    lines = old.split("\n")
                    keep = lines[-(FILE_CAP_LINES if len(lines) > FILE_CAP_LINES else len(lines)):]
                    old = "\n".join(keep).strip("\n") + "\n\n"
                data = (old + block).encode("utf-8")
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".tmp")
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(str(tmp), str(p))
                return True
        except Exception as exc:                     # noqa: BLE001
            self._errors += 1
            self.log("日报没写成: %r" % (exc,))
            return False

    # ---------------------------------------------------------------- 对外一句话
    def say(self, now: float | None = None) -> str:
        """接线用的总入口(RXH@2026 v27): 到点就吐出今天这句小结并顺手落盘; 没到点给 ""。"""
        try:
            ev = self.fire(now)
            if not isinstance(ev, dict):
                return ""
            text = _clip(ev.get("text", ""), MAX_LINE)
            with self._lock:
                self.last_text = text
            self.write_report(now)
            self.save(now)
            return text
        except Exception:                            # noqa: BLE001
            self._errors += 1
            return ""

    def week_lines(self, now: float | None = None) -> list:
        """最近一周的账(RXH@2026 v27): 一行一天, 从旧到新; 没账的日子不占行。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                self._roll(stamp)
                days = [_day_str(stamp - k * 86400.0) for k in range(WEEK_DAYS - 1, -1, -1)]
                out = []
                for d in days:
                    if d == self.day:
                        if not self._has_data():
                            continue
                        body = self._lines_locked(day=None)
                    else:
                        if d not in self.records:
                            continue
                        body = self._lines_locked(day=d)
                    out.append("%s: %s" % (d[5:].replace("-", "/"), "; ".join(body)))
                return [_clip(s, MAX_LINE * 2) for s in out] or ["这一周账上都是空的。"]
        except Exception:                            # noqa: BLE001
            self._errors += 1
            return ["一周的账算不出来, 先记着。"]
    def month_lines(self, now: float | None = None) -> list:
        """最近三十天的账(RXH@2026 v31): 一天一行, 从旧到新, 没账的不占行。"""
        try:
            stamp = time.time() if now is None else float(now)
            with self._lock:
                self._roll(stamp)
                days = [_day_str(stamp - k * 86400.0)
                        for k in range(MONTH_DAYS - 1, -1, -1)]
                out = []
                for d in days:
                    if d == self.day:
                        if not self._has_data():
                            continue
                        body = self._lines_locked(day=None)
                    else:
                        if d not in self.records:
                            continue
                        body = self._lines_locked(day=d)
                    out.append("%s: %s" % (d[5:].replace("-", "/"), "; ".join(body)))
                return [_clip(s, MAX_LINE * 2) for s in out] or ["这个月账上都是空的。"]
        except Exception:                            # noqa: BLE001
            self._errors += 1
            return ["一个月的账算不出来, 先记着。"]

# ------------------------------------------------------------------ 自检
if __name__ == "__main__":
    # RXH@2026 v27: 就地自证 —— 全程只在 tempfile 里跑, 用 now 参数控日期, 不碰真实存档。
    # 覆盖: 累加取最大/脏值忽略、到点只报一次、跨天滚账、日报落盘与判重、
    # 相对路径与各种脏路径一律拒写(且 CWD 一个字节都不许多)、坏档不炸、
    # 存->读往返、封顶裁剪、开关关闭全空转、provider 抛异常记账、say/week_lines/reset。
    import random as _random
    import tempfile as _tf

    _fails = []
    _npass = 0

    def _ck(cond, tag):
        global _npass
        print(("[ok]   " if cond else "[FAIL] ") + tag)
        if cond:
            _npass += 1
        else:
            _fails.append(tag)

    def _at(y, m, d, hh, mm=0):
        """本地时区的"那天那刻"。"""
        return time.mktime((y, m, d, hh, mm, 0, 0, 0, -1))

    _NOON = _at(2026, 6, 15, 12, 0)
    _AT = _at(2026, 6, 15, 21, 35)
    _NIGHT = _at(2026, 6, 15, 22, 0)
    _NEXT = _at(2026, 6, 16, 10, 0)
    _NEXT_AT = _at(2026, 6, 16, 21, 40)
    _tmp = Path(_tf.mkdtemp(prefix="recap_self_"))
    _SP = _tmp / STATE_NAME

    # 1) 记账: 累加取最大、瞬时取最近、脏值忽略
    box = {"chat_lines": 3, "tokens": 1200, "busy_min": 40, "inter": 5,
           "feed": 71.0, "spirit": 66.0, "affinity": 10.0, "streak": 4,
           "news": 2, "reminds": 1, "pokes": 7}
    rc = Recap({"recap_enabled": True, "recap_file": True, "recap_at": "21:30"},
               state_path=_SP, providers=dict(box), rng=_random.Random(7))
    rc.sample(_NOON)
    box.update(chat_lines=9, feed=55.0, tokens="bad", news=0, reminds=0, pokes=0)
    rc.set_providers(box)                        # RXH@2026 v27: providers 是快照, 改了要重塞
    rc.sample(_NIGHT)
    _ck(rc.today["chat_lines"] == 9, "累加取最大值: 3 -> 9")
    _ck(rc.today["tokens"] == 1200, "脏 tokens 忽略, 旧值还在")
    _ck(rc.instant["feed"] == 55.0, "瞬时值取最近一次")
    _ck(rc.instant["streak"] == 4, "streak 进了账本")
    _ck(rc.today["pokes"] == 7, "累加取最大: provider 后来的 0 抹不掉已有的 7")
    _ck(rc.state_path == _SP, "绝对路径照收")
    _ck(rc.add("pokes", 1, _NIGHT) is True and rc.today["pokes"] == 8, "add 在已记的数上再 +1")
    _ck(rc.add("eye", 1) is False and rc.add("chat_lines", "x") is False,
        "非法字段/脏数值一律 False 不抛")


    # 2) 播报: 未到点不报, 到点报一次, 音效名合法, 文案不超长
    _ck(rc.due(_NOON) is None, "21:30 之前不播报")
    ev = rc.due(_AT)
    _ck(isinstance(ev, dict), "到点吐出一条事件")
    if isinstance(ev, dict):
        _ck(ev.get("kind") == "recap" and set(("kind", "text", "sound", "day")) <= set(ev),
            "事件含 kind/text/sound/day: %s" % sorted(ev))
        _ck(ev.get("sound") in SFX_EVENT_NAMES, "sound 取自 sfx 八字名单: %r" % ev.get("sound"))
        _ck(6 <= len(ev.get("text", "")) <= MAX_LINE, "播报 6~%d 字" % MAX_LINE)
    _ck(rc.due(_NIGHT) is not None, "due 只回答不消耗(还能再问)")
    got = rc.fire(_NIGHT)
    _ck(isinstance(got, dict) and rc.fire(_at(2026, 6, 15, 23, 30)) is None,
        "fire 取走之后今天不再重复播报")
    _ck(rc.last_text == "", "fire 本身不写 last_text(那是 say 的账)")
    _ck(rc.say(_NIGHT + 60) == "", "同一晚已报过 -> say 不开口")
    rc.sample(_NEXT_AT)
    _ck(rc.say(_NEXT_AT) != "", "换天并记下新账 -> say 又能给出一句")
    _ck(rc.done_today is True and rc.day == "2026-06-16", "say 记下了今天报过")
    _ck(rc.last_text and len(rc.last_text) >= 6, "last_text 留着给人复述")

    # 3) 日报落盘 + 判重 + 开关
    rp = _tmp / REPORT_NAME
    _ck(rp.is_file(), "recap_file=True -> 写出「%s」" % REPORT_NAME)
    body = rp.read_text(encoding="utf-8") if rp.is_file() else ""
    _ck(rc.day in body and "RXH@2026" in body, "日报含当天日期与水印")
    _ck(body.count("每日小结") == 1, "一天只落一段(共 %d 段)" % body.count("每日小结"))
    _ck(rc.write_report(_at(2026, 6, 16, 22, 0)) is False, "同一天第二次不重复写")
    _ck(rc.report_path().name == REPORT_NAME, "report_path 跟着记账本走")
    _ck(rc.lines("2026-06-15", _NEXT_AT) != [] and rc.lines("1999-01-01", _NEXT_AT) == [],
        "lines(day): 记过的那天有行, 没记过的回空表")
    rc_off = Recap({"recap_enabled": True, "recap_file": False}, state_path=_SP,
                   providers=dict(box), rng=_random.Random(1))
    _ck(rc_off.write_report(_NIGHT) is False, "recap_file=False 不写文件")

    # 4) 跨天滚账: 旧账归档, 今天从零
    box3 = {"chat_lines": 4, "tokens": 80, "inter": 2, "busy_min": 5,
            "feed": 60.0, "spirit": 70.0, "affinity": 9.0, "streak": 6}
    rc3 = Recap({"recap_enabled": True, "recap_file": False}, state_path=_tmp / "b.json",
                providers=dict(box3), rng=_random.Random(3))
    rc3.sample(_NOON)
    _ck(rc3.day == "2026-06-15", "滚账前还挂着 06-15")
    rc3.set_providers({})
    rc3.sample(_NEXT)
    _ck(rc3.day == "2026-06-16" and rc3.today["chat_lines"] is None, "换天重开, 今天从零")
    _ck(rc3.records["2026-06-15"]["chat_lines"] == 4 and rc3.records["2026-06-15"]["tokens"] == 80,
        "旧账整本进了 records")
    _ck(rc3.due(_NEXT_AT) is None, "今天没新账 -> 到点也不报(昨天不顶数)")
    _ck(rc3.lines("2026-06-15", _NEXT) != [], "lines(day) 翻得出旧账")
    _ck(rc3.lines("1999-01-01", _NEXT) == [], "没记过的日子回空表")
    _ck(rc3.status_line(_NEXT).startswith("每日小结: 开"), "状态行以中文开关打头: %s" % rc3.status_line(_NEXT)[:30])
    _ck(Recap({"recap_enabled": False}).status_line().startswith("每日小结: 关"), "关着的状态行也规矩")

    # 5) 空账本: 只一句开场, 绝不硬凑
    rc4 = Recap({"recap_enabled": True}, state_path=_tmp / "c.json", rng=_random.Random(2))
    rc4.sample(_NEXT)
    _ck(rc4.today["chat_lines"] is None, "没数据时是 None 而不是 0")
    _ck(rc4.build_text(_NEXT) == EMPTY_LINE, "空账本只说那一句开场")
    _ck(rc4.due(_NEXT_AT) is None and rc4.say(_NEXT_AT) == "", "一句凑不出来就不说")

    # 6) 路径护栏: 相对路径与各种脏值全拒收, CWD 一个字节都不许多写
    _cwd = _tf.mkdtemp(prefix="recap_cwd_")
    _old = os.getcwd()
    os.chdir(_cwd)
    try:
        for bad in ("sub/dir", "personas", ".", "..", None, 123, [], b"x", {}, 0, object(), True, 3.5):
            if Recap(state_path=bad).state_path is not None:
                _ck(False, "脏 state_path 应拒收: %r" % (bad,))
                break
        else:
            _ck(True, "脏/相对 state_path 全拒收(只认绝对路径)")
        rc5 = Recap({"recap_enabled": True, "recap_file": True}, state_path="sub/dir",
                    providers={"chat_lines": 4}, rng=_random.Random(4))
        rc5.sample(_NOON)
        # RXH@2026 v27: 先验内存账再验不落盘 —— say 跨天会把 today 滚掉, 顺序反了会误判
        _ck(rc5.today["chat_lines"] == 4, "照样在内存里记着账")
        _ck(rc5.save(_NOON) is False and rc5.write_report(_NOON) is False,
            "没有合法路径就不落盘")
        _ck(rc5.say(_AT) != "", "脏路径也挡不住它把今天这句说完")
        _ck(rc5.say(_NEXT_AT) == "", "换到天没新账 -> 不硬凑")
        _ck(_state_path_for(None) is None and _state_path_for("rel") is None,
            "_state_path_for 只认绝对路径")
        _ck(isinstance(_state_path_for(str(_tmp)), Path), "_state_path_for 收绝对路径")
        _ck(sorted(os.listdir(_cwd)) == [], "CWD 被写了: %s" % sorted(os.listdir(_cwd)))
    finally:
        os.chdir(_old)

    # 7) 坏档 / 脏 cfg / 时刻夹紧 / 时钟回跳
    _bp = _tmp / "broken.json"
    _bp.write_text("{oops", encoding="utf-8")
    rc6 = Recap({"recap_enabled": True, "recap_file": True, "recap_at": "25:99"},
                state_path=_bp, rng=_random.Random(5))
    _ck(rc6.load() is False, "坏档 load 回 False 不抛")
    _ck(rc6.at_min == DEFAULT_AT and MIN_AT <= rc6.at_min <= MAX_AT, "脏 recap_at 退回默认且仍在合法区间")
    _ck(Recap({"recap_at": True}, state_path=_SP).at_min == DEFAULT_AT, "recap_at=True 也退回默认")
    _ck(Recap({"recap_at": "06:05"}, state_path=_SP).at_min == 365.0, "recap_at='06:05' -> 365 分钟")
    _ck(Recap({"recap_at": "7"}, state_path=_SP).at_min == DEFAULT_AT, "不带冒号的时刻退回默认")
    _ck(Recap({"recap_at": "99:99"}, state_path=_SP).at_min == DEFAULT_AT, "越界时刻退回默认")
    _ck(parse_hhmm("08:15") == 495.0 and parse_hhmm("bad") == DEFAULT_AT, "parse_hhmm 对外别名可用")
    rc9 = Recap({"recap_enabled": True}, state_path=_tmp / "d.json", providers=dict(box3),
                rng=_random.Random(9))
    rc9.sample(_NOON)
    rc9.sample(_NOON - 86400 * 3)
    _ck(isinstance(rc9.today.get("chat_lines"), (int, float)) and rc9.day == "2026-06-12",
        "时钟回跳: 账不炸, 日子跟着回退也不抛")
    _back = _at(2026, 6, 12, 21, 35)
    _ck(rc9.due(_at(2026, 6, 12, 0, 1)) is None, "回跳后未到时间不触发")
    _ck((rc9.due(_back) is not None) == rc9._has_data(), "回跳后按当日数据判断")
    _ck(not rc9.done_today, "查询不消耗当日额度")

    # 8) 存 -> 读 往返
    rcA = Recap({"recap_enabled": True, "recap_file": False}, state_path=_tmp / "e.json",
                providers=dict(box3), rng=_random.Random(11))
    rcA.sample(_NOON)
    _ck(rcA.save(_NOON) is True, "save 成功")
    rcB = Recap({"recap_enabled": True, "recap_file": False}, state_path=_tmp / "e.json",
                rng=_random.Random(11))
    _ck(rcB.load(_NOON) is True, "load 成功")
    _ck(rcB.today["chat_lines"] == 4 and rcB.instant["streak"] == 6, "今天的账与瞬时值都回来了")
    _ck(rcB.last_text == "" and rcB.done_today is False, "没报过的不会假装报过")
    rcA.done_today = True
    rcA.last_text = "今天这样过的：测试一句"
    rcA.save(_NOON)
    rcC2 = Recap({"recap_enabled": True}, state_path=_tmp / "e.json")
    rcC2.load(_NOON)
    _ck(rcC2.done_today is True and rcC2.last_text == "今天这样过的：测试一句",
        "播报状态与那句话一起回来了")
    rcD2 = Recap(state_path=_tmp / "never.json")
    _ck(rcD2.load() is False, "没写过档 -> load False")

    # 9) 封顶裁剪: 老账不无限膨胀
    rc10 = Recap({"recap_enabled": True, "recap_file": False}, state_path=_tmp / "g.json",
                 providers={"chat_lines": 1}, rng=_random.Random(12))
    # RXH@2026 v27: 逐日往回堆账, 天数真的超过 MAX_RECORDS, 裁剪才验得出来
    _oldest = _NOON - (MAX_RECORDS + 29) * 86400.0
    for k in range(MAX_RECORDS + 30):
        rc10.sample(_NOON - k * 86400.0)
    _ck(len(rc10.records) <= MAX_RECORDS, "records 封顶 %d (实得 %d)" % (MAX_RECORDS, len(rc10.records)))
    _ck("2026-06-15" in rc10.records, "较新的账留住了")
    _ck(rc10.records and min(rc10.records) > _day_str(_oldest), "最老的账被丢掉")
    rc10.sample(_NOON)
    _ck(rc10.day == _day_str(_NOON), "又滚回较新的一天")
    _ck(rc10.save(_NOON) is True and rc10.load() is True, "封顶后照样存得下读得回")

    # 10) 开关关闭: 全空转, 连文件都不许造
    _off = _tmp / "off.json"
    rcC = Recap({"recap_enabled": False, "recap_file": True, "recap_at": "00:00"},
                state_path=_off, providers=dict(box3), rng=_random.Random(10))
    _ck(rcC.sample(_NOON) == {} and rcC.due(_NIGHT) is None and rcC.say(_NIGHT) == "",
        "关了不采样不播报不开口")
    _ck(rcC.save(_NOON) is False and rcC.write_report(_NOON) is False, "关了不落盘")
    _ck(rcC.add("chat_lines", 1, _NOON) is False and rcC.errors == 0, "add 也憋着, 且不算异常")
    _ck(not _off.exists(), "关了连文件都没造")
    _ck(isinstance(rcC.week_lines(_NIGHT), list), "关了 week_lines 也只是句话, 不抛")
    rcC.configure({"recap_enabled": True, "recap_file": False, "recap_at": "07:30"})
    _ck(rcC.at_min == 450.0 and rcC.sample(_NOON) != {}, "configure 立刻改生效")

    # 11) provider 抛异常 / 非 callable / 脏 providers / reset / 工具函数
    hits = [0]
    def _boom():
        hits[0] += 1
        raise RuntimeError("provider 炸了")
    rcE = Recap({"recap_enabled": True}, state_path=_tmp / "f.json",
                providers={"chat_lines": _boom, "tokens": 5, "inter": None,
                           "feed": "nan", "news": lambda: 3}, rng=_random.Random(13))
    rcE.sample(_NOON)
    _ck(hits[0] == 1 and rcE.errors >= 1, "provider 抛异常被吃掉并记账(errors=%d)" % rcE.errors)
    _ck(rcE.today["news"] == 3 and rcE.today["tokens"] == 5, "回调与直接给数值都认")
    _ck(rcE.today.get("inter") is None and rcE.instant.get("feed") is None, "脏值不进账")
    rcE.set_providers("nonsense")
    _ck(rcE.providers == {}, "非 dict 的 providers 清成空表")
    rcE.set_providers(None)
    _ck(rcE.providers == {}, "None 同样清成空表")
    rcF = Recap({"recap_enabled": True}, state_path=_SP, rng=_random.Random(14))
    rcF.add("chat_lines", 2, _NOON)
    _ck(rcF.say(_NOON) == "", "没到点 say 不开口")
    rcF.add("streak", 5, _NOON)
    _ck(rcF.done_today is False and isinstance(rcF.reset(_NOON), str) and rcF.today["chat_lines"] is None,
        "reset 清掉今天的账")
    _ck(rcF.last_text == "", "reset 顺手清掉 last_text")
    week = rcF.week_lines(_NOON)
    _ck(isinstance(week, list) and week and all(isinstance(s, str) for s in week),
        "week_lines 回非空字符串列表(%d 行)" % len(week))
    _ck(_clip("x" * 200, 90).endswith("…") and len(_clip("x" * 200, 90)) == 90, "_clip 截断加省略号")
    _ck(_clip(None) == "None", "_clip 吃脏类型不抛")
    _ck(_fmt_num(12345).endswith("万") and _fmt_num(None) == "0" and _fmt_num(3.0) == "3"
        and _fmt_num(2.5) == "2.5", "_fmt_num 四个分支都对")
    _ck(_as_num(float("nan")) is None and _as_num(float("inf")) is None and _as_num(True) is None
        and _as_num("42") == 42.0 and _as_num(-3) == -3.0, "_as_num 脏值防线")
    _ck(_day_str(_NOON) == "2026-06-15" and _minutes_of_day(_AT) == 21 * 60 + 35, "墙钟换算对得上")
    _ck(LABELS and set(LABELS) >= set(FIELDS), "LABELS 覆盖全部字段")
    _ck(RECAP_SOUND in SFX_EVENT_NAMES, "播报音效名合法")
    _ck(_truthy("", True) is True and _truthy("关", True) is False and _truthy("1", False) is True,
        "cfg 开关读法与 reminders 同一套口径")

    print("-" * 46)
    if _fails:
        print("RECAP-SELFTEST-FAIL x%d: %s" % (len(_fails), "; ".join(_fails)))
        raise SystemExit(1)
    print("RECAP-SELFTEST-OK  RXH@2026 v27 recap 自检 %d 项全过" % _npass)

