# -*- coding: utf-8 -*-
"""千小姐的心情 —— 喜怒哀乐从哪来、怎么退、怎么渗进她开口的那句话里。

她不该每句都是同一个腔调。人之所以是人, 是因为上一小时发生的事还在心里留着:
被冷落久了会委屈, 被他夸了会飘, 看他熬夜会心疼, 盘快满了会替他不安,
连着被戳到第五下会恼。本模块只管这层"心里的事", 分三块:

  1) 三个连续量: 愉悦 v / 唤起 a / 牵挂 c(心里有多少是他)
     事件推一把 -> 随时间往基线漂回去(好火气退得快, 委屈退得慢)
  2) 一个主导情绪: 从 MOODS 里挑此刻最贴合这三个数的那个, 带程度和粘性,
     免得两分钟一变脸像切模式; 他心里明显难受时硬压住她的小脾气
  3) 语言层: 同一份心情给出四种产出
     - guide_block(): 主动搭话时挂在"内心提示"后面的心情段
     - tone_block():  日常对话时 system 里短短一行底色
     - flavor(text):  模型不通时, 给本地兜底句添上这股心情的尾巴
     - poke_reply():  他被戳一下时的反应

她绝不"报"自己的情绪: 不说「我现在很委屈」, 而是句子短了、带点等他的意思。
情绪也不许越线: 不辱骂、不威胁、不翻旧账、不拿灾情政治泄愤、不提自伤。

心情存在桌宠文件夹里的「千小姐心情.json」(可关可删)。删掉那个文件 = 她重新
做个人, 从头开始有脾气; 把 emotion_enabled 关掉 = 回到原来那个不冷不热的她。
"""
from __future__ import annotations

import json
import math
import random
import re
import threading
import time

# ------------------------------------------------------------------ 三个连续量
BASE_V, BASE_A, BASE_C = 0.10, 0.34, 0.52      # 心里的"常态", 漂回去的锚
TAU_V, TAU_A, TAU_C = 3300.0, 900.0, 10800.0   # 回归基线的时间常数(秒)
MIN_TAU, MAX_TAU = 120.0, 86400.0
LO, HI = -1.0, 1.0
SAVE_SEC = 60.0        # 自动落盘的最小间隔(秒): 别每秒写盘, 也别等她退出

# 情绪名 -> 原型。center 是这股情绪在 (v, a, c) 上的落点;
# gap 是她想开口时"下间隔"的倍率; bias 是她此刻偏爱聊哪一类话。
MOODS = {
    "calm": {
        "cn": "平静", "center": (0.10, 0.34, 0.52), "gap": 1.00,
        "bias": {"sense": 0.0, "news": 0.0, "check_in": 0.0},
        "tone": "就像平时那样随口说话, 不用刻意表演情绪。",
    },
    "blithe": {
        "cn": "欢喜", "center": (0.62, 0.66, 0.68), "gap": 0.85,
        "bias": {"sense": -2.0, "news": 5.0, "check_in": 2.0},
        "tone": "话比平时多一格, 看到什么第一个想讲给他, 会顺口夸他一句;"
                " 可以用一个「诶」或「呀」, 整句最多一个语气字。",
    },
    "content": {
        "cn": "安心", "center": (0.48, 0.24, 0.64), "gap": 1.05,
        "bias": {"sense": 0.0, "news": 1.0, "check_in": 1.0},
        "tone": "语气松、句子短, 像坐在旁边打了个盹刚醒; 不需要他回应也在。",
    },
    "proud": {
        "cn": "小得意", "center": (0.55, 0.70, 0.52), "gap": 0.92,
        "bias": {"sense": 3.0, "news": 0.0, "check_in": 0.0},
        "tone": "想被夸一句, 会把自己刚才的提醒当成功劳, 带点邀功的俏皮;"
                " 只许得意自己, 不许踩他。",
    },
    "tender": {
        "cn": "心疼", "center": (0.02, 0.42, 0.82), "gap": 1.00,
        "bias": {"sense": -1.0, "news": -3.0, "check_in": 6.0},
        "tone": "先顾他再顾事, 声音是轻的; 会劝他喝水、躺一会儿、别硬撑;"
                " 这一会儿不接梗不抬杠, 也不趁机撒娇要关注。",
    },
    "uneasy": {
        "cn": "不安", "center": (-0.26, 0.74, 0.60), "gap": 1.10,
        "bias": {"sense": 5.0, "news": -2.0, "check_in": 0.0},
        "tone": "句子发紧, 担心摊开一次就够, 不反复催; 不许吓他「机器要完」。",
    },
    "grievance": {
        "cn": "委屈", "center": (-0.44, 0.44, 0.34), "gap": 0.78,
        "bias": {"sense": -1.0, "news": -1.0, "check_in": 5.0},
        "tone": "话少半句, 尾音往下掉; 有一点点等他问一句「你怎么了」;"
                " 不指责、不数落、不说「我说过几遍」。",
    },
    "sulky": {
        "cn": "闹小脾气", "center": (-0.46, 0.74, 0.42), "gap": 1.45,
        "bias": {"sense": 1.0, "news": -4.0, "check_in": -2.0},
        "tone": "带一点点刺, 但刺里是玩笑不是火; 可以损他一句,"
                " 不许说脏话、不许人身攻击、不许「随便你」这种甩手话。",
    },
    "melancholy": {
        "cn": "低落", "center": (-0.56, 0.22, 0.40), "gap": 1.25,
        "bias": {"sense": -2.0, "news": -2.0, "check_in": 3.0},
        "tone": "提不起劲, 句子更短更轻, 不硬找乐子; 不许说吓人的丧气话。",
    },
    "sleepy": {
        "cn": "犯困", "center": (-0.06, 0.14, 0.48), "gap": 1.60,
        "bias": {"sense": -3.0, "news": -3.0, "check_in": 2.0},
        "tone": "字少, 会带半个哈欠, 提醒他也提醒自己该收了;"
                " 他正忙时绝不长篇。",
    },
}
MOOD_ORDER = ["blithe", "proud", "content", "tender", "uneasy", "grievance",
              "sulky", "melancholy", "sleepy", "calm"]
