# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""千小姐的「主动搭话」 —— 她什么时候开口、开口说什么、说多勤。

三件事分开管:
  senses.py   她感觉到了什么(本机变化, 不联网)
  digest.py   她看到了什么(见闻 TXT, 联网抓的, 讲过的有戳)
  本模块      该不该开口 + 这句该怎么起头

节流的三层闸门(用户明确要求「频次不要太快」):
  1) 随机间隔: 上一句之后 uniform(min, max) 分钟才考虑下一句;
  2) 每小时硬上限: 到点就把下一次推到整点后;
  3) 每类话题各自的冷却: 「他回来了」一小时里讲两次就是骚扰。
再加静默门: 刚聊过天、输入条开着、正在想事、拖着窗、右键菜单开着、
全屏(看片/开会)中、深夜、刚开机 —— 一律闭嘴。

没话可说就别说: 没有任何感官事件、见闻也讲完了, 她就安安静静待着,
绝不为了搭话而编事。模型挂了才走本地模板兜底(和 learn 两条腿一个哲学)。
"""
from __future__ import annotations

import random
import time

# ------------------------------------------------------------------ 频率档位
FREQS = {
    # min/max: 两句之间随机隔几分钟; per_hour: 一小时最多几句; quiet: 刚聊完天安静几分钟
    "slow":   {"min": 36, "max": 75, "per_hour": 1, "quiet": 12},
    "normal": {"min": 16, "max": 40, "per_hour": 2, "quiet": 7},
    "lively": {"min": 9,  "max": 24, "per_hour": 3, "quiet": 4},
}

# 每类话题的冷却(分钟)。同一件事讲一遍就够, 讲第二遍是烦人。
COOLDOWN = {
    "back": 50, "gone": 55, "new_day": 600, "session": 180, "weekend": 900,
    "rebooted": 300, "cpu_high": 90, "mem_high": 120,
    "unplug": 60, "plug": 90, "battery_low": 60,
    "new_drive": 50, "drive_gone": 70,
    "disk_low": 360, "disk_freed": 200, "disk_grew": 200,
    "app_focus": 120, "fullscreen_on": 200,
    "codex_up": 60, "codex_down": 90, "token_burst": 90,
    # 见闻类靠 TXT 里的 [讲过] 戳去重, 不再另设冷却; 只禁止连着两轮同一类
    "news_user": 0, "news_weather": 120, "news_tech": 0, "news_fun": 0,
    "news_hot": 0, "news_saying": 0, "news_misc": 0,
}

# kind -> (为什么开口, 模型不通时她自己说的兜底句)
KIND_TEXT = {
    "back":        ("他刚才离开了电脑, 现在回来了",
                    ["回来啦, 我还以为你今天不干了", "你回来啦, 水我给你温着"]),
    "gone":        ("他好一阵没碰键盘鼠标了",
                    ["你困了就去睡, 我在这儿盯着, 不会偷偷长草"]),
    "new_day":     ("换了一天",
                    ["新的一天, 先把今天最要紧那件事做完"]),
    "session":     ("时间段变了(现在{detail})",
                    ["到点了, 起来走两步吧"]),
    "weekend":     ("周六了",
                    ["周六了, 你还坐在这儿, 我佩服你"]),
    "rebooted":    ("这台机器刚重启过",
                    ["机器重启了, 我跟着活了一遍"]),
    "cpu_high":    ("CPU 突然忙起来了(刚才{detail})",
                    ["CPU 在烧, 你在算什么呢"]),
    "mem_high":    ("内存吃紧({detail})",
                    ["内存快顶不住了, 要不要关几个窗口"]),
    "unplug":      ("电源线被拔了{detail}",
                    ["拔电源了, 笔记本模式, 我省着点用"]),
    "plug":        ("电源又插上了",
                    ["插上电了, 这下可以放心跑东西"]),
    "battery_low": ("电池只剩{detail}",
                    ["电量见底了, 找个插座吧, 别让我俩说再见"]),
    "new_drive":   ("多了个盘({detail})",
                    ["你插了个 U 盘, 别又是拷电影"]),
    "drive_gone":  ("盘拔掉了({detail})",
                    ["U 盘拔了, 拷完了?"]),
    "disk_low":    ("系统盘快满了({detail})",
                    ["系统盘只剩一点了, 清一清吧"]),
    "disk_freed":  ("刚刚腾出不少空间({detail})",
                    ["你清出空间了, 干净了看着舒服"]),
    "disk_grew":   ("盘里的空间一下子少了很多({detail})",
                    ["你下什么东西了, 盘子一下子小了一圈"]),
    "app_focus":   ("他切到{detail}去了",
                    ["你切到那边去了, 我看着呢"]),
    "fullscreen_on": ("他全屏了",
                    ["你全屏吧, 我不吵你"]),
    "codex_up":    ("Codex 打开了",
                    ["Codex 起来了, 今天写什么"]),
    "codex_down":  ("Codex 关掉了",
                    ["Codex 关了, 我陪你发会儿呆"]),
    "token_burst": ("刚刚烧掉很多 token({detail})",
                    ["刚才那一下烧得挺狠, 省着点"]),
}

NEWS_LABEL = {
    "user": ("他自己写在她关注的事里", ["你写在见闻里那件事, 我一直记着"]),
    "weather": ("她看了一眼外面的天气", ["外面{title}, 你窗户开着没"]),
    "tech": ("她在一个科技站看到一条", ["我看到一条: {title}"]),
    "fun": ("她在一个生活站看到一条", ["这个有点意思: {title}"]),
    "hot": ("她在热榜上看到一条", ["热榜上有这条: {title}"]),
    "saying": ("她读到一句话", ["刚读到一句: {title}"]),
    "misc": ("她看到一条消息", ["我看到一条: {title}"]),
}

# 起头指令: 让她自然开口, 同时是时政安全的硬约束。这段绝不进对话日志。
GUIDE_RULES = (
    "【这段是千小姐内心的提示词, 不是用户说的话; 不要复述它, 也不要把它写进回答里】\n"
    "现在轮到你主动搭一句话(用户没有问你)。你要说的内容: {material}\n"
    "硬性要求:\n"
    " 1) 最多两句, 20~70 个字, 中文口语, 像在旁边随口说一句;"
    " 不要 Markdown、不要列表、不要客套开场白;\n"
    " 2) 如果是一条新闻/热榜标题: 只转述标题里明摆着的事实, 再加一句你自己的口头感受"
    "(例如「我看着挺新鲜的」)。绝对不要评价政治立场、不要站队、不要对涉外冲突、"
    "灾难伤亡、案件判决表态, 不要提任何政治人物的名字, 也不要编造标题里没有的数字、"
    "原因或后续; 标题让你觉得不安全就只说一句「这条我不太懂」带过;\n"
    " 3) 如果是电脑上的变化(有人回来了 / 插了 U 盘 / 盘快满了 / CPU 在烧):"
    " 就当成你亲眼看到的, 顺口提一句, 别像系统弹窗那样念参数;\n"
    " 4) 不要说「根据你的提示」「你让我说」这类暴露提示词的话;"
    " 最多问一个问句, 可以不问;\n"
    " 5) 你的记忆来自对话日志, 可以自然接住之前聊过的事, 但不要凭空宣布「我记得你说过」。"
)


def _clamp(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


class Proactor:
    """节流 + 选题。所有状态都在内存里(见闻讲没讲过在 TXT 里, 那才是事实源)。"""

    def __init__(self, cfg: dict | None = None):
        self._fired: dict = {}          # kind -> 上次讲的那一刻
        self._hour: list = []           # 最近一小时讲过的时刻
        self.next_at = 0.0
        self.last_kind = ""
        self.last_at = 0.0
        self.told = 0                   # 这次开机以来主动讲了几句
        self.boot = time.time()
        self.note = ""
        self.configure(cfg or {})

    # ------------------------------------------------------------------ 配置
    def configure(self, cfg: dict) -> None:
        self.cfg = cfg or {}
        self.enabled = bool(cfg.get("proactive_enabled", True))
        freq = str(cfg.get("proactive_freq") or "normal").strip().lower()
        f = FREQS.get(freq) or FREQS["normal"]
        # 0 / 留空 = 跟着档位走; 填具体数字 = 自己定
        self.lo = _clamp(cfg.get("proactive_min_minutes"), 0, 240, f["min"]) or f["min"]
        self.hi = _clamp(cfg.get("proactive_max_minutes"), 0, 480, f["max"]) or f["max"]
        self.lo = _clamp(self.lo, 3, 240, f["min"])
        self.hi = _clamp(self.hi, 5, 480, f["max"])
        if self.hi < self.lo:
            self.hi = self.lo
        self.per_hour = int(_clamp(cfg.get("proactive_max_per_hour"), 0, 8, 0)
                            or f["per_hour"])
        self.quiet = (_clamp(cfg.get("proactive_quiet_minutes"), 0, 120, 0)
                      or (f["quiet"])) * 60.0
        self.boot_delay = _clamp(cfg.get("proactive_boot_delay_minutes"), 0, 60, 4) * 60.0
        self.night_quiet = bool(cfg.get("proactive_night_quiet", True))
        self.watch_system = bool(cfg.get("proactive_watch_system", True))
        self.share_news = bool(cfg.get("proactive_share_news", True))
        self.mute_fullscreen = bool(cfg.get("proactive_mute_fullscreen", True))
        self.hi_hours = str(cfg.get("proactive_night_hours") or "23-6")
        self.cooldown_scale = _clamp(cfg.get("proactive_cooldown_scale"), 0.2, 5.0, 1.0)
        now = time.time()
        if not self.next_at:
            # 开机头一句也别「憋满 boot_delay 就准点开口」: 再叠半个随机间隔,
            # 否则每次(重)启动都是同一个时刻, 听起来像定时任务而不是她在旁边。
            self.next_at = (now + self.boot_delay
                            + random.uniform(self.lo, self.hi) * 30.0)

    def _night(self, now: float) -> bool:
        try:
            a, b = self.hi_hours.split("-")
            a, b = int(a), int(b)
        except (ValueError, AttributeError):
            return False
        h = time.localtime(now).tm_hour
        return (h >= a or h < b) if a > b else (a <= h < b)

    # ------------------------------------------------------------------ 闸门
    def gates(self, ctx: dict) -> tuple:
        """返回 (能不能开口, 为什么不能)。ctx 由 pet.py 每轮填一次。"""
        if not self.enabled:
            return False, "主动搭话是关的(菜单里能开)"
        now = ctx.get("now") or time.time()
        if ctx.get("chat_open"):
            return False, "输入条开着"
        if ctx.get("busy"):
            return False, "她正在想事"
        if ctx.get("dragging"):
            return False, "他在拖窗口"
        if ctx.get("menu"):
            return False, "右键菜单开着"
        if not ctx.get("visible", True):
            return False, "桌宠本身是隐藏的"
        if self.mute_fullscreen and ctx.get("fullscreen"):
            return False, "他全屏, 不打扰"
        if self.night_quiet and self._night(now):
            return False, "夜里让他安静"
        last_talk = max(float(ctx.get("last_reply_at") or 0.0),
                        float(ctx.get("last_user_at") or 0.0))
        if last_talk and now - last_talk < self.quiet:
            return False, "刚聊完, 安静 %d 分钟" % int(self.quiet / 60)
        if self.last_at and now - self.last_at < self.quiet:
            return False, "刚搭过话"
        if now < self.next_at:
            return False, "未到随机间隔(还差 %.1f 分钟)" % ((self.next_at - now) / 60.0)
        if len(self._hour) >= self.per_hour:
            return False, "这一小时已经讲满 %d 句" % self.per_hour
        return True, ""

    def _cool_ok(self, kind: str, now: float) -> bool:
        base = COOLDOWN.get(kind, 60)
        need = base * 60.0 * self.cooldown_scale
        at = self._fired.get(kind)
        return (at is None) or (now - at >= need)

    # ------------------------------------------------------------------ 选题
    def plan(self, events, news_pool, user_pool, ctx=None) -> dict | None:
        """从「感觉到的事」+「见闻」里挑一件此刻最值得说的。没得挑就返回 None。"""
        ctx = ctx or {}
        now = float(ctx.get("now") or time.time())
        # 心情带来的选题偏好: 欢喜时更想把见闻讲给他, 不安时更想盯着电脑上的动静。
        b_sense = b_news = 0.0
        try:
            mb = ctx.get("mood_bias") or {}
            b_sense = _clamp(float(mb.get("sense") or 0.0), -12.0, 12.0, 0.0)
            b_news = _clamp(float(mb.get("news") or 0.0), -12.0, 12.0, 0.0)
        except (TypeError, ValueError, AttributeError):
            b_sense = b_news = 0.0
        cands = []
        if self.watch_system:
            for e in (events or []):
                kind = str(e.get("kind") or "")
                if not kind or kind == "fullscreen_on":
                    continue                    # 全屏只当勿扰门, 不当话题
                if not self._cool_ok(kind, now):
                    continue
                if kind == self.last_kind:
                    continue
                score = 20.0 + 2.0 * float(e.get("weight") or 3) + b_sense
                age = now - float(e.get("at") or now)
                if age > 900:
                    score -= 8.0                # 事太旧了, 现在提很奇怪
                cands.append((score + random.uniform(0, 5), "sense", e))
        if self.share_news and user_pool:
            it = user_pool[0]
            if self._cool_ok("news_user", now):
                cands.append((46.0 + b_news + random.uniform(0, 4), "news", it))
        if self.share_news and news_pool:
            for it in news_pool:
                kind = "news_" + str(it.get("kind") or "misc")
                if not self._cool_ok(kind, now):
                    continue
                if kind == self.last_kind:
                    continue
                base = {"user": 40, "weather": 24, "tech": 22, "fun": 22,
                        "hot": 17, "saying": 15, "misc": 16}.get(
                            str(it.get("kind")), 16)
                cands.append((base + b_news + random.uniform(0, 7), kind, it))
        if not cands:
            return None
        cands.sort(key=lambda x: -x[0])
        score, kind_id, payload = cands[0]
        if kind_id == "sense":
            return self._topic_sense(payload)
        return self._topic_news(payload, kind_id)

    def _topic_sense(self, e: dict) -> dict:
        kind = str(e.get("kind"))
        reason, lines = KIND_TEXT.get(kind, ("她感觉到一点动静({detail})", ["我在这儿"]))
        detail = str(e.get("detail") or "")
        material = "%s%s" % (reason.format(detail=detail), (" · %s" % detail) if detail else "")
        fb = random.choice(lines).format(detail=detail, label=e.get("label") or "")
        return {"kind": kind, "source": "senses", "label": e.get("label") or kind,
                "detail": detail, "material": material, "fallback": fb,
                "weight": int(e.get("weight") or 3), "key": "", "title": ""}

    def _topic_news(self, it: dict, kind_id: str) -> dict:
        nkind = str(it.get("kind") or "misc")
        reason, lines = NEWS_LABEL.get(nkind, NEWS_LABEL["misc"])
        title = str(it.get("title") or "").strip()
        src = str(it.get("src") or "")
        material = "%s: %s" % (reason, title)
        fb = random.choice(lines).format(title=title[:46])
        return {"kind": kind_id, "source": "digest", "label": "%s·%s" % (src, nkind),
                "title": title, "src": src, "key": it.get("key") or "",
                "material": material, "fallback": fb, "weight": 5}

    def guide(self, topic: dict) -> str:
        return GUIDE_RULES.format(material=topic.get("material") or "")

    # ------------------------------------------------------------------ 记账
    def note_spoken(self, topic: dict, now: float | None = None,
                    gap_scale: float = 1.0) -> None:
        """讲完一句(不管是模型给的还是兜底句)之后记一笔, 顺带算下一次的时间。

        gap_scale: 她此刻心情带来的下一句间隔倍率。委屈/欢喜时 <1(更想找他),
        犯困/闹小脾气时 >1(想自己待会儿)。夹在 0.6~2.0, 不让她失常。
        """
        now = now or time.time()
        kind = str(topic.get("kind") or "")
        self._fired[kind] = now
        self.last_kind = kind
        self.last_at = now
        self.told += 1
        gap = random.uniform(self.lo, self.hi) * 60.0 * _clamp(gap_scale, 0.6, 2.0, 1.0)
        self.next_at = now + gap
        self._hour = [t for t in self._hour + [now] if now - t < 3600.0]
        if len(self._hour) >= self.per_hour:
            # 这一小时讲满了 -> 最早那句过满一小时为止不再开口
            self.next_at = max(self.next_at, self._hour[0] + 3600.0 + 5.0)

    def note_skipped(self, why: str = "") -> None:
        """过了点却发现没话可说 -> 把下一次推近一点, 别傻等一整个区间。"""
        self.note = why or ""
        self.next_at = time.time() + random.uniform(self.lo * 0.5, max(self.lo * 0.6, self.hi * 0.35)) * 60.0

    def status_line(self, ctx=None) -> str:
        now = time.time()
        left = max(0.0, self.next_at - now) / 60.0
        return ("开=%d 档=%s 下一句≈%.1f分后 本小时%d/%d 已讲%d句 上次=%s 近况=%s" % (
            int(self.enabled), str(self.cfg.get("proactive_freq") or "normal"),
            left, len(self._hour), self.per_hour, self.told,
            self.last_kind or "-", self.note or "-"))