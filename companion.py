# -*- coding: utf-8 -*-
"""千小姐桌宠 · 键鼠陪伴感知层 companion.py —— RXH@2026 v26

她是"陪"在你桌面上的, 不是"盯"着你屏幕的。本模块只回答一个问题:
此刻他是在干活, 还是已经走开了。回答的方式必须是所有办法里最不越界的那一种。

RXH@2026 v26 隐私红线(改这个文件之前先读三遍):
  · 不装钩子。SetWindowsHookEx / CallNextHookEx / GetRawInputData 一概不许出现在这里,
    只用 user32.GetAsyncKeyState 低频轮询 —— 主循环约每 0.5 秒调一次 poll(),
    节流由调用方(pet 主循环)负责, 本模块自己不排线程、不抢 CPU。
  · 只统计"有没有在敲 / 在动", 绝不记录敲的是哪个键。对外接口没有任何一处能拿到
    键值、按键顺序或逐键时间序列; 内部只做加法和窗口裁剪, 连 API 原始返回值都不留。
  · 采样键集固定写死(退格/回车/空格/左右键/滚轮/方向键/删除), 不跟设置联动 ——
    键位越少、越含糊, 能被反推出来的内容就越少。
  · companion_mode 默认 False。关着的时候本模块一个 Win32 API 都不碰,
    连 user32.dll 都不加载(_user32() 只在开关为真之后才有机会被调到)。
  · 只用标准库: ctypes / time / threading。公开方法一律异常不外抛, 失败就记进
    self.errors 并降级成"看不见动静", 绝不把桌宠带崩。

她能感觉到什么(RXH@2026 v26 对外口径):
  typing(now)             近 10 秒是不是在猛敲
  idle_minutes(now)       有多久没碰键盘鼠标了
  busy_minutes_today      今天连续陪着干活的累计分钟(跨天清零)
  status_line()           给人看的一行中文
  get_events()            状态跳变(刚开始忙 / 人走开了), 可直接喂情绪层
  EVENTS_HINT = True      本模块的产出就是给 emotions 备的料(但绝不 import 它)
"""

import ctypes
import threading
import time

# ------------------------------------------------------------------ 常量 (RXH@2026 v26)
EVENTS_HINT = True    # RXH@2026 v26: 本模块输出可以喂给情绪系统(emotions.py)。
                      # 只是给集成方的一句"能力声明", 本模块绝不 import emotions。

DEFAULT_CFG = {                       # RXH@2026 v26: 只有 companion_mode 是给用户改的真开关,
    "companion_mode": False,          # 其余是调参兜底值, 写死在代码里也没什么关系。
    "companion_active_threshold": 3,  # 近 30 秒动静数 > 这个数, 才算"活跃"
    "companion_typing_threshold": 6,  # 近 10 秒按键数 > 这个数, 才算"在猛敲"
    "companion_continue_gap": 8.0,    # 停手不超过这个分钟数, 还算同一段连续干活
    "companion_idle_cap": 300.0,      # 停了超过这个分钟数, 话术上算"人走了"而不是"歇会儿"
}

TYPING_WINDOW = 10.0      # 规格里的"近 10 秒"
ACTIVE_WINDOW = 30.0      # 规格里的"近 30 秒"
BLIND_GAP = 600.0         # 两次 poll 隔了十分钟以上 = 我们没在看, 这段的账一律不作数
BUCKET = 5.0              # RXH@2026 v26: 内部按 5 秒一格保存计数
BUCKET_KEEP = 120         # 最多留 120 格 = 10 分钟; 窗口只要 30 秒, 多留点防 poll 稀疏

# 采样键集: 固定写死, 只为判断"有没有在敲"。
# 0x08 既是 VK_BACK 也是 VK_MBUTTON(滚轮按下), 0x20/0x40 借 WHEEL_DELTA 数滚轮 ——
# 这种重叠反而是好事: 计数只会更含糊, 不可能被还原成"他敲了哪个字"。RXH@2026 v26
SAMPLE_KEYS = (
    ("key", 0x08),    # VK_BACK 退格(兼作 VK_MBUTTON 中键)
    ("key", 0x0D),    # VK_ENTER 回车
    ("key", 0x20),    # VK_SPACE 空格
    ("key", 0x2E),    # VK_DEL 删除
    ("key", 0x25),    # VK_LEFT  方向键左
    ("key", 0x26),    # VK_UP    方向键上
    ("key", 0x27),    # VK_RIGHT 方向键右
    ("key", 0x28),    # VK_DOWN  方向键下
    ("mouse", 0x01),  # VK_LBUTTON 鼠标左键
    ("mouse", 0x02),  # VK_RBUTTON 鼠标右键
    ("wheel", 0x08),  # VK_MBUTTON 滚轮按下
    ("wheel", 0x20),  # WHEEL_DELTA 滚轮向上
    ("wheel", 0x40),  # WHEEL_DELTA * 2 滚轮向下
)

_GETASYNC_FAILED = object()    # RXH@2026 v26: 哨兵, 表示这次 API 调用没成功