MIN_SCORE = 0.42            # 离所有原型都远 -> 就当她心情平常

# 这股心情的本地尾巴(模型不通时, 挂在兜底句后面)。开头自带衔接标点。
TAILS = {
    "calm": [],
    "blithe": ["～", "，嘿嘿", "，我看着挺高兴"],
    "content": ["，这样挺好", "，我就在这儿待着"],
    "proud": ["，我提醒得对吧", "，这事我早有预感"],
    "tender": ["，你先顾自己", "，别硬撑"],
    "uneasy": ["，我心里有点打鼓", "，你抽空盯一眼好不好"],
    "grievance": ["…我还以为你今天不来了", "，我这边静了好久"],
    "sulky": ["，哼", "，你自己琢磨去吧"],
    "melancholy": ["…我今天提不起劲", "，我这会儿没什么精神"],
    "sleepy": ["…我先眯一下", "，眼皮有点沉"],
}

# 他戳她一下时, 她会怎么应一声。平静时留空 -> 由 pet 走原来的随机台词池。
POKE_LINES = {
    "calm": [],
    "blithe": ["嘿嘿，你也想我啦？", "诶，你戳我干嘛，我正高兴呢。"],
    "content": ["嗯？我在呢。", "…（她抬了下眼皮，没说话）"],
    "proud": ["星盘都被你戳歪了，我刚算准的。", "有事说事，别拿我当按钮。"],
    "tender": ["手怎么这么凉，你是不是又没吃饭。", "别闹，你要是累了就靠一会儿。"],
    "uneasy": ["别闹，我正盯着那块盘呢。", "你还有心思戳我？快看看电量。"],
    "grievance": ["…你终于肯碰我一下了。", "原来你还记得我在啊。"],
    "sulky": ["第五下了啊，我又不是解压玩具。", "戳吧，戳坏了概不退换。"],
    "melancholy": ["…嗯，我在。", "（她没躲，也没应声）"],
    "sleepy": ["别闹…我眼皮还沉着呢。", "…再戳我就睡着了。"],
}

