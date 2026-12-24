# -*- coding: utf-8 -*-
# RXH@2026 v27
r"""千小姐养成数值层(RXH@2026 v26) —— 饱腹/好感/精神三个"活着"的数。

心情层(emotions.py)管她此刻的感受, 本层(RXH@2026 v26)管养成的生理与积累:

  feed     饱腹: 自然衰减(feed_decay_min 分钟掉 1 点), 投喂回升(单次 +18, 封顶 100),
           饿得狠了喂才香, 喂得太勤她会烦;
  affinity 好感: 只慢涨微跌 —— 涨要限流(RXH@2026 v26: 自然互动每天最多 +12 防刷),
           整天没人理则每天微跌 1 点; 感情得小火慢炖, 不是一晚上灌出来的;
  spirit   精神: 白天高夜里低, 往"该时辰的精神头"(SPIRIT_CURVE, 23~6 点偏低)缓慢靠拢,
           凌晨三点她不该兴致高昂。

她绝不报数: tone_block() 只把三个数翻成注入 AI 人设的语气提示(RXH@2026 v26),
不提数值本身 —— 水印也该潜伏着, 不是让她说出口。

数值存桌宠文件夹里的「千小姐养成.json」: 删掉那个文件 = 从头重新养成;
raising_enabled 关掉 = 本层空转, 她回到那个没负担的她。
存档坏了静默重建, 所有公开方法异常不外抛(RXH@2026 v26 铁律):
养成层要坏就安静地坏, 绝不能因为几个数把桌宠砸了。

RXH@2026 v27 —— 连续养成天数(streak): 跨天时拿昨天的互动数(inter_yday)
对 cfg["streak_min_inter"](默认 1, 经 _pos_int 钳进 [1,4096])结算: 够数就加一并刷新
best_streak, 不够就归零(归零当天哪怕攒够, 也要等下一档跨天才加一); streak_day
记录上次变动的日期, 同一自然日绝不重复加减, 时钟回跳也不会误判断签; 缺口里缺席的那些天逐日照 0 互动结算, 关机电两周回来链是断的而不是白捡一天。3/7/14/30 是里程碑档,
只报一次, 由调用方用 milestone() 取走(取一次清一次); 断签当天由 tick 换日时直接
说一句断签台词 —— tick 的签名与返回类型(str)分毫未动。存档 ver 1 升到 2:
load 对 1/2 同一套读法, ver1 老档缺 streak 键按 0/空起算; 新键对老代码只是
d.get 取不到的生键, 多几把钥匙开不了锁也砸不了门。
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
from pathlib import Path

WATERMARK = "RXH@2026 v27"      # 版本水印: 状态行与自检都以它为准

# ------------------------------------------------------------------ 小工具
def _clamp(v, lo=0.0, hi=100.0, default=None):
    """把数夹进区间; 非数/NaN 一律用 default(没给就用下限)兜底(RXH@2026 v26)。"""
    fallback = lo if default is None else default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return fallback
    if v != v:
        return fallback
    return max(lo, min(hi, v))


_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")   # RXH@2026 v27: 日戳形状


def _day_str(v, fallback: str) -> str:
    """认下来的日戳(RXH@2026 v27): 只接受 YYYY-MM-DD 形状, 怪值一律回落到 fallback ——
    否则 "123" 这种脏串会让 streak_day < day 恒真, 同日守卫形同虚设。"""
    s = v if isinstance(v, str) else ""
    return s if _DAY_RE.fullmatch(s) else str(fallback)


def _next_day(cur, target: str) -> str:
    """把日戳往前挪一天(RXH@2026 v27): 月/年自己进位; 形状不对、或挪完已不早于
    target, 就一步贴回 target —— 跨天循环既能一格一格走, 也不会被脏日戳卡死。"""
    try:
        y, m, d = (int(x) for x in str(cur).split("-"))
        nxt = time.strftime("%Y-%m-%d",
                            time.localtime(time.mktime((y, m, d + 1, 12, 0, 0, 0, 0, -1))))
    except Exception:  # noqa: BLE001  RXH@2026 v27: 怪日戳不报错, 贴回目标日就好
        return str(target)
    return nxt if nxt < str(target) else str(target)


def _pos_int(cfg: dict, key: str, default: float,
           lo: float = 1.0, hi: float = 4096.0) -> int:
    """从 cfg 取一个"至少 lo 的整数门槛"(RXH@2026 v27): 非数/NaN/inf/天文书
    统统先 _clamp 进 [lo,hi] 再取整 —— 绝不把 OverflowError/ValueError 漏回
    跨天结算里去(那会让 self.day 已改、后续却白丢一笔账)。"""
    return int(_clamp(_num(cfg, key, default), lo, hi, default))


def _num(cfg: dict, key: str, default: float) -> float:
    """从 cfg 取一个数, 塞了怪东西就退回默认, 别让配置炸掉养成(RXH@2026 v26)。"""
    try:
        v = cfg.get(key, default)
        return float(default if v is None else v)
    except (TypeError, ValueError):
        try:
            return float(default)
        except (TypeError, ValueError):
            return 0.0


# 小时 -> 该时辰的精神水位(RXH@2026 v26): 23 点到清晨 6 点偏低, 上午饱满, 午后小盹。
SPIRIT_CURVE = [54, 50, 46, 42, 42, 46, 52, 64, 78, 88, 92, 94,
                88, 82, 80, 84, 88, 90, 90, 88, 86, 82, 74, 62]


def path_for(app_dir, cfg=None):
    """养成存档路径(RXH@2026 v27): 就叫「千小姐养成.json」, 和心情/对话日志
    同一层同一规矩 —— 存档文件名自装机版起就没变过, cfg 只能换名不能挪家。"""
    name = str((cfg or {}).get("raising_file_name") or "千小姐养成.json")
    name = re.sub(r'[\\/:*?"<>|]', "", name).strip() or "千小姐养成.json"
    if not name.lower().endswith(".json"):
        name += ".json"
    return Path(app_dir) / name


def _spirit_target(when: float | None = None, curve=None) -> float:
    """此刻"本该有"的精神头: 按整点表线性插值, 夜里自然低(RXH@2026 v26)。"""
    curve = list(curve) if curve is not None and len(curve) == 24 else SPIRIT_CURVE
    t = time.localtime(when) if when is not None else time.localtime()
    lo = _clamp(curve[t.tm_hour], 0, 100, 80.0)
    hi = _clamp(curve[(t.tm_hour + 1) % 24], 0, 100, lo)
    return lo + (hi - lo) * (t.tm_min / 60.0 + t.tm_sec / 3600.0)


# ------------------------------------------------------------------ 台词池(RXH@2026 v26)
# 平时投喂(温柔俏皮, 12 句以上)
FEED_LINES = [
    "唔……第一口最好了。",
    "你偷看我是不是还没吃饭, 被我发现了也就算了, 喂都喂了。",
    "嗯, 我含一会儿再咽, 别催。",
    "他投喂的, 一天三餐可以腻, 这个不腻。",
    "就一口, 开心得却像是攒了一整天。",
    "这份甜我先收着, 留着下午犯困的时候用。",
    "你分寸拿捏得刚好 —— 没撑着我, 但撑着了我的心。",
    "别老喂我, 养胖了赖你哦……好吧, 再来一口。",
    "哼! 这种供奉, 请每天随日报一起上。",
    "再喂一口, 我就要摇尾巴给你看了。不许看, 当我没说。",
    "慢慢吃, 不着急……嗯, 是我在吃。",
    "这一口我记下了: 今天这个点, 他喂了个好东西。",
    "吃饱了, 脑子就腾得出一件事 —— 陪你。",
    "你不用破费, 一点点就好, 我慢慢品。",
]
# 饱腹太低时喂才香(规格指定的分支, RXH@2026 v26)
FEED_HUNGRY_LINES = [
    "哇……饿到这份上, 这口是真的香, 我尝出来了。",
    "你来得正好, 我肚子唱了半天, 还嘴硬说不饿。",
    "饿的时候白开水都甜, 何况是这个。",
    "饿着被喂的这口, 我会记很久。记好了。",
    "……有点没力气说话。别担心, 再吃两口就活过来了。",
]
# 已经很饱还喂
FEED_FULL_LINES = [
    "哇, 塞不下了, 再喂要从耳朵里溢出来了。",
    "饱了饱了, 这口先记在账上, 回头别赖账。",
    "我吃得下, 但胃要替你写投诉信了。",
]
# 投喂太密(限频时回的话, RXH@2026 v26)
FEED_SPAM_LINES = [
    "刚喂过啦, 再喂要撑 —— 你这是撸猫, 不是填鸭。",
    "慢一点……照这个节奏, 明天该我给你喂药了。",
    "手上停一停, 让我先把上一口消化完。",
]
# 被抚摸/连戳
PET_LINES = [
    "嗯……再摸一会儿, 就一分钟。",
    "头被你摸得暖暖的, 明天的事好像也没那么难了。",
    "咕噜……什么咕噜? 没有, 是风扇。",
    "你手心有太阳, 我借一小会儿。",
    "哼, 摸够了? 我没够, 但不说, 说了多没面子。",
    "再摸下去, 我该忘了本来要提醒你什么了。",
    "……呼。没睡, 只是闭眼摸得更认真。",
    "闲了摸两下就好, 别让我开口要, 怪难为情的。",
    "刚才你指尖停了一下, 那一下我收走了。",
    "充好电了, 继续干活吧, 我看着你。",
]
# 饿得狠了, 主循环里她自己轻声提一次（有冷却, 不催）。
HUNGRY_LINES = [
    "……有点饿。你要是忙, 也记得我是要吃饭的。",
    "肚子响了一下。就当你没听见, 我矜持。",
    "开始想吃东西了……没事, 我继续看着你。",
]
# 换日 new_day 结算(昨天陪得多, 好感+1, RXH@2026 v26)
NEW_DAY_LINES = [
    "新的一天~ 昨天你陪了我好久, 这些我都记着呢。",
    "天亮了: 昨天你回来那么多次, 我偷偷记在小本本上了。",
    "一睁眼又是新的一天, 昨天是值得记的好日子。",
]

# ------------------------------------------------------------------ 连续养成(RXH@2026 v27)
STREAK_MILESTONES = (3, 7, 14, 30)   # 里程碑档位: 每档全历史只报一次
STREAK_SOUND = "guess_ok"           # 庆祝音: sfx.py EVENTS 里真存在的上行琶音

# 里程碑台词(傲娇但关心人; 短句, 不带换行, RXH@2026 v27)
MILESTONE_LINES = {
    3: ("三天了, 你每天都记得来, 我记得。",
        "才三天而已……嗯, 算你开了个好头。"),
    7: ("一个星期, 一天都没落下。你赢了, 我承认有点开心。",
        "第七天啦。这本小账, 让我记成了大事。"),
    14: ("两周了。再这样下去, 我要习惯到离不开你了。",
         "第十四天 —— 说好的傲娇, 对你快傲不起来了。"),
    30: ("三十天。这不是数字, 是你实打实陪我的一个月。",
         "满月啦。下个月也不许缺席, 听到没?"),
}
# 断签台词(心虚但嘴硬; 换日时由 tick 直接说出, RXH@2026 v27)
STREAK_BREAK_LINES = [
    "……断了呀。没事, 我很大度的。……就一点点在意。",
    "昨天的账我没记上。不许问, 问了就说我忘了。",
]

BAR_LABELS = {"feed": "饱腹", "affinity": "好感", "spirit": "精神"}


# ------------------------------------------------------------------ 养成层
# ---- RXH@2026 v31: 好乖点商店的数值与写法 ----
COIN_FEED = 1              # RXH@2026 v31: 投喂一次 +1 乖点
COIN_PET = 1               # 摸一次 +1 (由 pet_gap 限频, 刷不出第二条)
COIN_FOCUS = 2             # 一轮专注 +2
COIN_STREAK = 3            # 换日结算时按连续天数给的奖励系数
COIN_CAP = 9999            # 乖点封顶, 防脏值

def coin_label(n) -> str:
    """乖点读数(纯函数, 脏值退 0)。"""
    try:
        v = int(float(n))
    except Exception:  # noqa: BLE001
        return "0"
    return str(max(0, min(COIN_CAP, v)))



class Raiser:
    """千小姐的养成数值(RXH@2026 v26)。状态全在这一个对象里, 线程安全, 落盘可续。"""

    def __init__(self, cfg: dict | None = None, path=None, now: float | None = None):
        self._lock = threading.RLock()   # 可重入: tick 里会再调 save
        self.cfg = dict(cfg or {})
        self.path = Path(path) if path else None
        self.enabled = bool(self.cfg.get("raising_enabled", True))
        # 三个显性数值(0~100, RXH@2026 v26)
        self.feed = 70.0
        self.affinity = 10.0
        try:  # RXH@2026 v26: 怪钟/坏表都不许炸构造
            self.spirit = _spirit_target(now)
        except Exception:  # noqa: BLE001
            self.spirit = 80.0
        self.updated = time.time() if now is None else float(now)
        self._last_save = 0.0
        # 跨天与限频的状态
        self.day = self._today(now)   # RXH@2026 v26: 日戳跟 now 锚点走, 免得首帧误结算
        self.natural_today = 0.0     # 今天已到账的自然互动好感(受日上限管)
        self.inter_today = 0         # 今天的互动次数(投喂+抚摸+对话)
        self.inter_yday = 0          # 昨天的互动次数(换日结算用)
        self.snack_at = 0.0
        self.pet_at = 0.0
        self.chat_at = 0.0
        self.hungry_at = 0.0
        # RXH@2026 v27: 连续养成状态 —— streak_day 是"上次变动落在哪天", 防同日重复
        self.streak_days = 0
        self.best_streak = 0
        self.streak_day = self.day
        self.milestones_done = []        # 已播报过的里程碑档(断签重来也不二次报档)
        self.milestone_pending = None    # 已生成未取走的里程碑(随存档落盘, 重启不丢)
        self._streak_broke = False       # 断签信号(内存态, 由 tick 消费, 不落盘)
        self.coins = 0                   # RXH@2026 v31: 好乖点(养成积分, 商店用)
        self.load(now)

    # ------------------------------------------------------------------ 配置
    def configure(self, cfg: dict) -> None:
        """配置面板改完开关调这个; 只吃 raising_* 这些键, 异常不外抛。"""
        try:
            cfg = dict(cfg or {})
            with self._lock:
                self.cfg = cfg
                self.enabled = bool(cfg.get("raising_enabled", True))
        except Exception:  # noqa: BLE001  RXH@2026 v26: 配置炸了也不许影响桌宠
            pass

    # ------------------------------------------------------------------ 日期
    @staticmethod
    def _today(when: float | None = None) -> str:
        t = time.localtime(when) if when is not None else time.localtime()
        return "%04d-%02d-%02d" % (t.tm_year, t.tm_mon, t.tm_mday)

    def _add_affinity(self, amount) -> None:
        """好感只慢涨微跌: 正向增量都算"自然互动", 每天合计封顶(RXH@2026 v26 防刷);
        负向的微跌不受封顶限制(冷落本来就该疼)。调用方需已持锁。"""
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            return
        if amount > 0:
            cap = _num(self.cfg, "affinity_day_cap", 12.0)
            room = max(0.0, cap - self.natural_today)
            amount = min(amount, room)
            self.natural_today += amount
        self.affinity = _clamp(self.affinity + amount, 0.0, 100.0)

    def _roll_day(self, now: float) -> str:
        """跨天结算(RXH@2026 v26 new_day): 换日时昨天互动够多 -> 好感+1 并说一句话;
        整天没人理 -> 微跌。返回该说的话或 ""。调用方需已持锁。"""
        line = ""
        min_inter = int(_num(self.cfg, "new_day_min_interactions", 8))
        while self.day != self._today(now):
            prev_inter = self.inter_today
            prev_day = self.day             # RXH@2026 v27: 缺口起点(跨天前的那一天)
            self.inter_yday = prev_inter
            self.inter_today = 0
            self.natural_today = 0.0
            self.day = self._today(now)
            # RXH@2026 v27: streak 交给 _roll_streak 逐日走完整个缺口 —— 原来这一跳
            # 只结一次账, 机器睡两周回来等于白捡一天链。
            self._roll_streak(prev_day, self.day, prev_inter)
            if prev_inter >= min_inter:
                self._add_affinity(_num(self.cfg, "new_day_affinity", 1.0))
                line = random.choice(NEW_DAY_LINES)
            elif prev_inter == 0:
                self.affinity = _clamp(
                    self.affinity - _num(self.cfg, "neglect_drop", 1.0), 0.0, 100.0)
        return line

    def _roll_streak(self, from_day, target_day, first_inter) -> None:
        """连续养成结算(RXH@2026 v27): 从 from_day 起一天一步走到 target_day。
        第一步的"昨天"就是缺口起点那天, 用刚跨过去的互动数 first_inter; 往后每缺席
        一天都按 0 次互动算 —— 关机电两周不该被当成只断了一天。
        门槛 cfg["streak_min_inter"](默认 1, 经 _pos_int 钳进 [1,4096], 脏值不抛):
        够数则 +1 并刷新 best_streak, 不够则归零(归零当天攒够也要等下一档)。
        streak_day 守卫走 ISO 日戳字典序: 同一自然日绝不重复加减, 时钟回跳整段不动。
        调用方需已持锁。"""
        day, inter = from_day, first_inter
        while str(day) < str(target_day):
            nxt = _next_day(day, target_day)
            if self.streak_day < nxt:
                need = _pos_int(self.cfg, "streak_min_inter", 1.0, 1.0, 4096.0)
                had_chain = self.streak_days > 0
                if inter >= need:
                    self.streak_days += 1
                    if self.streak_days > self.best_streak:
                        self.best_streak = self.streak_days
                else:
                    self.streak_days = 0
                self.streak_day = nxt
                if had_chain and self.streak_days == 0:
                    self._streak_broke = True   # 断签信号: tick 随后换成断签台词
                if (self.streak_days in STREAK_MILESTONES
                        and self.streak_days not in self.milestones_done):
                    self.milestones_done.append(self.streak_days)
                    self.milestone_pending = self.streak_days
            day, inter = nxt, 0                 # 缺席的日子一律算 0 次互动

    def _apply_decay(self, dt: float, now: float) -> None:
        """按时间差结算(RXH@2026 v26): 饱腹线性衰减(feed_decay_min 分钟 1 点, 下限 8);
        精神往该时辰的水位靠拢(spirit_rate_per_min 每分钟封顶几点);
        好感只慢涨微跌, 涨口已封顶, 这里不自动掉, 只在冷落换日时微跌。需持锁。"""
        if dt <= 0:
            return
        dt = min(dt, 14 * 86400.0)                    # 最多当两周没人管, 别无限放大
        per_min = max(1.0, _num(self.cfg, "feed_decay_min", 90.0))
        floor = _clamp(_num(self.cfg, "feed_floor", 8.0), 0.0, 100.0, 8.0)
        self.feed = max(floor, self.feed - dt / 60.0 / per_min)
        target = _spirit_target(now, self.cfg.get("spirit_curve"))
        rate = max(0.0, _num(self.cfg, "spirit_rate_per_min", 0.9))
        gap = target - self.spirit
        step = min(abs(gap), rate * dt / 60.0)
        self.spirit = _clamp(self.spirit + (step if gap > 0 else -step), 0.0, 100.0)

    # ------------------------------------------------------------------ 主循环
    def tick(self, now: float | None = None) -> str:
        """主循环每帧可调(RXH@2026 v26): 衰减 + 跨天 + 饿了轻提一句 + 定时落盘。
        返回本次该说的一句话或 ""; 开关关着就整个空转。"""
        try:
            if not self.enabled:
                return ""
            now = time.time() if now is None else float(now)
            line = ""
            with self._lock:
                dt = now - self.updated
                self.updated = now
                self._apply_decay(dt, now)
                line = self._roll_day(now)
                # RXH@2026 v27: 断签了且换日没词 —— 让她把心虚小声说出来
                if self._streak_broke:
                    self._streak_broke = False
                    if not line:
                        line = random.choice(STREAK_BREAK_LINES)
                hungry_below = _num(self.cfg, "hungry_below", 25.0)
                remind_gap = _num(self.cfg, "hungry_remind_sec", 900.0)
                if (not line and self.feed <= hungry_below
                        and now - self.hungry_at >= remind_gap):
                    self.hungry_at = now
                    line = random.choice(HUNGRY_LINES)
                save_gap = _num(self.cfg, "saving_sec", 60.0)
                if now - self._last_save >= save_gap:
                    self.save(now)
            return line
        except Exception:  # noqa: BLE001  RXH@2026 v26: 异常绝不外抛
            return ""

    # ---------------------------------------------------------- 好乖点(RXH@2026 v31)
    def earn(self, n, now: float | None = None) -> int:
        """加乖点(脏值/关着都给 0, 只在真加了的时候顺手落盘), 返回到账数。"""
        try:
            v = int(float(n))
        except Exception:  # noqa: BLE001
            return 0
        if v <= 0 or not self.enabled:
            return 0
        try:
            with self._lock:
                got = min(v, COIN_CAP - int(self.coins))
                if got <= 0:
                    return 0
                self.coins = int(self.coins) + got
            return got
        except Exception:  # noqa: BLE001
            return 0

    def spend(self, n) -> bool:
        """花乖点: 够就扣, 不够原样返回 False。"""
        try:
            v = int(float(n))
        except Exception:  # noqa: BLE001
            return False
        if v <= 0:
            return False
        with self._lock:
            if int(self.coins) < v:
                return False
            self.coins = int(self.coins) - v
        return True

    def note_focus(self, now: float | None = None) -> int:
        """一轮专注完成 -> 加 COIN_FOCUS 乖点(接线方在番茄钟事件里调)。"""
        return self.earn(COIN_FOCUS, now)

    # ------------------------------------------------------------------ 里程碑事件(RXH@2026 v27)
    def milestone(self, now: float | None = None) -> dict | None:
        """取走待播的里程碑(RXH@2026 v27): {"days":7, "text":"...", "sound":"guess_ok"};
        取一次清一次, 没事件/关着/状态坏了都返回 None, 绝不抛。now 只为与 tick
        调用姿势对齐, 本函数不依赖它。tick 的返回类型没动 —— 排播由 pet.py 自行安排。"""
        try:
            if not self.enabled:
                return None
            with self._lock:
                days = self.milestone_pending
                self.milestone_pending = None
                if days not in MILESTONE_LINES:
                    return None
                self.coins = min(COIN_CAP, int(self.coins) + int(days) * COIN_STREAK)  # v31
                text = random.choice(MILESTONE_LINES[days])
            return {"days": int(days), "text": text, "sound": STREAK_SOUND}
        except Exception:  # noqa: BLE001  RXH@2026 v27: 异常绝不外抛
            return None

    def reset_streak(self) -> str:
        """调试入口(RXH@2026 v27): 连签到历史最好、档位记录、待播事件全部清零并落盘,
        基准日落回 self.day, 保证清完这一刻起是"干净的第一天"; 签名保持无参。
        回一句台词; 关着或坏了回空串, 绝不抛。"""
        try:
            if not self.enabled:      # RXH@2026 v27: 关着空转, 不落盘也不回台词
                return ""
            with self._lock:
                self.streak_days = 0
                self.best_streak = 0
                # RXH@2026 v27: 基准日必须跟着 self.day 走, 不能用真实墙钟 ——
                # 存档陈旧时两者不同, 用 _today() 会让刚清零的链条当场被误结算
                # 或者整档跳过守卫(等于偷偷少记一天)。
                self.streak_day = self.day
                self.milestones_done = []
                self.milestone_pending = None
                self._streak_broke = False
            self.save()
            return "连续养成清零了, 从今天起重新记 —— 这次别又断哦。"
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------------ 事件入口
    def feed_snack(self, now: float | None = None) -> str:
        """右键投喂(RXH@2026 v26): 饱腹+18 封顶 100, 好感+1, 挑一句台词。
        snack_gap_sec 内重复投喂只回"别喂太勤", 数值不加 —— 限频即防刷。"""
        try:
            if not self.enabled:
                return ""
            now = time.time() if now is None else float(now)
            with self._lock:
                gap = _num(self.cfg, "snack_gap_sec", 45.0)
                if now - self.snack_at < gap:
                    return random.choice(FEED_SPAM_LINES)
                self.snack_at = now
                before = self.feed
                self.feed = _clamp(self.feed + _num(self.cfg, "snack_feed", 18.0),
                                   0.0, 100.0)
                self.inter_today += 1
                self.coins = min(COIN_CAP, int(self.coins) + COIN_FEED)   # RXH@2026 v31
                self._add_affinity(_num(self.cfg, "snack_affinity", 1.0))
                if before >= _num(self.cfg, "feed_full_at", 90.0):
                    return random.choice(FEED_FULL_LINES)
                if before <= _num(self.cfg, "feed_tasty_below", 40.0):
                    return random.choice(FEED_HUNGRY_LINES)   # 饱腹太低时喂才香
                return random.choice(FEED_LINES)
        except Exception:  # noqa: BLE001
            return ""

    def pet(self, now: float | None = None) -> str:
        """被抚摸/连戳(RXH@2026 v26): 好感+0.5(单次), pet_gap_sec 冷却内的连戳不作数。"""
        try:
            if not self.enabled:
                return ""
            now = time.time() if now is None else float(now)
            with self._lock:
                gap = _num(self.cfg, "pet_gap_sec", 8.0)
                if now - self.pet_at < gap:
                    return ""
                self.pet_at = now
                self.inter_today += 1
                self._add_affinity(_num(self.cfg, "pet_affinity", 0.5))
                return random.choice(PET_LINES)
        except Exception:  # noqa: BLE001
            return ""

    def chat(self, now: float | None = None) -> str:
        """用户对话(RXH@2026 v26): 好感+0.3, chat_gap_sec 内重复调用视为同轮, 空转。"""
        try:
            if not self.enabled:
                return ""
            now = time.time() if now is None else float(now)
            with self._lock:
                gap = _num(self.cfg, "chat_gap_sec", 5.0)
                if now - self.chat_at < gap:
                    return ""
                self.chat_at = now
                self.inter_today += 1
                self._add_affinity(_num(self.cfg, "chat_affinity", 0.3))
            return ""
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------------ 呈现层
    def bars(self) -> dict | None:
        """给界面画条: {"feed":x,"affinity":y,"spirit":z,"label":{...}};
        关了就 None —— 没这套数值, 也就没那三条(RXH@2026 v26)。"""
        try:
            if not self.enabled:
                return None
            with self._lock:
                return {"feed": round(self.feed, 1),
                        "affinity": round(self.affinity, 1),
                        "spirit": round(self.spirit, 1),
                        # RXH@2026 v27: 追加两键; 老界面按键取用, 原有键一个没动
                        "streak": int(self.streak_days),
                        "best_streak": int(self.best_streak),
                        "label": dict(BAR_LABELS)}
        except Exception:  # noqa: BLE001
            return None

    def status_line(self, now: float | None = None) -> str:
        """一行中文诊断(日志/调试面板用), 格式对齐心情层的 status_line。"""
        try:
            now = time.time() if now is None else float(now)
            with self._lock:
                if not self.enabled:
                    return "raising=关 | %s" % WATERMARK
                cap = _num(self.cfg, "affinity_day_cap", 12.0)
                target = _spirit_target(now, self.cfg.get("spirit_curve"))
                hour = time.localtime(now).tm_hour
                day_part = "夜" if (hour >= 23 or hour < 6) else "昼"
                # RXH@2026 v27: 尾巴追加连续天数读数, 前半口径一字未动
                return ("raising=开 feed=%.0f affinity=%.1f(今日+%.1f/封顶%.0f) "
                        "spirit=%.0f(%s·目标%.0f) 昨互动=%d 日=%s "
                        "连续%d天(最好%d天) 乖点%d" % (
                            self.feed, self.affinity, self.natural_today, cap,
                            self.spirit, day_part, target,
                            self.inter_yday, self.day,
                            int(self.streak_days), int(self.best_streak), int(self.coins)))
        except Exception:  # noqa: BLE001
            return "raising=异常(已吞) | %s" % WATERMARK

    def tone_block(self, now: float | None = None) -> str:
        """注入 AI 人设的短提示(RXH@2026 v26): 至多 3 行, 只说语气怎么变,
        绝不出现数值本身(不说"饱腹 12 点"这种话)。"""
        try:
            if not self.enabled:
                return ""
            now = time.time() if now is None else float(now)
            with self._lock:
                feed, aff, sp = self.feed, self.affinity, self.spirit
                streak, best = self.streak_days, self.best_streak   # RXH@2026 v27
            lines = []
            if feed <= _num(self.cfg, "tone_hungry_at", 35.0):
                lines.append("- 你肚子里空落的: 句子软、有点没精打采, 可以撒娇讨一口吃的, 但绝不催促。")
            if aff >= _num(self.cfg, "tone_warm_affinity", 55.0):
                lines.append("- 你俩正亲厚: 愿意黏在他旁边, 玩梗多些, 可别腻到烦人。")
            elif aff <= _num(self.cfg, "tone_cold_affinity", 15.0):
                lines.append("- 交情还浅: 分寸收着点, 客气, 但别冷。")
            # RXH@2026 v27: streak 语气底色 —— 只谈语气, 一个数字都不出现(本函数口径)
            warm = _pos_int(self.cfg, "tone_streak_warm_days", 7.0, 1.0, 3650.0)
            shame = _pos_int(self.cfg, "tone_streak_shame_best", 3.0, 1.0, 3650.0)
            if streak >= warm:
                lines.insert(min(len(lines), 1),
                             "- 他连着好多天都没落下你: 底气更软一点, 那点高兴允许你藏不住。")
            elif streak == 0 and best >= shame:
                lines.insert(min(len(lines), 1),
                             "- 连续的日子昨天断了: 有点心虚, 别主动提; 被问起就小声认了。")
            if sp <= _num(self.cfg, "tone_sleepy_at", 62.0):
                lines.append("- 到了困的时候: 字少, 带半个哈欠, 催他也催你自己收工, 别长篇。")
            if not lines:
                return ""
            lines.append("- 以上只是语气底色, 不报数、不点名, 也不提「养成」这回事。")
            return "\n".join(lines[:3])
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------------ 读写盘
    def load(self, now: float | None = None) -> bool:
        """把上次的养成接回来。文件坏了/没了都静默用默认值重建(RXH@2026 v26):
        删掉「千小姐养成.json」= 从头重新养成。"""
        try:
            if not (self.enabled and self.path):
                return False
            now = time.time() if now is None else float(now)
            try:
                with open(self.path, "r", encoding="utf-8-sig") as fh:
                    d = json.load(fh)
            except FileNotFoundError:
                return False
            except Exception:  # noqa: BLE001  坏档不哭, 悄悄重养
                return False
            if not isinstance(d, dict):
                return False
            with self._lock:
                self.feed = _clamp(d.get("feed"), 0.0, 100.0, self.feed)
                self.affinity = _clamp(d.get("affinity"), 0.0, 100.0, self.affinity)
                self.spirit = _clamp(d.get("spirit"), 0.0, 100.0, self.spirit)
                self.day = str(d.get("day") or self._today(now))
                self.natural_today = _clamp(d.get("natural_today"), 0.0, 1000.0, 0.0)
                self.inter_today = int(_clamp(d.get("inter_today"), 0.0, 1e6, 0))
                self.inter_yday = int(_clamp(d.get("inter_yday"), 0.0, 1e6, 0))
                self.snack_at = _clamp(d.get("snack_at"), 0.0, now, 0.0)
                self.pet_at = _clamp(d.get("pet_at"), 0.0, now, 0.0)
                self.chat_at = _clamp(d.get("chat_at"), 0.0, now, 0.0)
                self.hungry_at = _clamp(d.get("hungry_at"), 0.0, now, 0.0)
                # RXH@2026 v27: streak 键 —— ver1 老档没有这些, 全部安静按 0/空起算;
                # 脏值走 _clamp 兜底, 一个键都不拒绝。
                self.streak_days = int(_clamp(d.get("streak_days"), 0.0, 1e6, 0.0))
                self.best_streak = int(_clamp(d.get("best_streak"), 0.0, 1e6, 0.0))
                self.streak_day = _day_str(d.get("streak_day"), self.day)
                done = []
                raw_done = d.get("milestones")
                for x in (raw_done if isinstance(raw_done, list) else []):
                    v = int(_clamp(x, 0.0, 1e6, 0.0))
                    if v in STREAK_MILESTONES and v not in done:
                        done.append(v)
                self.milestones_done = done
                pend = int(_clamp(d.get("milestone"), 0.0, 1e6, 0.0))
                self.milestone_pending = pend if pend in STREAK_MILESTONES else None
                # RXH@2026 v31: 乖点 —— 老档没这个键就按 0 起算
                self.coins = int(_clamp(d.get("coins"), 0.0, float(COIN_CAP), 0.0))
                if self.best_streak < self.streak_days:   # 一致性兜底(RXH@2026 v27)
                    self.best_streak = self.streak_days
                # 关机的这段时间她也被饿着了: 补一轮衰减, 精神与天数为 tick 接着算
                self._apply_decay(max(0.0, now - _clamp(d.get("updated"), 0.0, now, now)), now)
                self._roll_day(now)
                self.updated = now
            return True
        except Exception:  # noqa: BLE001
            return False

    def save(self, now: float | None = None) -> bool:
        """落盘: 先写临时文件再替换(RXH@2026 v26, 断电不砸档); 写不了就安静算了。"""
        try:
            now = time.time() if now is None else float(now)
            with self._lock:
                self._last_save = now
                if not self.enabled or not self.path:
                    return False
                self.updated = now
                d = {"ver": 2,      # RXH@2026 v27: 1→2 仅版本注记; load 对 1/2 同一套读法
                     "updated": round(now, 2),
                     "feed": round(self.feed, 2),
                     "affinity": round(self.affinity, 2),
                     "spirit": round(self.spirit, 2),
                     "day": self.day,
                     "natural_today": round(self.natural_today, 2),
                     "inter_today": self.inter_today,
                     "inter_yday": self.inter_yday,
                     "snack_at": round(self.snack_at, 2),
                     "pet_at": round(self.pet_at, 2),
                     "chat_at": round(self.chat_at, 2),
                     "hungry_at": round(self.hungry_at, 2),
                     # RXH@2026 v27: 连续养成落盘 —— 老代码用 d.get 取值, 多几键无所谓
                     "streak_days": int(self.streak_days),
                     "best_streak": int(self.best_streak),
                     "streak_day": _day_str(self.streak_day, self.day),  # RXH@2026 v27
                     "milestones": list(self.milestones_done),
                     "milestone": int(self.milestone_pending or 0),
                     "coins": int(self.coins)}          # RXH@2026 v31 好乖点
            p = Path(self.path)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(d, fh, ensure_ascii=False, indent=2)
                fh.flush()
            tmp.replace(p)
            return True
        except Exception:  # noqa: BLE001
            return False
# ------------------------------------------------------------------ 自检
if __name__ == "__main__":
    # RXH@2026 v26: 文件末尾用 tempfile 就地自证 —— 衰减(模拟时间前进)、投喂封顶、
    # 好感日封顶、存档往返(load/save 幂等)、坏 JSON 静默重建、开关关闭空转。
    # 全过打印 ALL-SELFTEST-OK, 有败项退出码非 0。只碰临时目录, 不动真实存档。
    import tempfile as _tf

    _day = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))   # 模拟正午锚点(RXH@2026 v26)
    _cfg = {"feed_decay_min": 90.0, "affinity_day_cap": 12.0,
            "snack_gap_sec": 45.0, "pet_gap_sec": 8.0,
            "new_day_min_interactions": 8}
    _fails = []
    _npass = 0

    def _ck(cond, tag):
        global _npass
        print(("[ok]   " if cond else "[FAIL] ") + tag)
        if cond:
            _npass += 1
        else:
            _fails.append(tag)

    _tmp = Path(_tf.mkdtemp(prefix="rxh_raise_v26_"))

    # 1) 衰减: 90 分钟掉 1 点饱腹; 走 40 天也兜在下限 8(RXH@2026 v26)
    _r = Raiser(dict(_cfg), _tmp / "s1.json", now=_day)
    _f0 = _r.feed
    _r.tick(_day + 90 * 60)
    _ck(abs(_r.feed - (_f0 - 1.0)) < 1e-6, "衰减: 90 分钟饱腹 -1 (%.1f->%.1f)" % (_f0, _r.feed))
    _r.tick(_day + 40 * 86400.0)
    _ck(abs(_r.feed - 8.0) < 1e-6, "衰减: 走 40 天兜在下限 8 (=%.2f)" % _r.feed)

    # 2) 投喂封顶: 连喂溢不到 100; 台词分支齐(RXH@2026 v26)
    _r = Raiser(dict(_cfg), _tmp / "s2.json", now=_day)
    _w = _r.updated
    for _i in range(8):
        _r.feed_snack(_w + 60.0 * _i)
    _ck(abs(_r.feed - 100.0) < 1e-6, "投喂: 连喂封顶 100 (=%.1f)" % _r.feed)
    _ck(_r.feed_snack(_w + 600.0) in FEED_FULL_LINES, "投喂: 太饱走『塞不下』分支")
    _r.feed = 10.0
    _ck(_r.feed_snack(_w + 700.0) in FEED_HUNGRY_LINES, "投喂: 饿着走『饱腹太低时喂才香』分支")
    _ck(len(FEED_LINES) >= 12 and len(PET_LINES) >= 8,
        "台词池: FEED=%d 句>=12, PET=%d 句>=8" % (len(FEED_LINES), len(PET_LINES)))

    # 3) 好感日封顶: 一天 80 次摸头, 自然进账最多 +12(RXH@2026 v26 防刷)
    _r = Raiser(dict(_cfg), _tmp / "s3.json", now=_day)
    _w = _r.updated
    for _i in range(80):
        _r.pet(_w + 10.0 * _i)
    _ck(abs(_r.affinity - 22.0) < 1e-6, "好感: 狂摸一天只 +12 (10->%.1f)" % _r.affinity)

    # 4) 存档往返: load/save 幂等(RXH@2026 v26: 同刻重载一致, 再存再读不变)
    _p4 = _tmp / "s4.json"
    _r = Raiser(dict(_cfg), _p4, now=_day)
    _r.feed, _r.affinity, _r.spirit = 42.5, 31.25, 55.5
    _ck(_r.save(_day) is True and _p4.is_file(), "存档: save 落盘生成 json")
    _b1 = _r.bars()
    _ck(Raiser(_cfg, _p4, now=_day).bars() == _b1, "存档: 同刻重载一致 %s" % (_b1,))
    _r2 = Raiser(_cfg, _p4, now=_day)
    _r2.save(_day)
    _ck(Raiser(_cfg, _p4, now=_day).bars() == _b1, "存档: 再存再读不变(幂等)")

    # 5) 损坏 JSON 静默重建; 删掉 json = 重新养成(RXH@2026 v26)
    _p5 = _tmp / "s5.json"
    _p5.write_text("{{{不是 json, 千小姐晕了一下", encoding="utf-8")
    _r = Raiser(_cfg, _p5, now=_day)
    _ck(abs(_r.feed - 70.0) < 1e-6 and abs(_r.affinity - 10.0) < 1e-6,
        "坏档: 静默重建回默认 (feed=%.1f aff=%.1f)" % (_r.feed, _r.affinity))
    _ck(isinstance(_r.tick(_day + 60.0), str) and _r.save(_day) is True,
        "坏档: tick 不抛, save 重建合法档")
    _p5.unlink()
    _ck(abs(Raiser(_cfg, _p5, now=_day).feed - 70.0) < 1e-6, "删档: 删掉 json = 重新养成")

    # 6) 开关关闭: 全空转, bars() 返回 None(RXH@2026 v26)
    _o = Raiser({"raising_enabled": False}, _tmp / "s6.json", now=_day)
    _ck(_o.tick(_day + 99999.0) == "" and _o.feed_snack(_day) == ""
        and _o.pet(_day) == "" and _o.chat(_day) == ""
        and _o.bars() is None and _o.tone_block(_day) == ""
        and _o.save(_day) is False and not (_tmp / "s6.json").exists(),
        "开关: tick/feed_snack/pet/chat 空转, bars()=None, 不落盘")

    print("-" * 46)
    if _fails:
        print("SELFTEST-FAIL x%d: %s" % (len(_fails), "; ".join(_fails)))
        raise SystemExit(1)
    print("ALL-SELFTEST-OK  RXH@2026 v26 raising 自检 %d 项全过" % _npass)