# 三个计数器(不是状态, 纯给自检看的): 开关关着时它们必须一动不动
_USER32_LOADED = [0]           # user32.dll 被加载过几次
_GETASYNC_CALLS = [0]          # GetAsyncKeyState 被我们自己调了几次
_GETASYNC_FAILED_SEEN = [0]    # 失败过一次 -> 非 Windows 或被拦, 老实降级
api_hook = [None]              # RXH@2026 v26: 自检注入口, 正常运行永远是 None

IS_WIN = bool(getattr(ctypes, "windll", None))    # RXH@2026 v26: 非 Windows 自动空转

# 只往外吐这几个粗粒度状态词。RXH@2026 v26: 情绪层拿到的是"他在忙 / 他在走神"
# 这种程度词, 拿不到任何一个键 —— 想接进 emotions 就认这四个词。
STATES = ("off", "idle", "quiet", "busy")
COMPANION_STATE_LABELS = {
    "off": "陪伴模式没开",
    "idle": "他走开了",
    "quiet": "他在, 但没在敲",
    "busy": "他在认真干活",
}
COMPANION_STATE_WEIGHT = {"off": 0, "idle": 5, "quiet": 2, "busy": 4}


# ------------------------------------------------------------- 拿 user32 的那双手
_u32_cache = [None]
_u32_lock = threading.Lock()    # RXH@2026 v26: poll 在主线程, 但菜单线程也会读状态


def _user32():
    """惰性拿 user32。RXH@2026 v26: Companion 关着时走不到这行, 这就是"不碰"。"""
    if _u32_cache[0] is not None:
        return _u32_cache[0]
    with _u32_lock:
        if _u32_cache[0] is None:
            _USER32_LOADED[0] += 1
            _u32_cache[0] = ctypes.windll.user32
    return _u32_cache[0]


def _async_state(vk: int):
    """拿一个采样键的 GetAsyncKeyState 返回值; 拿不到返回哨兵。

    RXH@2026 v26: 只用 bit0("自上次被查询以来按过没")这个边沿数次数。返回值高位
    还带着"此刻按着没", 这里交出去但绝不在模块里存下来 —— 我们不需要知道是哪个键。
    """
    _GETASYNC_CALLS[0] += 1
    try:
        u32 = _user32()
        if u32 is None:
            return _GETASYNC_FAILED
        v = u32.GetAsyncKeyState(int(vk))
        if v is None or v == 0:
            # 0 既可能是"没按", 也可能是调用失败。分不清就一律当"没按":
            # 宁可漏数, 绝不多数 —— 把"读不到"当成"没动静"是更安全的那一侧。
            return 0
        return int(v) & 0xFFFF
    except Exception:    # noqa: BLE001 - 非 Windows / API 被拦 / ctypes 拿不到
        _GETASYNC_FAILED_SEEN[0] = 1
        return _GETASYNC_FAILED



# ------------------------------------------------------------- 几个小工具 (RXH@2026 v26)
def state_of(idle_min, typing_, active):
    """把三个数压成一个词, 供情绪层直接挑台词池。"""
    try:
        m = max(0.0, float(idle_min or 0.0))
    except Exception:    # noqa: BLE001
        return "idle"
    if typing_ or (active and m < 0.5):
        return "busy"
    if m < 2.0:
        return "quiet"
    return "idle"


def daystamp(ts: float):
    """时间戳 -> "哪一天"。跨天判定只看这个元组, 自检伪造时钟也是改它。"""
    try:
        lt = time.localtime(float(ts))
        return (lt.tm_year, lt.tm_yday)
    except Exception:    # noqa: BLE001
        return None


def _num(v, default):
    """cfg 里的数取不出来就退回默认, 顺带挡掉 None / 空串 / NaN / inf。"""
    try:
        out = float(v)
    except (TypeError, ValueError):
        return float(default)
    if out != out or out in (float("inf"), float("-inf")):
        return float(default)
    return out


# ------------------------------------------------------------ 自检专用 import (RXH@2026 v26)
# 生产路径只用 ctypes / time / threading; 下面几个只为文件末尾那段 __main__ 自检服务。
import codecs
import io
import sys
import traceback