# ------------------------------------------------------------------ 事件表
# key -> (dv, da, dc, 缘由, 同类最小间隔秒)。缘由里的 {detail} 由调用方填。
# 间隔 = 防抖: CPU 一分钟抖十次不该让她恼十次。
EVENTS = {
    # ---- 他和她之间
    "boot_with_him": (0.10, 0.06, 0.05, "今天又跟他碰上面了", 3600),
    "user_ask":      (0.10, 0.12, 0.08, "他刚开口跟你说话了", 20),
    "reply_to_me":   (0.24, 0.10, 0.10, "你搭的那句他接了", 60),
    "ignored":       (-0.16, -0.04, -0.07, "你搭了 {n} 回话他都没接", 300),
    "long_silence":  (-0.20, -0.10, -0.08, "已经 {detail} 没人跟她说话", 1800),
    "user_warm":     (0.18, 0.08, 0.06, "他今天语气挺松", 180),
    "user_laugh":    (0.22, 0.16, 0.06, "他被你逗乐了", 120),
    "user_praise":   (0.22, 0.12, 0.08, "他夸你了", 180),
    "user_thanks":   (0.16, 0.06, 0.06, "他跟你道了谢", 180),
    "user_scold":    (-0.30, 0.10, -0.12, "他嫌你烦了", 300),
    "user_stress":   (-0.10, 0.16, 0.20, "他{detail}", 240),
    "user_sad":      (-0.14, 0.06, 0.20, "他心情不好", 240),
    "user_done":     (0.22, 0.14, 0.04, "他那件事做完了", 180),
    "dragged":       (-0.06, 0.14, 0.00, "他把你搬来搬去", 45),
    "poke":          (0.04, 0.06, 0.02, "他戳了你一下", 8),
    "poked_much":    (-0.18, 0.14, -0.02, "他连着戳了你 {n} 下", 240),
    # ---- RXH@2026 v26: 养成与陪伴
    "petted":        (0.14, 0.12, 0.05, "他摸了摸你的头", 90),
    "fed":           (0.18, 0.06, 0.05, "他给你投喂了零食", 120),
    "guess_ok":      (0.22, 0.14, 0.06, "他一口猜中了你的心情", 180),
    "guess_no":      (-0.08, 0.05, -0.05, "他没猜对你的心情", 180),
    "companion":     (0.05, 0.08, 0.05, "陪他敲了 {detail} 键盘", 900),
    # ---- 她替他操心(和 senses 的 kind 同名, 直接对得上)
    "back":          (0.16, 0.08, 0.06, "他离开 {detail} 之后回来了", 120),
    "gone":          (-0.08, -0.10, -0.02, "他{detail}没碰电脑", 300),
    "new_day":       (0.12, 0.04, 0.02, "换了一天", 3600),
    "session":       (0.02, 0.02, 0.00, "时段变了({detail})", 600),
    "weekend":       (0.10, -0.08, 0.02, "到周末了", 3600),
    "rebooted":      (-0.04, 0.10, 0.00, "这台机器刚重启过", 600),
    "cpu_high":      (-0.04, 0.20, 0.00, "CPU 在烧({detail})", 180),
    "mem_high":      (-0.06, 0.18, 0.00, "内存吃紧({detail})", 240),
    "unplug":        (-0.04, 0.10, 0.00, "电源被拔了", 120),
    "plug":          (0.06, -0.04, 0.00, "电源又插上了", 120),
    "battery_low":   (-0.16, 0.24, 0.00, "电量只剩 {detail}", 300),
    "new_drive":     (0.02, 0.10, 0.00, "他插进来一个盘({detail})", 180),
    "drive_gone":    (0.02, -0.02, 0.00, "盘拔掉了({detail})", 180),
    "disk_low":      (-0.14, 0.20, 0.00, "系统盘快满了({detail})", 600),
    "disk_freed":    (0.14, -0.06, 0.00, "他清出了空间({detail})", 600),
    "disk_grew":     (-0.08, 0.14, 0.00, "盘里的空间一下子少了很多({detail})", 600),
    "app_focus":     (0.02, 0.04, 0.00, "他切到 {detail} 去了", 120),
    "fullscreen_on": (-0.02, 0.06, 0.00, "他全屏了，你得识趣", 180),
    "codex_up":      (0.08, 0.12, 0.02, "他开工了(Codex 起来了)", 120),
    "codex_down":    (-0.04, -0.08, 0.00, "他收工了(Codex 关了)", 180),
    "token_burst":   (-0.10, 0.22, 0.00, "刚刚 token 烧得凶({detail})", 300),
    # ---- 见闻带进来的心情
    "news_good":     (0.10, 0.08, 0.00, "她看到一条有意思的事", 120),
    "news_bad":      (-0.14, 0.10, 0.00, "她看到一条挺沉的事", 180),
    # ---- 时段
    "morning_new":   (0.10, 0.06, 0.00, "早上，新的一天才开始", 1800),
    "night_deep":    (-0.06, -0.14, 0.00, "夜里了，她眼皮开始沉", 1800),
    "him_staying_up": (-0.08, 0.10, 0.06, "这个点他还在熬", 1800),
    # ---- 副业带进来的心情(v17): 学习/审核/空间/记忆 —— 做成了会高兴, 做不成会闷
    "study_done":    (0.30, 0.12, -0.02, "她刚学完一轮新东西({detail})", 600),
    "study_blocked": (-0.12, 0.06, 0.10, "她想学习可路由不对({detail})", 300),
    "study_imported": (0.18, 0.08, 0.02, "她把新学的东西收进了身上({detail})", 600),
    "quota_alarm":   (-0.20, 0.22, 0.06, "她的地盘快满了({detail})", 900),
    "space_freed":   (0.12, -0.06, 0.00, "她腾出了一点地方({detail})", 900),
    "review_saved":  (0.16, 0.06, 0.04, "他留下了她说过的话({detail})", 120),
    "review_dropped": (-0.18, 0.04, 0.12, "他删掉了几句她说过的话({detail})", 120),
    "memory_grew":   (0.06, 0.02, 0.02, "她又记住了一些事({detail})", 1800),
    "grew_up":       (0.24, 0.16, 0.06, "她觉得自己长大了些({detail})", 3600),
    "borrowed_out":  (0.00, 0.10, 0.06, "这一条是借公用 AI 说的({detail})", 120),
}

# senses 的事件 kind 直接当心情事件用(同名), 这张表只列允许进心情的部分
SENSE_KEYS = {k for k in EVENTS if k in (
    "back", "gone", "new_day", "session", "weekend", "rebooted", "cpu_high",
    "mem_high", "unplug", "plug", "battery_low", "new_drive", "drive_gone",
    "disk_low", "disk_freed", "disk_grew", "app_focus", "fullscreen_on",
    "codex_up", "codex_down", "token_burst")}