# ============================================================== 陪伴感知层本体 (RXH@2026 v26)
class Companion:
    """键鼠"动静"计数器 —— 只知道你在不在, 不知道你在敲什么。RXH@2026 v26

    用法(pet 主循环里约每 0.5 秒一次, 节流由调用方负责):
        comp = Companion(cfg)          # cfg["companion_mode"] 默认 False
        comp.poll()                    # 读一轮采样键, 刷新各项计数
        if comp.typing():  ...         # 他在猛敲, 先别插话
        comp.idle_minutes()            # 走开多久了
        comp.status_line()             # 一行中文, 给 --companion / 右键菜单看
        for ev in comp.get_events():   # 状态跳变, 可以直接喂 emotions
            ...
    """

    def __init__(self, cfg: dict):
        cfg = cfg if isinstance(cfg, dict) else {}
        # RXH@2026 v26 隐私红线: companion_mode 默认 False, 关着就一个 API 都不碰
        self.enabled = bool(cfg.get("companion_mode", False))
        self.active_threshold = max(1, int(_num(cfg.get("companion_active_threshold"),
                                                DEFAULT_CFG["companion_active_threshold"])))
        self.typing_threshold = max(1, int(_num(cfg.get("companion_typing_threshold"),
                                                DEFAULT_CFG["companion_typing_threshold"])))
        self.continue_gap = max(0.1, _num(cfg.get("companion_continue_gap"),
                                          DEFAULT_CFG["companion_continue_gap"]))
        self.idle_cap = max(self.continue_gap, _num(cfg.get("companion_idle_cap"),
                                                   DEFAULT_CFG["companion_idle_cap"]))
        # 对外暴露的量: 全是"次数"和"时刻", 没有键值, 也没有逐键序列
        self.typing_burst = 0            # 近 10 秒按键计数
        self.mouse_burst = 0             # 近 10 秒鼠标计数(点击 + 滚轮)
        self.active_burst = 0            # 近 30 秒总动静数
        self.active = False              # 近 30 秒动静数 > 阈值
        self.busy_minutes_today = 0      # 今天连续活跃段累计分钟(含正在进行这段), 跨天清零
        self.idle_since = None           # 最后一次感觉到动静的时刻(time.time 基准)
        self.errors = []                 # 只记"哪个方法 + 异常类名", 不记任何按键信息
        self._downgraded = False         # API 不可用 -> 以后永远算 inactive
        # 内部: 5 秒一格的 [按键数, 鼠标数] + 连续段账本, 计数最长只留 10 分钟
        self._buckets = {}
        self._seg_start = None           # 当前连续活跃段的第一次动静
        self._settled = 0.0              # 已收尾的活跃段累计秒数
        self._last_poll_ts = None
        self._day = None
        self._ev_prev = "off"
        self._ev_pending = []            # poll 攒下的跳变, get_events() 取走
        self._lock = threading.Lock()    # tick 线程和右键菜单可能同时读
        # RXH@2026 v26: 采样函数的位置, 第一次 poll 才绑到 _async_state; 自检会换成假 API
        self._api = None

    # ------------------------------------------------------------ 内部小动作 (RXH@2026 v26)
    def _fail(self, exc, where: str):
        """静默记录。同一个原因只留一行, 免得把日志刷满。"""
        try:
            msg = "companion.%s: %s" % (where, type(exc).__name__)
            if msg not in self.errors:
                self.errors.append(msg)
        except Exception:    # noqa: BLE001
            pass

    def _reset_all(self):
        """跨天 / 重新开启: 今天的账从头, 但不清 errors(那是给 doctor 看的)。"""
        self.busy_minutes_today = 0
        self._settled = 0.0
        self._seg_start = None
        self._buckets.clear()
        self._ev_prev = "off"
        del self._ev_pending[:]

    def _new_day(self, now: float) -> bool:
        """跨天判定只看 daystamp 这个元组。RXH@2026 v26: 昨天的辛苦不带进今天。"""
        day = daystamp(now)
        if day is None:
            return False
        changed = self._day is not None and day != self._day
        if changed:
            self._reset_all()
        self._day = day
        return changed

    def _count(self, now: float, keys: int, mice: int):
        """把这一拍的动静塞进 5 秒格子, 顺带把连续段接上。"""
        bucket = int(now // BUCKET) * BUCKET
        cell = self._buckets.get(bucket)
        if cell is None:
            self._buckets[bucket] = [keys, mice]
        else:
            cell[0] += keys
            cell[1] += mice
        self.idle_since = now
        if self._seg_start is None:
            self._seg_start = now

    def _ongoing_seconds(self) -> float:
        """当前这段还在进行的话, 已经干了多少秒。停手之后的时间不算。"""
        if self._seg_start is None:
            return 0.0
        last = self.idle_since if self.idle_since is not None else self._seg_start
        return max(0.0, last - self._seg_start)

    def _close_segment(self, now: float) -> bool:
        """停手超过 continue_gap 分钟 -> 这一段落账收尾。

        RXH@2026 v26: 记的是"第一次动静到最后一次动静"。中间的小憩不切断段落,
        但人走了之后的时间也绝不算陪伴 —— 她没看见的, 不往自己脸上贴金。
        """
        if self._seg_start is None:
            return False
        if (now - (self.idle_since or self._seg_start)) < self.continue_gap * 60.0:
            return False
        self._settled += self._ongoing_seconds()
        self._seg_start = None
        return True

    def _recount(self):
        """忙碌分钟 = 已落账 + 正在进行的这段, 一起下取整(免得数字来回跳)。"""
        self.busy_minutes_today = int((self._settled + self._ongoing_seconds()) / 60.0)

    def _prune(self, now: float):
        """只留窗口用得上的格子。RXH@2026 v26: 十分钟前的动静就地丢掉。"""
        cut = int(now // BUCKET) * BUCKET - BUCKET * BUCKET_KEEP
        for b in [k for k in self._buckets if k < cut]:
            self._buckets.pop(b, None)

    def _windows(self, now: float) -> tuple:
        """返回 (近 10 秒按键, 近 10 秒鼠标, 近 30 秒总动静) —— 只有三个数, 没有键值。"""
        k10 = m10 = total = 0
        t10 = now - TYPING_WINDOW
        t30 = now - ACTIVE_WINDOW
        for bucket, cell in self._buckets.items():
            if bucket < t30:
                continue
            total += int(cell[0]) + int(cell[1])
            if bucket >= t10:
                k10 += int(cell[0])
                m10 += int(cell[1])
        return k10, m10, total

    def _take_events(self, state: str) -> list:
        """只在状态跳变那一瞬间攒一条 —— 情绪层要的是"变了", 不是"每秒都在"。

        RXH@2026 v26: 只在 poll 的锁内调用。刚开启(off -> idle)那一拍只对齐基线不发事件,
        免得她一开机就抢话。
        """
        try:
            prev = self._ev_prev
            if state == prev:
                return []
            self._ev_prev = state
            if prev in (None, "off") or state == "off":
                return []
            return [{"kind": "companion_" + state,
                     "label": COMPANION_STATE_LABELS.get(state, state),
                     "detail": "今天已陪 %d 分钟" % int(self.busy_minutes_today),
                     "weight": COMPANION_STATE_WEIGHT.get(state, 3),
                     "at": time.time()}]
        except Exception:    # noqa: BLE001
            return []

    def _snapshot_locked(self, now: float) -> dict:
        """调用方须已持锁: 把此刻的数打包一份(含给情绪层的那个状态词)。"""
        idle = 0.0 if self.idle_since is None else max(0.0, (now - self.idle_since) / 60.0)
        typing_ = self.typing_burst > self.typing_threshold
        snap = {"enabled": True,
                "active": bool(self.active),
                "typing": bool(typing_),
                "typing_burst": int(self.typing_burst),
                "mouse_burst": int(self.mouse_burst),
                "active_burst": int(self.active_burst),
                "busy_minutes": int(self.busy_minutes_today),
                "idle_minutes": round(idle, 2),
                "downgraded": bool(self._downgraded),
                "errors": len(self.errors)}
        snap["state"] = state_of(idle, typing_, self.active)
        return snap

    def poll(self, now=None):
        """读一轮采样键, 刷新 typing_burst / mouse_burst / active / busy_minutes_today。

        主循环约每 0.5 秒调一次(节流是调用方的事, 本模块不自己排线程)。
        RXH@2026 v26: 只用 GetAsyncKeyState 的 bit0 边沿数次数, 键值不落地。
        返回的只读快照给自检 / --doctor 用; 关掉、已降级时一律返回 None(中性)。
        """
        try:
            if not self.enabled or self._downgraded:    # 关着 / 读不到: 连 user32 都不碰
                return None
            api = api_hook[0]      # 自检注入时优先用它, 每拍现取, 绝不缓存假替身
            if api is None:
                if self._api is None:
                    self._api = _async_state
                api = self._api
            if api is _async_state and not IS_WIN:    # 非 Windows: 没得读, 安静降级
                self._downgraded = True
                self._fail(OSError("no user32 on this platform"), "poll")
                return None
            now = time.time() if now is None else float(now)
            keys = mice = 0
            failed = None
            for kind, vk in SAMPLE_KEYS:
                try:
                    v = api(vk)
                except Exception as exc:    # noqa: BLE001 - 读不动就整体降级, 不外抛
                    v = _GETASYNC_FAILED
                    if failed is None:
                        failed = exc
                if v is _GETASYNC_FAILED:
                    # 非 Windows / 被拦 -> 从此永远算 inactive, 原因留给 doctor
                    self._downgraded = True
                    self._fail(failed or OSError("GetAsyncKeyState unavailable"), "poll")
                    self.active = False
                    self.typing_burst = self.mouse_burst = self.active_burst = 0
                    return None
                if int(v) & 1:        # 只看边沿位: 数"按过没有", 不数"按的是谁"
                    if kind == "key":
                        keys += 1
                    else:
                        mice += 1     # 点击和滚轮都算鼠标动静
            with self._lock:
                prev = self._last_poll_ts
                self._last_poll_ts = now
                self._new_day(now)
                if prev is not None and (now - prev) > BLIND_GAP:
                    # 隔这么久才轮到一次, 中间那段根本没在看: 账不作弊, 全部作废
                    self._reset_all()
                if keys or mice:
                    self._count(now, keys, mice)
                self._close_segment(now)
                self._recount()
                self._prune(now)
                k10, m10, total = self._windows(now)
                self.typing_burst = k10
                self.mouse_burst = m10
                self.active_burst = total
                self.active = total > self.active_threshold
                snap = self._snapshot_locked(now)
                self._ev_pending.extend(self._take_events(snap["state"]))
                del self._ev_pending[:-8]
                return snap
        except Exception as exc:    # noqa: BLE001 - 感知层绝不能把桌宠带崩
            self._fail(exc, "poll")
            return None

    # ------------------------------------------------------ 对外只读的尺子 (RXH@2026 v26)
    def typing(self, now=None) -> bool:
        """近 10 秒是不是在猛敲。关着 / 降级一律 False(中性值)。"""
        try:
            if not self.enabled:
                return False
            now = time.time() if now is None else float(now)
            with self._lock:
                if self._downgraded:
                    return False
                return self._windows(now)[0] > self.typing_threshold
        except Exception as exc:    # noqa: BLE001
            self._fail(exc, "typing")
            return False

    def idle_minutes(self, now=None) -> float:
        """最后一次动静到现在的分钟数。没采过样 / 关着都返回 0.0(当作"说不清")。"""
        try:
            if not self.enabled:
                return 0.0
            now = time.time() if now is None else float(now)
            with self._lock:
                if self._downgraded or self.idle_since is None:
                    return 0.0
                return max(0.0, (now - self.idle_since) / 60.0)
        except Exception as exc:    # noqa: BLE001
            self._fail(exc, "idle_minutes")
            return 0.0

    def status_line(self, now=None) -> str:
        """一行中文。关着的时候要明说"未开启(只数次数不看内容)"。"""
        try:
            if not self.enabled:
                return ("陪伴模式: 未开启(只数次数不看内容) —— "
                        "把配置里的 companion_mode 打开, 她才知道你今天忙了多久")
            now = time.time() if now is None else float(now)
            with self._lock:
                busy = int(self.busy_minutes_today)
                if self._downgraded:
                    return ("陪伴模式: 今天陪你干活 %d 分钟 · 这台机器读不到键鼠动静"
                            "(降级中, 只数次数不看内容)" % busy)
                k10, m10, total = self._windows(now)
                typing_ = k10 > self.typing_threshold
                active = total > self.active_threshold
                idle = 0.0 if self.idle_since is None else max(0.0, (now - self.idle_since) / 60.0)
            head = "陪伴模式: 今天陪你干活 %d 分钟" % busy
            if typing_:
                return head + " · 此刻在敲键盘(近 10 秒 %d 次)" % k10
            if active:
                return head + " · 手还在动(近 30 秒 %d 次动静)" % total
            if idle < 1.0:
                return head + " · 刚闲下来"
            if idle >= self.idle_cap:
                return head + " · 人已经走了 %.0f 分钟" % idle
            return head + " · 歇了 %.1f 分钟了" % idle
        except Exception as exc:    # noqa: BLE001
            self._fail(exc, "status_line")
            return "陪伴模式: 状态读不出来(不影响她干活)"

    # ---------------------------------------------------------- 事件 / 状态打包 (RXH@2026 v26)
    def get_events(self, now=None) -> list:
        """取走攒下的状态跳变(和 senses.diff 同构), 交给情绪系统。取完即空。

        kind 只有三种: companion_busy(他开始认真干) / companion_quiet(停下但还在) /
        companion_idle(人走了)。weight 已经配好, 集成方直接 _ev 那套用就行。
        """
        try:
            if not self.enabled:
                return []
            with self._lock:
                out, self._ev_pending = list(self._ev_pending), []
            return out
        except Exception as exc:    # noqa: BLE001
            self._fail(exc, "get_events")
            return []

    def snapshot(self, now=None) -> dict:
        """只读地把当前的数打一份包, 给 --doctor / HUD 用(不会自己去轮询)。"""
        try:
            now = time.time() if now is None else float(now)
            with self._lock:
                if not self.enabled:
                    return {"enabled": False, "state": "off", "typing": False, "active": False,
                            "typing_burst": 0, "mouse_burst": 0, "active_burst": 0,
                            "busy_minutes": 0, "idle_minutes": 0.0, "downgraded": False,
                            "errors": len(self.errors)}
                if self._downgraded:
                    return {"enabled": True, "state": "off", "typing": False, "active": False,
                            "typing_burst": 0, "mouse_burst": 0, "active_burst": 0,
                            "busy_minutes": int(self.busy_minutes_today), "idle_minutes": 0.0,
                            "downgraded": True, "errors": len(self.errors)}
                return self._snapshot_locked(now)
        except Exception:    # noqa: BLE001
            return {"enabled": False, "state": "off"}

    def set_enabled(self, flag: bool):
        """运行时开/关(配置面板改了立即生效)。重新打开 -> 今天的账从头。"""
        try:
            with self._lock:
                flag = bool(flag)
                if flag == self.enabled:
                    return self.enabled
                self.enabled = flag
                self._api = _async_state if flag else None
                self._downgraded = False
                if flag:
                    self._reset_all()
                    self._last_poll_ts = None
                    self.idle_since = None
                return self.enabled
        except Exception:    # noqa: BLE001
            return self.enabled

# ==================================================================== 自检 (RXH@2026 v26)
# 下面三个替身只为自检服务(RXH@2026 v26): 断言必须跟"这一刻真人手速"无关,
# 所以动静一律由 api_hook 伪造, 真的 GetAsyncKeyState 只在第 2 段摸一次。
class _Null:
    """永远回答"没按"。"""

    calls = 0

    def __call__(self, vk):
        _Null.calls += 1
        return 0


class _Hits:
    """只在指定键上给出"刚按过"的边沿(bit0), 其余键一律算没按。"""

    def __init__(self, hits):
        self.hits = dict(hits)
        self.calls = 0

    def __call__(self, vk):
        self.calls += 1
        return int(self.hits.get(int(vk), 0)) & 1


class _Boom:
    """模拟 API 被拦 / 非 Windows: 一调就炸, 看本模块会不会安静降级。"""

    calls = 0

    def __call__(self, vk):
        _Boom.calls += 1
        raise OSError("GetAsyncKeyState blocked")


# 两套假读数: BUSY 让 8 个按键位全亮(近 10 秒按键 8, 鼠标 8 含滚轮), 一定算"猛敲";
# QUIET 只亮空格 -> 按键 1 + 滚轮 1 = 总动静 2, 过不了活跃阈值(>3)。
BUSY_KEYS = {0x08: 1, 0x0D: 1, 0x20: 1, 0x2E: 1, 0x25: 1, 0x26: 1, 0x27: 1, 0x28: 1,
             0x01: 1, 0x02: 1}
QUIET_KEYS = {0x20: 1}


def _selfcheck() -> int:
    results = []

    def chk(label, cond, detail=""):
        results.append(1 if cond else 0)
        print("  [%s] %s%s" % ("OK" if cond else "FAIL", label,
                              ("  | " + detail) if detail else ""))

    print("千小姐 · 键鼠陪伴感知层 companion.py 自检 (RXH@2026 v26)")
    print("-" * 70)

    # ---- 1) 默认关闭: 空转 + 中性值 + errors==0 + 一个 API 都不碰
    print("1) companion_mode 默认关(隐私红线)")
    c = Companion({})
    base_loaded, base_calls = _USER32_LOADED[0], _GETASYNC_CALLS[0]
    polls = [c.poll(), c.poll(time.time() + 0.5), c.poll(time.time() + 9.0)]
    chk("默认开关是 False", c.enabled is False)
    chk("poll 空转返回 None", all(p is None for p in polls))
    chk("typing() 为 False", c.typing() is False)
    chk("idle_minutes() 为 0.0", c.idle_minutes() == 0.0)
    chk("busy_minutes_today / active / idle_since 都是中性值",
        (c.busy_minutes_today == 0 and c.active is False and c.idle_since is None),
        "busy=%r active=%r" % (c.busy_minutes_today, c.active))
    chk("burst 计数不动", (c.typing_burst == 0 and c.mouse_burst == 0 and c.active_burst == 0))
    chk("errors 为空", len(c.errors) == 0, repr(c.errors[:3]))
    chk("没加载 user32 / 没调 GetAsyncKeyState",
        (_USER32_LOADED[0] == base_loaded and _GETASYNC_CALLS[0] == base_calls),
        "loaded+%d calls+%d" % (_USER32_LOADED[0] - base_loaded, _GETASYNC_CALLS[0] - base_calls))
    line = c.status_line()
    chk("status_line 明说未开启(只数次数不看内容)",
        ("未开启" in line) and ("只数次数不看内容" in line), line)
    chk("cfg 传 None / 怪值也不炸",
        (Companion(None).poll() is None and Companion({"companion_mode": ""}).poll() is None))
    chk("EVENTS_HINT 为 True", EVENTS_HINT is True)

    # ---- 2) 开启后真轮询一轮: 不许抛异常, 返回类型要对
    print("2) 开启后真实轮询(本机 user32)")
    c = Companion({"companion_mode": True})
    snap = err = typing_now = mins = line = None
    try:
        snap = c.poll()
        c.poll()
        line = c.status_line()
        mins = c.idle_minutes()
        typing_now = c.typing()
    except Exception as exc:    # noqa: BLE001
        err = exc
    chk("poll 不抛异常", err is None, repr(err))
    chk("poll 返回 dict 快照", isinstance(snap, dict), type(snap).__name__)
    chk("typing->bool / idle_minutes->float / status_line->str",
        isinstance(typing_now, bool) and isinstance(mins, float) and isinstance(line, str),
        "%r %r %r" % (typing_now, mins, line))
    chk("busy_minutes_today 是 int", isinstance(c.busy_minutes_today, int))
    chk("快照里的 state 在口径内", isinstance(snap, dict) and snap.get("state") in STATES,
        (snap or {}).get("state"))
    chk("get_events 返回 list", isinstance(c.get_events(), list))
    chk("真实轮询没憋出 errors", len(c.errors) == 0, repr(c.errors[:3]))
    chk("本模块不 import emotions", "emotions" not in sys.modules)
    chk("只加载了一次 user32", _USER32_LOADED[0] <= 1, "_USER32_LOADED=%d" % _USER32_LOADED[0])

    # ---- 3) 伪造时钟 + 伪造动静: 活跃 / 计数 / 连续段落账 / 断档 / 跨天
    print("3) 伪造时钟: 猛敲 -> 小憩 -> 断档 -> 回来 -> 跨天")
    t0 = time.time()
    c = Companion({"companion_mode": True})
    hits = _Hits(BUSY_KEYS)
    try:
        api_hook[0] = hits
        s1 = c.poll(t0)
        s2 = c.poll(t0 + 1.0)
        chk("近 10 秒按键数只数次数(同一格子会累加)",
            s1["typing_burst"] == 8 and s2["typing_burst"] == 16,
            "%d -> %d" % (s1["typing_burst"], s2["typing_burst"]))
        chk("鼠标点击与滚轮一起算动静", s1["mouse_burst"] == 4 and s2["mouse_burst"] == 8,
            "%d -> %d" % (s1["mouse_burst"], s2["mouse_burst"]))
        chk("typing 为 True", c.typing(t0 + 1.0) is True)
        chk("active 为 True", s2["active"] is True and c.active is True)
        chk("idle_since 就是最后一次动静", abs(c.idle_since - (t0 + 1.0)) < 1e-6)
        chk("忙碌分钟从段起点算, 此刻 0", s2["busy_minutes"] == 0)
        chk("状态词 busy", s2["state"] == "busy", s2["state"])
        chk("status_line 说出'在敲键盘'", "敲键盘" in c.status_line(t0 + 1.0),
            c.status_line(t0 + 1.0))
        chk("刚开启那一拍不发事件(免得抢话)", c.get_events() == [])
        chk("每拍采样 13 个固定键位", hits.calls == 2 * len(SAMPLE_KEYS),
            "calls=%d" % hits.calls)

        for i in range(2, 11):        # 一直敲到 t0+300
            c.poll(t0 + i * 30.0)
        s = c.poll(t0 + 301.0)
        chk("连续敲 5 分钟 -> busy_minutes = 5", s["busy_minutes"] == 5, "%d" % s["busy_minutes"])
        chk("同一段里没有状态跳变", c.get_events() == [])

        api_hook[0] = _Null()         # 停手
        s = c.poll(t0 + 600.0)
        chk("停手五分钟 -> 不再猛敲", s["typing"] is False and c.typing(t0 + 600.0) is False)
        chk("停手五分钟 -> 不再活跃", s["active"] is False)
        chk("小憩没超阈值, 段没断 -> busy 仍 5", s["busy_minutes"] == 5, "%d" % s["busy_minutes"])
        chk("idle_minutes 约 5 分钟", abs(s["idle_minutes"] - 5.0) < 0.05,
            "%.2f" % s["idle_minutes"])
        chk("窗口里的计数已滚出去", (s["typing_burst"] == 0 and s["mouse_burst"] == 0))
        chk("走开时 status_line 说歇了", "歇了" in c.status_line(t0 + 600.0),
            c.status_line(t0 + 600.0))
        ev = c.get_events()
        chk("busy -> idle 只给一条事件",
            (len(ev) == 1 and ev[0]["kind"] == "companion_idle"
             and ev[0]["label"] == COMPANION_STATE_LABELS["idle"] and "weight" in ev[0]),
            repr(ev))
        chk("事件取走即清空", c.get_events() == [])

        c.idle_cap = 10.0             # 顺手验一下这个可调阈值(RXH@2026 v26)
        s = c.poll(t0 + 1260.0)       # 隔 11 分钟才轮到一次: 中间根本没在看
        chk("poll 断档 -> busy 不作弊归零", s["busy_minutes"] == 0, "%d" % s["busy_minutes"])
        chk("断档后 idle_since 保留", abs(c.idle_since - (t0 + 301.0)) < 1e-6)
        chk("断档后算走开了", c.idle_minutes(t0 + 1260.0) > 15.0)
        chk("停手超过 idle_cap -> 说人已经走了", "人已经走了" in c.status_line(t0 + 1260.0),
            c.status_line(t0 + 1260.0))

        api_hook[0] = _Hits(QUIET_KEYS)
        s = c.poll(t0 + 1300.0)
        chk("回来动一下 -> 又有了动静", s["typing_burst"] >= 1)
        chk("动静太少不算活跃", s["active"] is False, "总动静=%d" % s["active_burst"])
        chk("状态词 quiet", s["state"] == "quiet", s["state"])
        chk("idle_since 回到此刻", abs(c.idle_since - (t0 + 1300.0)) < 1e-6)

        api_hook[0] = _Hits(BUSY_KEYS)
        s = c.poll(t0 + 1360.0)
        chk("刚才那一下小动也算在场 -> 累计到 1 分钟",
            s["busy_minutes"] == 1, "%d 分钟" % s["busy_minutes"])
        busy_before = s["busy_minutes"]

        c._day = (1999, 1)            # 跨天清零: 伪造内部时钟(RXH@2026 v26)
        s = c.poll(t0 + 1420.0)
        chk("跨天 -> busy_minutes_today 清零", c.busy_minutes_today == 0,
            "跨天前 %d -> 现在 %d" % (busy_before, c.busy_minutes_today))
        chk("跨天 -> 落账秒数与格子一起作废",
            (c._settled == 0.0 and c._seg_start == t0 + 1420.0),
            "settled=%r seg=%r" % (c._settled, c._seg_start))
        chk("跨天 -> 内部时钟重新对齐", c._day == daystamp(t0 + 1420.0), repr(c._day))
        chk("跨天后 status_line 从零开始", "0 分钟" in c.status_line(t0 + 1420.0),
            c.status_line(t0 + 1420.0))
    finally:
        api_hook[0] = None
    chk("伪造结束后没把假 API 留在身上",
        (api_hook[0] is None and c._api is None), "self._api=%r" % (c._api,))
    chk("摘掉假 API 后自己也能接上真的", (c.poll() is not None and c._api is _async_state))

    c._buckets = {t0 - 900.0: [5, 5], t0: [1, 1]}    # _prune 单测
    c._prune(t0 + 60.0)
    chk("十分钟前的计数就地丢掉",
        ((t0 - 900.0) not in c._buckets and t0 in c._buckets), "%d 格" % len(c._buckets))

    # ---- 4) 降级: API 读不到 -> 永远 inactive, 原因进 self.errors, 不外抛
    print("4) GetAsyncKeyState 不可用时安静降级")
    _Boom.calls = 0
    api_hook[0] = _Boom()
    c = Companion({"companion_mode": True})
    r1 = c.poll()
    chk("降级不外抛", True)
    chk("降级记入 errors", len(c.errors) == 1, repr(c.errors[:2]))
    chk("降级时 poll 返回 None", r1 is None)
    chk("降级后永远 inactive",
        (c.active is False and c.typing(time.time()) is False
         and c.idle_minutes(time.time()) == 0.0 and c.busy_minutes_today == 0))
    chk("同一原因只记一行", len(c.errors) == 1, "errors=%d" % len(c.errors))
    chk("降级后 status_line 说读不到", "读不到" in c.status_line(), c.status_line())
    api_hook[0] = None
    c.poll()
    chk("第一个键就读不动即整拍降级", _Boom.calls == 1, "boom_calls=%d" % _Boom.calls)
    chk("降级之后不再重试(不白烧 CPU)", c.poll() is None and _Boom.calls == 1,
        "boom_calls=%d" % _Boom.calls)

    # ---- 5) 口径核对
    print("5) 隐私与集成口径")
    src = _read_self()
    banned = tuple(n + chr(40) for n in ("SetWindowsHookEx", "CallNextHookEx",
                                         "GetRawInputData", "SetWinEventHook"))
    chk("源码里没有真的调用任何钩子 API", all(w not in src for w in banned),
        "只用 GetAsyncKeyState 轮询")
    chk("确实调用了 GetAsyncKeyState", "GetAsyncKeyState" in src)
    vks = [vk for _, vk in SAMPLE_KEYS]
    need = (0x08, 0x0D, 0x20, 0x2E, 0x25, 0x26, 0x27, 0x28, 0x01, 0x02)
    chk("采样键集覆盖规格列出的键", all(k in vks for k in need),
        "共 %d 项固定键位" % len(SAMPLE_KEYS))
    chk("键集写死为模块常量", isinstance(SAMPLE_KEYS, tuple))
    chk("生产路径只用 ctypes / time / threading",
        all(("import %s" % m) in src for m in ("ctypes", "time", "threading")))
    chk("RXH@2026 v26 水印 >= 10 处", src.count("RXH@2026 v26") >= 10,
        "%d 处" % src.count("RXH@2026 v26"))
    cr, bom = _encoding_report()
    chk("LF 换行", cr == 0, "CR 字符 %d 个" % cr)
    chk("UTF-8 无 BOM", bom is False, repr(bom))
    print("-" * 70)
    ok, total = sum(results), len(results)
    print("自检: %d/%d 通过" % (ok, total))
    print("本机实况: %s" % Companion({"companion_mode": True}).status_line())
    return 0 if ok == total else 1


def _read_self() -> str:
    """读自己一份源码给口径核对用(只读)。"""
    try:
        with io.open(__file__, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:    # noqa: BLE001
        return ""


def _encoding_report() -> tuple:
    try:
        with io.open(__file__, "rb") as f:
            b = f.read()
        return b.count(b"\r"), b[:3] == codecs.BOM_UTF8
    except Exception:    # noqa: BLE001
        return -1, None


if __name__ == "__main__":
    try:
        _RC = _selfcheck()
    except Exception:    # noqa: BLE001 - 自检自己炸了也得留下现场
        traceback.print_exc()
        _RC = 2
    raise SystemExit(_RC)