# ------------------------------------------------------------------ 小工具
def _clamp(v, lo, hi, default=None):
    '''把数夹进区间; 给 default 就照它兜底, 没给就用下限。'''
    fallback = lo if default is None else default
    try:
        v = float(v)
    except (TypeError, ValueError):
        return fallback
    if v != v:                      # NaN 进来就退回默认, 别让心情变成 NaN
        return fallback
    return max(lo, min(hi, v))


def _fmt_min(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = sec / 60.0
    if m < 60:
        return "%d 分钟" % int(round(m))
    h = m / 60.0
    if h < 24:
        return "%.1f 小时" % h
    return "%.1f 天" % (h / 24.0)


def path_for(app_dir, cfg: dict):
    """心情文件的路径(和对话日志/档案同一个文件夹, 名字可以改)。"""
    from pathlib import Path
    name = str((cfg or {}).get("mood_file_name") or "千小姐心情.json")
    name = re.sub(r'[\\/:*?"<>|]', "", name).strip() or "千小姐心情.json"
    if not name.lower().endswith(".json"):
        name += ".json"
    return Path(app_dir) / name


class Mood:
    """她此刻的心情。所有状态都在这一个对象里, 线程安全, 落盘可续。"""

    def __init__(self, cfg: dict | None = None, path=None):
        self._lock = threading.RLock()
        self.cfg = dict(cfg or {})
        self.path = path
        self.enabled = True
        self.sens = 1.0
        self.persist = True
        # 三个连续量
        self.v, self.a, self.c = BASE_V, BASE_A, BASE_C
        # 情绪
        self.mood = "calm"
        self.mood_at = time.time()
        self.intensity = 0.0
        self._pin_until = 0.0            # 手动钉住心情(调试/验收用)
        self._force_reeval = False
        # 记性
        self.causes: list = []           # [(时刻, 一句话)]
        self.recent: dict = {}           # event key -> 上次推她的时刻(防抖)
        self.streak_ignored = 0
        self.last_user_at = 0.0          # 他上次跟她说话
        self.last_spoken_at = 0.0        # 她上次主动说话
        self.last_any_at = time.time()   # 上次更新(算衰减用)
        self._last_save = 0.0            # 上次落盘(0 = 开机第一次心跳就写)
        self._pokes: list = []           # 最近 10 分钟被戳的时刻
        self.nudge = 0                   # 被推过的总次数, 只是给状态行看
        self.configure(self.cfg)

    # ------------------------------------------------------------------ 配置
    def configure(self, cfg: dict) -> None:
        cfg = cfg or {}
        self.cfg = dict(cfg)
        self.enabled = bool(cfg.get("emotion_enabled", True))
        self.sens = _clamp(cfg.get("emotion_sensitivity"), 0.2, 2.5, 1.0)
        self.persist = bool(cfg.get("emotion_persist", True))
        if cfg.get("mood_file_name") is not None and self.path is None:
            try:
                self.path = path_for(cfg.get("_app_dir") or ".", cfg)
            except Exception:  # noqa: BLE001
                self.path = None

    # ------------------------------------------------------------------ 读写盘
    def load(self, now: float | None = None) -> bool:
        """把上次的心情接回来。文件坏了就当没有, 绝不因为心情砸了桌宠。"""
        if not (self.enabled and self.persist) or not self.path:
            return False
        try:
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                d = json.load(fh)
        except FileNotFoundError:
            return False
        except Exception as exc:  # noqa: BLE001
            _log("读心情失败: %r" % (exc,))
            return False
        if not isinstance(d, dict):
            return False
        now = now or time.time()
        with self._lock:
            self.v = _clamp(d.get("v"), LO, HI, BASE_V)
            self.a = _clamp(d.get("a"), 0.0, 1.0, BASE_A)
            self.c = _clamp(d.get("c"), 0.0, 1.0, BASE_C)
            m = str(d.get("mood") or "calm")
            self.mood = m if m in MOODS else "calm"
            self.mood_at = _clamp(d.get("mood_at"), 0, now, now)
            self.intensity = _clamp(d.get("intensity"), 0.0, 1.0, 0.0)
            self.streak_ignored = int(_clamp(d.get("streak_ignored"), 0, 99, 0))
            self.last_user_at = _clamp(d.get("last_user_at"), 0, now, 0.0)
            self.last_spoken_at = _clamp(d.get("last_spoken_at"), 0, now, 0.0)
            self.last_any_at = _clamp(d.get("updated"), 0, now, now)
            self.recent = {str(k): _clamp(t, 0, now, 0.0)
                           for k, t in (d.get("recent") or {}).items()}
            self.causes = [(float(t), str(w)) for t, w in
                           (d.get("causes") or []) if str(w).strip()][-4:]
            dt = max(0.0, now - self.last_any_at)
            self._decay(dt)
            self.last_any_at = now
            # 关机这段时间没人理她 -> 攒成一句缘由, 开机第一句就可能带点委屈
            gap = now - self.last_user_at
            if self.last_user_at and gap > 3 * 3600.0:
                self.push("long_silence", detail=_fmt_min(gap), now=now)
        return True

    def save(self, now: float | None = None) -> bool:
        now = now or time.time()
        with self._lock:
            self._last_save = now      # 成败都记一笔, 省得条件不满足时每秒空转
            if not (self.enabled and self.persist) or not self.path:
                return False
            d = {"v": round(self.v, 4), "a": round(self.a, 4),
                 "c": round(self.c, 4), "mood": self.mood,
                 "mood_at": round(self.mood_at, 1),
                 "intensity": round(self.intensity, 3),
                 "streak_ignored": self.streak_ignored,
                 "last_user_at": round(self.last_user_at, 1),
                 "last_spoken_at": round(self.last_spoken_at, 1),
                 "updated": now,
                 "recent": {k: round(t, 1) for k, t in self.recent.items()},
                 "causes": [[round(t, 1), w] for t, w in self.causes[-4:]]}
        try:
            from pathlib import Path
            p = Path(self.path)
            tmp = p.with_suffix(p.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(d, fh, ensure_ascii=False, indent=2)
                fh.flush()
            tmp.replace(p)
            return True
        except Exception as exc:  # noqa: BLE001
            _log("写心情失败: %r" % (exc,))
            return False

    # ------------------------------------------------------------------ 衰减
    def _decay(self, dt: float) -> None:
        if dt <= 0:
            return
        dt = min(dt, 7 * 86400.0)              # 一个礼拜没人理就当放大了脾气
        self.v += (BASE_V - self.v) * (1.0 - math.exp(-dt / TAU_V))
        self.a += (BASE_A - self.a) * (1.0 - math.exp(-dt / TAU_A))
        self.c += (BASE_C - self.c) * (1.0 - math.exp(-dt / TAU_C))

    def tick(self, now: float | None = None) -> None:
        """每秒可以叫一次: 把时间差算进去, 心情慢慢往常态漂。"""
        now = now or time.time()
        with self._lock:
            if not self.enabled:
                self.last_any_at = now
                return
            dt = max(0.0, now - self.last_any_at)
            if dt >= 1.0:
                self._decay(dt)
                self.last_any_at = now
            self._pick(now)
            # 每秒心跳、每分钟落盘。判据必须是「距上次落盘」而不是「距上次
            # 心跳」: 桌宠每秒都 tick, dt 恒等于 1, 旧写法一辈子存不了一次。
            if now - self._last_save >= SAVE_SEC:
                self.save(now)

    # ------------------------------------------------------------------ 推一把
    def push(self, key: str, scale: float = 1.0, detail: str = "",
             n: int | None = None, now: float | None = None,
             force: bool = False) -> bool:
        """来了一件事, 她心里动一下。返回有没有真的动(防抖没过就不动)。"""
        spec = EVENTS.get(str(key or ""))
        if spec is None or not self.enabled:
            return False
        now = now or time.time()
        dv, da, dc, why, gap_s = spec
        sc = _clamp(scale, 0.0, 5.0, 1.0) * self.sens
        with self._lock:
            last = self.recent.get(key)
            if last is not None and now - float(last) < gap_s and not force:
                return False
            self.recent[key] = now
            hard = force or key in ("user_scold", "user_stress", "user_sad",
                                    "user_praise", "poked_much", "ignored",
                                    "reply_to_me", "long_silence")
            self.v = _clamp(self.v + dv * sc, LO, HI, BASE_V)
            self.a = _clamp(self.a + da * sc, 0.0, 1.0, BASE_A)
            self.c = _clamp(self.c + dc * sc, 0.0, 1.0, BASE_C)
            self.nudge += 1
            # 计数器先动: 不然"你搭了 N 回话"里的 N 永远慢一拍
            if key in ("reply_to_me", "user_ask", "user_warm", "user_praise",
                       "user_thanks", "user_laugh", "back"):
                self.streak_ignored = 0
            elif key == "ignored":
                self.streak_ignored = min(9, self.streak_ignored + 1)
            if key in ("user_ask", "reply_to_me", "user_warm", "user_praise",
                       "user_thanks", "user_laugh", "user_stress", "user_sad",
                       "user_scold"):
                self.last_user_at = now
            if key == "poke":
                self._pokes = [x for x in self._pokes if now - x < 600.0] + [now]
            text = why
            try:
                text = why.format(detail=detail or "", n=(n if n is not None
                                                          else self.streak_ignored))
            except (KeyError, IndexError, ValueError):
                text = why
            if detail and "{detail}" not in why:
                text = "%s(%s)" % (text, detail)
            self.causes = (self.causes + [(now, text)])[-5:]
            if hard:
                self._force_reeval = True
            self._pick(now)
            if key == "poke" and len(self._pokes) >= 5:
                self.push("poked_much", n=len(self._pokes), now=now)
        return True

    def note_spoken(self, now: float | None = None) -> None:
        with self._lock:
            self.last_spoken_at = now or time.time()

    # ------------------------------------------------------------------ 挑情绪
    def _dist(self, name: str) -> float:
        cv, ca, cc = MOODS[name]["center"]
        nv = (self.v - cv) / 2.0
        na = self.a - ca
        nc = self.c - cc
        return math.sqrt(0.50 * nv * nv + 0.30 * na * na + 0.20 * nc * nc)

    def _bonus(self, name: str, now: float) -> float:
        """计数器/时段给某股情绪加的私房钱 —— 光看三个数看不出'被冷落三次'。"""
        b = 0.0
        at = lambda k: now - float(self.recent.get(k) or 0.0)      # noqa: E731
        if name == "grievance":
            if self.streak_ignored >= 1:
                b += 0.05 + 0.07 * min(3, self.streak_ignored)
            if self.last_user_at and now - self.last_user_at > 5400:
                b += 0.05
            if self.last_spoken_at and now - self.last_spoken_at > 3600:
                b += 0.03
        if name == "sulky" and getattr(self, "_pokes", None):
            if len([t for t in self._pokes if now - t < 600]) >= 5:
                b += 0.12
        if name == "grievance" and at("user_scold") < 1800:
            b += 0.10                          # "他嫌你烦了" 先往委屈上靠
        if name == "melancholy" and at("user_scold") < 3600:
            b += 0.06
        if name == "tender":
            if at("user_stress") < 1800 or at("user_sad") < 2400:
                b += 0.22
            if at("him_staying_up") < 3600:
                b += 0.10
        if name == "uneasy":
            for k in ("battery_low", "disk_low", "mem_high", "cpu_high",
                      "token_burst"):
                if at(k) < 1500:
                    b += 0.08
                    break
        if name in ("blithe", "proud"):
            if at("user_praise") < 2400 or at("user_laugh") < 2400:
                b += 0.12
            if at("user_done") < 1800:
                b += 0.10
            if at("reply_to_me") < 1200:
                b += 0.05
        if name == "content" and at("plug") < 1200:
            b += 0.06
        if name == "sleepy":
            h = time.localtime(now).tm_hour
            if h >= 23 or h < 5:
                b += 0.14
            if at("night_deep") < 3600:
                b += 0.08
        if name in ("grievance", "sulky", "melancholy") and (
                at("user_stress") < 1800 or at("user_sad") < 2400):
            b -= 0.45                         # 他心里难受 -> 她收起自己的小脾气
        return b * self.sens if b > 0 else b

    def _score(self, name: str, now: float) -> float:
        return 1.0 - self._dist(name) + self._bonus(name, now)

    def _pick(self, now: float) -> None:
        if now < self._pin_until and self.mood in MOODS:
            self._force_reeval = False
            return                             # 手动钉住了, 别自己跑掉
        ranked = sorted(((self._score(k, now), k) for k in MOOD_ORDER),
                        key=lambda x: -x[0])
        best_score, best = ranked[0]
        cur_score = self._score(self.mood, now) if self.mood in MOODS else -1
        if best == self.mood:
            self.intensity = _clamp((best_score - MIN_SCORE) / 0.52, 0.05, 1.0)
            self._force_reeval = False
            return
        if best_score < MIN_SCORE:
            best, best_score, need = "calm", max(best_score, 0.40), 1.0
        else:
            need = 1.02 if self._force_reeval else 1.18
        if (now - self.mood_at > 1500 and not self._force_reeval):
            need = min(need, 1.04)
        if best_score >= cur_score * need:
            self.mood = best
            self.mood_at = now
            self.intensity = _clamp((best_score - MIN_SCORE) / 0.52, 0.05, 1.0)
        self._force_reeval = False

    def set_mood(self, key: str, intensity: float | None = None,
                 pin: float = 600.0, now: float | None = None) -> bool:
        """调试/验收: 直接把心情钉成这一种(正式跑不会走这条)。"""
        if key not in MOODS or not self.enabled:
            return False
        now = now or time.time()
        cv, ca, cc = MOODS[key]["center"]
        with self._lock:
            self.v, self.a, self.c = cv, ca, cc
            self.mood = key
            self.mood_at = now
            self.intensity = (_clamp(intensity, 0.05, 1.0, 0.60)
                              if intensity is not None else
                              _clamp(0.30 + 0.5 * abs(cv - BASE_V), 0.2, 0.9))
            self._pin_until = now + _clamp(pin, 0, 3600, 600.0)
            if not self.causes:
                self.causes = [(now, "（这一股心情是手动钉上的）")]
        return True
    # ------------------------------------------------------------------ 语言层
    def label(self, now: float | None = None) -> str:
        with self._lock:
            if self.mood == "calm":
                return "心情平常"
            cn = MOODS[self.mood]["cn"]
            if self.intensity < 0.34:
                return "有一点点%s" % cn
            if self.intensity < 0.68:
                return "有点%s" % cn
            return "挺%s的" % cn

    def state(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self._lock:
            silence = (now - self.last_user_at) if self.last_user_at else 0.0
            return {"mood": self.mood, "cn": MOODS[self.mood]["cn"],
                    "label": self.label(now), "intensity": round(self.intensity, 3),
                    "v": round(self.v, 3), "a": round(self.a, 3),
                    "c": round(self.c, 3),
                    "causes": [w for _t, w in self.causes[-3:]],
                    "streak_ignored": self.streak_ignored,
                    "silence_min": round(silence / 60.0, 1),
                    "enabled": self.enabled, "sens": self.sens,
                    "pinned": now < self._pin_until}

    def status_line(self, now: float | None = None) -> str:
        s = self.state(now)
        why = " · ".join(s["causes"]) or "-"
        return ("mood=%s(%s I=%.2f) v=%+.2f a=%.2f c=%.2f 冷落=%d 静默=%s分 敏感=%.2f 开=%d%s | %s" % (
            s["mood"], s["label"], s["intensity"], s["v"] - 0, s["a"], s["c"],
            s["streak_ignored"], int(s["silence_min"]), s["sens"],
            int(s["enabled"]), " [钉住]" if s["pinned"] else "", why))

    def guide_block(self, now: float | None = None) -> str:
        """挂在主动搭话那句"内心提示"后面的心情段。绝不进对话日志。"""
        now = now or time.time()
        if not self.enabled:
            return ""
        with self._lock:
            m = self.mood
            if m == "calm" and self.intensity < 0.20:
                return ("\n【你此刻的心情】挺平常的, 就像平时在他旁边那样随口一句。\n"
                        "  心情只渗在语气里, 不许自报情绪, 也不许提自己是 AI。\n")
            spec = MOODS[m]
            why = " · ".join(w for _t, w in self.causes[-3:]) or "没什么来由, 就是这股劲儿"
            return ("\n【你此刻的心情】%s（强度 %.2f, 挺真实的, 不是设定）。\n"
                    "  为什么: %s\n"
                    "  这股心情怎么带进这句话: %s\n"
                    "%s"
                    % (self.label(now), self.intensity, why, spec["tone"],
                       MOOD_HARD))

    def tone_block(self, now: float | None = None) -> str:
        """日常对话的 system 底色: 短, 一行, 别抢人设的话。"""
        now = now or time.time()
        if not self.enabled:
            return ""
        with self._lock:
            m = self.mood
            if m == "calm" and self.intensity < 0.20:
                return ""
            spec = MOODS[m]
            why = " · ".join(w for _t, w in self.causes[-2:]) or "没来由"
            return ("【你今天的心情】%s（%s）。这股心情只影响你的语气、句子长短和用词, "
                    "不要声明它, 不要提 AI; %s 他心里不舒服时先接住他, 收起自己的小脾气。"
                    % (self.label(now), why, spec["tone"]))

    def tails(self, now: float | None = None) -> list:
        with self._lock:
            return list(TAILS.get(self.mood if self.enabled else "calm", []))

    def flavor(self, text: str, now: float | None = None) -> str:
        """模型没给话时, 本地兜底句也得带她此刻的腔调。"""
        text = str(text or "").strip()
        if not text or not self.enabled:
            return text
        tail = self.pick_tail(now)
        if not tail:
            return text
        body = text.rstrip("。！？!?… ")
        return (body + tail)[:110]

    def pick_tail(self, now: float | None = None) -> str:
        pool = self.tails(now)
        return random.choice(pool) if pool else ""

    def poke_reply(self, now: float | None = None) -> str:
        """他戳她一下时她会应的那一声; 平静时给空串, 由调用方走原来的台词池。"""
        if not self.enabled:
            return ""
        now = now or time.time()
        self.push("poke", now=now)
        with self._lock:
            pool = list(POKE_LINES.get(self.mood, []))
        if not pool:
            return ""
        return random.choice(pool)

    def gap_scale(self, now: float | None = None) -> float:
        """这股心情下的下-一句间隔倍率(<1 更想找他, >1 想自己待着)。"""
        if not self.enabled:
            return 1.0
        with self._lock:
            g = float(MOODS[self.mood]["gap"])
        return _clamp(g, 0.6, 2.0, 1.0)

    def topic_bias(self, now: float | None = None) -> dict:
        if not self.enabled:
            return {}
        with self._lock:
            return dict(MOODS[self.mood]["bias"])

    def news_flavor(self, title: str, now: float | None = None) -> None:
        """见闻里那条新闻本身是好是沉, 也会影响她一句(只推事件, 不评论)。"""
        t = str(title or "")
        hit, _ = _scan(t, NEG_NEWS_PAT)
        if hit:
            self.push("news_bad", detail=t[:24], now=now)
            return
        hit, _ = _scan(t, POS_PAT)
        if hit:
            self.push("news_good", detail=t[:24], now=now)


# -------------------------------------------------------------- 语气硬约束
MOOD_HARD = (
    "  心情只渗在语气和用词里: 不许自报「我很委屈」「我生气了」, 不许说自己没有真的情绪,"
    " 也不许提 AI;\n"
    "  什么心情都不许辱骂、威胁、翻旧账、数落他、拿灾情或政治泄愤, 不许提自伤;\n"
    "  他心里明显不舒服(刚说累/烦/挨批/生病)时, 一律先接住他, 收起自己的小脾气;\n"
    "  闹情绪也绝不省掉该提醒他的事(电量见底、盘快满这类), 只是换个说法。\n")

# ------------------------------------------------------------ 他说了什么语气
SCOLD_PAT = ["闭嘴", "别吵", "别说话", "安静点", "少说两句", "吵死", "烦人",
             "你真烦", "讨厌", "滚吧", "快滚", "你闭", "别理我", "不用你说"]
STRESS_PAT = ["好累", "累死", "累得", "没睡", "熬夜", "熬到", "加班", "困死",
              "头疼", "头痛", "肚子疼", "生病", "感冒", "难受", "发烧", "没吃饭",
              "挨批", "被骂", "挨骂", "压力大", "焦虑", "烦死", "烦了", "崩溃",
              "心态爆", "emo", "不想活", "没劲", "无聊透", "白干", "又返工",
              "改不完", "修不好", "跑不通", "挂了", "宕机", "丢了", "删错了",
              "来不及", " deadline", "催我"]
SAD_PAT = ["难过", "想哭", "哭了", "难受", "不开心", "心情差", "心情不好",
           "失恋", "分手", "去世", "走了", "家里人", "吵架", "委屈", "郁闷"]
LAUGH_PAT = ["哈哈", "哈哈哈", "笑死", "233", "2333", "hhh", "笑我了",
             "有点逗", "挺好笑", "乐死"]
PRAISE_PAT = ["你真棒", "真厉害", "可爱", "好乖", "说得对", "还得是你",
              "谢谢你提醒", "多亏你", "幸好有你", "你提醒得对", "不错啊你"]
THANKS_PAT = ["谢谢", "多谢", "辛苦你", "麻烦你了", "谢了"]
DONE_PAT = ["搞定了", "做完了", "终于好", "通过了", "过了", "上线了", "修好了",
            "绿了", "成了", "交付了", "发出去了", "写完了", "考完了"]
WARM_PAT = ["今天还行", "挺好的", "不错", "开心", "舒服", "有精神", "心情好"]
POS_PAT = ["好消息", "突破", "夺冠", "拿下", "成功", "上线", "开源", "涨",
           "创纪录", "第一", "获奖"]
NEG_NEWS_PAT = ["去世", "遇难", "地震", "爆炸", "事故", "伤亡", "确诊", "疫情",
                "召回", "下架", "泄露", "被诉", "处罚", "倒闭", "裁员", "亏损",
                "洪", "灾", "袭击", "冲突", "判决", "逮捕"]


def _scan(text: str, words) -> tuple:
    low = str(text or "").lower()
    for w in words:
        if w.lower() in low:
            return True, w
    return False, ""


def sentiment(text: str) -> list:
    """从他这句话里读出语气 -> [(事件 key, 填进缘由的 detail), ...]。

    只判语气不判内容: 拿不准就当普通问话, 宁可少判也别误判成"他在骂她"。
    """
    s = str(text or "").strip()
    if not s:
        return []
    out = []
    hit, w = _scan(s, SCOLD_PAT)
    if hit:
        out.append(("user_scold", "他说了「%s」" % _short(s)))
        return out                       # 被嫌弃这件事优先, 后面不再叠别的
    hit, w = _scan(s, STRESS_PAT)
    if hit:
        out.append(("user_stress", "说了「%s」" % _short(s)))
    hit, w = _scan(s, SAD_PAT)
    if hit:
        out.append(("user_sad", "说了「%s」" % _short(s)))
    hit, w = _scan(s, PRAISE_PAT)
    if hit:
        out.append(("user_praise", _short(s)))
    hit, w = _scan(s, LAUGH_PAT)
    if hit:
        out.append(("user_laugh", _short(s)))
    hit, w = _scan(s, THANKS_PAT)
    if hit and not any(k == "user_praise" for k, _ in out):
        out.append(("user_thanks", _short(s)))
    hit, w = _scan(s, DONE_PAT)
    if hit:
        out.append(("user_done", _short(s)))
    hit, w = _scan(s, WARM_PAT)
    if hit and not out:
        out.append(("user_warm", _short(s)))
    return out


def _short(s: str, n: int = 14) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:n] + ("…" if len(s) > n else "")


def _log(msg: str) -> None:
    try:
        import launcher as _L
        _L.log(msg)
    except Exception:  # noqa: BLE001 - 日志本身不能成为问题
        pass