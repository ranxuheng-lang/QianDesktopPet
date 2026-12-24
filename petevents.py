# 千小姐桌宠 · 事件 / 渲染 / 右键菜单 / IPC 外置层 (RXH@2026 v23: pet.py 拆分第二刀)。
#
# v22 第一刀搬的是"不碰窗口的纯函数"(petlayout.py: 主题色/字体/台词/气泡排版/立绘
# 兜底); 这一刀搬的是 Pet 类里最肥的几块实现: 每帧驱动 on_tick、鼠标点击/拖拽/右键/
# 热键那一族、渲染大件 build_base 与上屏 render、一维右键菜单 popup、IPC 泵 pump_ipc
# (含 _read_line / _ipc_reply)。
#
# 四条规矩:
#   1) pet.py 里原方法一个都不消失, 全部退化成 `return petevents.xxx(self, ...)` 的薄
#      委托 —— win32layer 那边 self.win.on_tick = self.on_tick 之类的绑定照旧成立;
#   2) self 的属性照旧走 self, 不强行纯化, 免得同一份状态搬出两个真相;
#   3) 原方法的 docstring 留在 pet.py 的门面上, 这儿只放实现;
#   4) chat / configui / digest / senses / study / tempai / _V17 / _CHAT_WHY 这些"pet.py
#      里带 try 的可选模块和失败原因串"不在本文件再 import 一遍(那是第二套结论):
#      pet.py 启动时 bind_host() 回填自己, 实现里 H = host() 之后写作 H.xxx。
from __future__ import annotations

import math         # RXH@2026 v23: on_tick 的呼吸浮动
import random      # RXH@2026 v23: 本地台词池(_poke_local_line)
import select      # RXH@2026 v23: 收包等待(pump_ipc)
import sys         # RXH@2026 v23: host() 兜底取 sys.modules["pet"]
import time
import qianlife as life
import traceback   # RXH@2026 v23: on_tick 里渲染失败那行日志栈

from PIL import Image, ImageDraw, ImageFilter   # RXH@2026 v23: build_base/render 的画布三件套

import ccusage             # RXH@2026 v23: HUD 数字的紧凑写法
import launcher as L       # RXH@2026 v23: 日志 / settings / MENU_PATH
from petlayout import (    # RXH@2026 v23: v22 第一刀的产出, 按需取用
    INK, LAV, WHITE, DIM, GOLD, RED,
    _MEASURE,
    font, split_compact, text_runs,
    PHRASES_IDLE, PHRASES_HEAVY, PHRASES_EMPTY,
    PHRASES_PET,                              # RXH@2026 v26: 抚摸分段台词(投喂/猜心情在 pet 门面里用)
    snap_anchor,                              # RXH@2026 v30: 松手贴边(纯函数)
    HOTKEY_CHAT, HOTKEY_DETAIL, HOTKEY_HIDE,   # RXH@2026 v31
    BUBBLE_LINE_H, BUBBLE_MAX_LINES,
    fit_text, wrap_text, bubble_metrics, draw_bubble, alpha_rects,
)
import contextlib

HOST = None    # RXH@2026 v23: pet.py 导入时回填的宿主模块


def bind_host(mod):
    """RXH@2026 v23: 记下宿主 pet 模块, 搬来的实现照旧读它那一份运行时全局。"""
    global HOST
    HOST = mod


def host():
    """RXH@2026 v23: 取宿主模块; 万一没回填(单测本模块), 按名字补一次。"""
    if HOST is None:
        bind_host(sys.modules.get("pet") or __import__("pet"))
    return HOST


# ==================================================================== 事件处理


# -------------------------------------------------------------- 事件 · 每帧驱动
# RXH@2026 v23: 自 pet.py 的 Pet.on_tick 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_tick(self):
    self._frame += 1
    now = time.time()
    self.pump_ipc()
    self.pump_chat()
    self.pump_config()          # 配置面板: 收改动 / 回灌现值, 不阻塞
    self.pump_v17()             # 副业后台读数落地: 只写缓存 / 只说一句话
    self.pump_proactive_reply()  # 上一句搭话/现编有结果了就这一刻开口
    self.pump_review()          # 审核窗的按钮动作(主线程照样不碰 tkinter)
    self.pump_route_watch()     # RXH@2026 v21: 连着谁的模型变了, 她轻声提一句(内部限频)
    if self._frame % 10 == 0:
        self.maybe_reload_cfg()
        life.daily.tick(self)
        life.work.tick(self)
        self.poll_log()               # 对话日志被手改 -> 记忆跟着热同步(约 1 秒一轮)
        self.poll_learn()             # 学习档案改了/学完了 -> 重新认识你 + 播报
        self.poll_proactive()         # 感受到动静/有见闻 -> 要不要主动搭一句
        self.poll_v17()               # 约 30 秒刷一轮十个读数(内部自己节流)
        # RXH@2026 v26: 活物层也走这一档节流 —— 养成值随时间走 + 键鼠陪伴换档。
        try:
            if getattr(self, "raiser", None) is not None:
                _rl = self.raiser.tick(now)
                if _rl and now > self.phrase_until and self.talk_allow("raising"):
                    self.talk_note()
                    self.sound("pet")
                    self.say(_rl, 7.0)
        except Exception as exc:
            L.report_fault("养成更新",exc)
        try:
            self.companion_note()
        except Exception as exc:
            L.report_fault("陪伴更新",exc)
        # ---- RXH@2026 v27: 日常关怀(提醒) / 今日小结 / 连击里程碑 ----
        try:
            self.v27_note()
        except Exception as exc:
            L.report_fault("提醒与小结",exc)
    # RXH@2026 v27 收尾: "动一动"微动作层已下线 —— 每帧轮询会把 dirty 点亮,
    # 拖动窗口时立绘被反复重建, 手感发飘。呼吸浮动(下面那段)保留, 它与拖动不冲突。
    # 呼吸浮动
    amp = 2.0 * self.scale
    self.bob = int(round(math.sin((now - self.t0) / 1.15) * amp))
    # RXH@2026 v26: 落地弹跳 —— 阻尼谐振叠在呼吸上, 只挪窗口不重建渲染。
    # FIXDRAG20261215 —— "乱窜 + 直接消失"的元凶就在这三行:
    #   步长写死 bt=0.12, 注释还说"和 tick_ms 对齐", 但 pet.py 跑的是
    #   run_message_loop(pet.win, tick_ms=80)。对 k=260/c=13 的弹簧做显式半隐式
    #   欧拉, dt=0.12 早就越过稳定极限, 每帧振幅约 ×3.5 发散:
    #     13 -> 45 -> 157 -> 545 -> 1887 -> 6541 -> ... px
    #   bob = 呼吸 + 这个发散的 _bounce, 而 bob 直接加在 win.move 的 y 上:
    #   松手瞬间她先疯狂上下乱窜, 几帧后 bob 冲到 10^200 像素 —— 人直接跑出屏幕
    #   = "有时候还会直接消失"。home 自始至终没错, 所以重启又"好了"。
    #   收敛判据 |x|<0.35 在发散轨道上永远不成立, 因此它既停不下来也拦不住。
    #   现在改成: 按真实经过时间积分, 内部切 1/60 定步长(与帧率无关、必定收敛),
    #   并给弹跳幅度硬封顶(不超过立绘高的 1/3), 绝不可能再把她弹出屏幕。
    try:
        if getattr(self, "_bounce", 0.0) or getattr(self, "_bounce_v", 0.0):
            last = getattr(self, "_bounce_t", None)
            gap = 0.08 if last is None else float(now) - float(last)
            self._bounce_t = float(now)
            if gap < 0.0 or gap > 0.5:                 # 时钟回跳 / 长卡顿: 按一帧算
                gap = 0.08
            step = 1.0 / 60.0
            for _ in range(max(1, min(16, int(round(gap / step))))):
                self._bounce_v += (-260.0 * self._bounce - 13.0 * self._bounce_v) * step
                self._bounce += self._bounce_v * step
            lim = max(18.0, 0.30 * max(1, int(self.char_h)))
            if self._bounce > lim or self._bounce < -lim:
                self._bounce = max(-lim, min(lim, self._bounce))
                self._bounce_v *= 0.30
            if abs(self._bounce) < 0.35 and abs(self._bounce_v) < 2.0:
                self._bounce = 0.0
                self._bounce_v = 0.0
            self.bob = int(round(self.bob + self._bounce))
    except Exception:                    # noqa: BLE001
        self._bounce = 0.0
        self._bounce_v = 0.0
    if not self.dragging:
        self.win.move(self.home[0], self.home[1] + self.bob)
    # 只在 Codex 运行时显示
    if now - self.last_codex_check > 6.0:
        self.last_codex_check = now
        if self.cfg.get("only_when_codex_running", True):
            try:
                up = L.codex_running()
            except Exception:  # noqa: BLE001
                up = True
            if up != self.codex_up:
                self.codex_up = up
                self.win.set_visible(up and not self.manual_hidden)
                self.dirty = True
        elif not self.codex_up:
            self.codex_up = True
            self.win.set_visible(not self.manual_hidden)
            self.dirty = True
    if self.floats or (self.phrase and now < self.phrase_until):
        self.dirty = True
    # 等回复时卡片上那三个点要动; 挂够时间自动收起来也得重画一次
    card = self.chat_card_shown()
    if card and self.chat is not None and self.chat.is_busy():
        self.dirty = True
    if card != getattr(self, "_card_shown", False):
        self._card_shown = card
        self.dirty = True
    if now > self.phrase_until and self.phrase:
        self.phrase = ""
        self.dirty = True
    self.maybe_chatter()
    if getattr(self,"home40",None):self.home40.step(self)
    if getattr(self,"face35",None):
        try:
            self.face35.advance(self)
        except Exception as exc:
            L.log("动态状态异常，退回原画 %r" % exc)
            self.face35=None
            self.dirty=True
    if self.dirty and self.win.visible and not self.dragging:
        self.dirty = False
        try:
            self.render()
        except Exception as exc:  # noqa: BLE001
            L.log("渲染失败: %r\n%s" % (exc, traceback.format_exc()))


# -------------------------------------------------------------- 事件 · 左键戳一下
# RXH@2026 v23: 自 pet.py 的 Pet.on_click 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_click(self, x, y, held=0.0):
    now = time.time()
    # RXH@2026 v26: 按住再松手 = 抚摸; 两秒内连戳三下也算(手一直贴在她身上)。
    try:
        need = float(self.cfg.get("pet_hold_sec", 0.8) or 0.8)
    except (TypeError, ValueError):
        need = 0.8
    hist = [tt for tt in getattr(self, "_click_hist", []) if now - tt <= 2.0]
    if float(held or 0.0) >= need or len(hist) >= 2:
        self._click_hist = []
        return self._pet_now()
    if life.touch(self,x,y):
        return True
    hist.append(now)
    self._click_hist = hist
    self.sound("poke")
    self.recap_note("pokes", 1)         # RXH@2026 v27: 他戳了她一下, 记一笔
    # 他戳一下, 她先按当下的心情应一声; 平静时留空, 走原来的随机台词池
    local = self._poke_local_line()
    # v18: 连着 CC Switch 就照着此刻的真实环境现编一句(活儿全扔后台线)
    if self.pokeai_ask(local):
        return True
    self.say(local, 4.0)
    return True


# -------------------------------------------------------------- 事件 · 备好本地台词
# RXH@2026 v23: 自 pet.py 的 Pet._poke_local_line 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def _poke_local_line(self) -> str:
    line = life.stage.local_line(self)
    if line:
        return line
    if self.mood is not None:
        try:
            line = str(self.mood.poke_reply() or "")
        except Exception as exc:  # noqa: BLE001
            L.log("被戳的心情失败: %r" % (exc,))
    if line:
        return line
    r = self.report
    # RXH@2026 v26: 装了人设包就用包里的台词, 没有才回落到代码里那三组
    if r is not None and r.ok and r.total_tokens:
        pool = self._pool("heavy", PHRASES_HEAVY) if r.total_tokens > 8_000_000 \
            else self._pool("idle", PHRASES_IDLE)
    else:
        pool = self._pool("empty", PHRASES_EMPTY)
    return random.choice(list(pool))


# -------------------------------------------------------------- 事件 · 摸头(v26)
def _pet_now(self) -> bool:
    """按住/连点算抚摸: 20 秒内接着摸, 台词从"咦"一路走到"摸够了没有"。"""
    now = time.time()
    stage = self._pet_stage + 1 if now <= getattr(self, "_pet_until", 0.0) else 1
    stage = min(stage, len(PHRASES_PET))
    self._pet_stage = stage
    self._pet_until = now + 20.0
    if stage >= len(PHRASES_PET):        # 摸到头了, 冷一阵再从头算
        self._pet_stage = 0
        self._pet_until = now + 45.0
    stage=life.stage.stage_of(self)
    if stage:
        stage.stop()
    self._reaction = ("head", time.monotonic())
    self.sound("pet")
    try:
        if self.mood is not None:
            self.mood.push("petted")
    except Exception:                    # noqa: BLE001
        pass
    try:
        if getattr(self, "raiser", None) is not None:
            self.raiser.pet()
    except Exception:                    # noqa: BLE001
        pass
    self.say(random.choice(self._pool("pet", PHRASES_PET[stage - 1])), 5.0)
    self.dirty = True
    return True


# -------------------------------------------------------------- 事件 · 拖拽开始
# RXH@2026 v23: 自 pet.py 的 Pet.on_drag_start 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_drag_start(self):
    # during a drag we only re-blit the cached surface, never rebuild
    self.dragging = True
    self.bob = 0
    # FIXDRAG20261215: 呼吸浮动期间窗口正停在 home+bob 上。不把 home 对齐到窗口
    # 真实原点, 起手第一帧就把 bob(±2*scale) 当成位移量吃进 home, 松手又跳回去。
    try:
        wp = getattr(self.win, "pos", None)
        if wp and len(wp) >= 2:
            self.home = [int(wp[0]), int(wp[1])]
    except Exception:                # noqa: BLE001
        pass
    # FIXDRAG20261215: 告诉底层"拖的是这个人, 不是这幅画布"
    try:
        lay = self.layout
        self.win._drag_hold = (int(self.char_w), int(self.char_h),
                              int(lay[2]) if lay else 0,
                              int(lay[3]) if lay else 0)
    except Exception:                # noqa: BLE001
        try:
            self.win._drag_hold = None
        except Exception as exc:
            L.report_fault("petevents.on_drag_start", exc)
    self.char_anchor = None
    self._drag_pts = []                  # RXH@2026 v26: 落地弹跳要采样轨迹
    self._bounce = 0.0
    self._bounce_v = 0.0
    self.sound("drag")
    try:
        stage=life.stage.stage_of(self)
        if stage:
            stage.drag_frame(self)
    except Exception as exc:
        L.log("拖动姿态已回退 %r" % exc)


# -------------------------------------------------------------- 事件 · 拖拽移动
# RXH@2026 v23: 自 pet.py 的 Pet.on_drag_move 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_drag_move(self, nx, ny):
    # RXH@2026 v26: 记下最近几个轨迹点, 松手那一下好算她"掉"得多快
    try:
        pts = getattr(self, "_drag_pts", None)
        if pts is None:
            pts = self._drag_pts = []
        pts.append((time.time(), float(nx), float(ny)))
        if len(pts) > 6:
            del pts[0]
    except Exception:                    # noqa: BLE001
        pass
    self.home = [nx, ny]
    self.win.reposition(nx, ny)
    return True


# -------------------------------------------------------------- 事件 · 拖拽落地
# RXH@2026 v23: 自 pet.py 的 Pet.on_dragged 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_dragged(self, nx, ny):
    self.dragging = False
    self.home = [int(nx), int(ny)]
    try:                             # FIXDRAG20261215: 落点已定, 交还常规夹取
        self.win._drag_hold = None
    except Exception as exc:
        L.report_fault("petevents.on_dragged", exc)
    # RXH@2026 v26: 甩得越狠落地弹得越明显, 轻轻放下几乎不弹。
    try:
        if bool(self.cfg.get("bounce_enabled", True)):
            pts = getattr(self, "_drag_pts", None) or []
            if len(pts) >= 2:
                t0, _x0, y0 = pts[0]
                t1, _x1, y1 = pts[-1]
                dt = max(0.02, t1 - t0)
                vy = (y1 - y0) / dt                       # px/s, 向下为正
                self._bounce_v = max(-1400.0, min(1400.0, vy * 0.42))
                self._bounce_t = time.time()   # FIXDRAG20261215: 弹簧按真实时钟步进
    except Exception:                    # noqa: BLE001
        pass
    self._drag_pts = []
    self.sound("drop")
    life.stage.react(self,7,1.6)
    ox, oy = getattr(self, "quiet_off", (0, 0))
    if self.layout:                                    # 拖到哪就钉在哪
        _lw, _lh, lpx, lpy = self.layout
        # FIXDRAG20261215: 先把落点夹成"她在屏内", 再由她反推 home, 让
        # home / char_anchor / layout 当场三者自洽; 顺手把窗口按新落点贴回去,
        # 省掉松手到下一次 render 之间那一帧的错位。
        ax, ay, ar, ab = self.area
        fx = int(nx) + lpx + self.char_w // 2          # 脚底中点 x
        fy = int(ny) + lpy + self.char_h               # 脚底 y
        fy = max(ay + self.char_h, min(fy, ab))
        lo = ax - lpx
        fx = max(lo + self.char_w // 2,
                 min(fx, max(lo + self.char_w // 2, ar - lpx - self.char_w // 2)))
        # RXH@2026 v30: 松手贴边 —— 开关开着才吸; 只吸这一次, 不来回拉锯
        try:
            if bool(self.cfg.get("snap_on_release", False)):
                _m = max(8, min(200, int(self.cfg.get("snap_margin", 28) or 28)))
                fx, fy = snap_anchor(fx, fy, (ax, ay, ar, ab),
                                     self.char_w, self.char_h, _m)
        except Exception:                # noqa: BLE001 吸不上就照原样钉住
            pass
        self.char_anchor = (fx, fy)
        self.home = [fx - lpx - self.char_w // 2, fy - lpy - self.char_h]
        try:
            self.win.reposition(self.home[0], self.home[1])
        except Exception as exc:
            L.report_fault("petevents.on_dragged", exc)
    else:
        self.char_anchor = None
    self.cfg["pos"] = [int(self.home[0]) + ox, int(self.home[1]) + oy]  # 安静版原点
    L.save_settings(self.cfg)
    try:                              # 被搬来搬去, 她心里也有点起伏
        if self.mood is not None:
            self.mood.push("dragged")
    except Exception:  # noqa: BLE001
        pass
    self.dirty = True


# -------------------------------------------------------------- 事件 · 右键
# RXH@2026 v23: 自 pet.py 的 Pet.on_rclick 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_rclick(self, x, y):
    self.popup()


# -------------------------------------------------------------- 事件 · 全局热键
# RXH@2026 v23: 自 pet.py 的 Pet.on_hotkey 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def on_hotkey(self, hot_id):
    if hot_id == HOTKEY_CHAT:
        self.toggle_chat()
    elif hot_id == HOTKEY_DETAIL:
        self.toggle_detail_card()
    elif hot_id == HOTKEY_HIDE:                 # RXH@2026 v31: 一键隐身/现身
        self.manual_hidden = not bool(getattr(self, "manual_hidden", False))
        try:
            self.win.set_visible(not self.manual_hidden)
        except Exception as exc:
            L.report_fault("petevents.on_hotkey", exc)
        try:
            self.refresh_evt.set()
        except Exception as exc:
            L.report_fault("petevents.on_hotkey", exc)
        self.dirty = True
    return True


# ================================================================== 渲染 (RXH@2026 v23)


# -------------------------------------------------------------- 渲染大件 · 画布
# RXH@2026 v23: 自 pet.py 的 Pet.build_base 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def _draw_budget(d, s, x, xr, y, rep, budget, budget_h):
    ratio = min(1.0, rep.total_tokens / float(budget))
    bw = xr - x
    by = y + int(4 * s)
    d.rounded_rectangle([x, by, x + bw, by + int(6 * s)], int(3 * s),
                        fill=(255, 255, 255, 34))
    if ratio > 0:
        d.rounded_rectangle([x, by, x + max(2, int(bw * ratio)), by + int(6 * s)],
                            int(3 * s), fill=(GOLD if ratio < 0.8 else RED) + (255,))
    d.text((xr, by - int(1 * s)), "额度 %s%%  (%s / %s)" % (
        int(ratio * 100), ccusage.fmt_compact(rep.total_tokens),
        ccusage.fmt_compact(budget)),
        font=font(9 * s), fill=DIM + (210,), anchor="ra")
    y += budget_h
    return y


def _draw_raising(self, d, s, x, xr, y, raise_h):
    try:
        bb = self.raiser.bars() or {}
        lab = bb.get("label") or {}
        seg = (xr - x) / 3.0
        by = y + int(7 * s)
        for _i, _k in enumerate(("feed", "affinity", "spirit")):
            _v = max(0.0, min(100.0, float(bb.get(_k, 0.0))))
            sx = x + _i * seg
            sw = seg - int(7 * s)
            d.rounded_rectangle([sx, by, sx + sw, by + int(5 * s)],
                                int(2.5 * s), fill=(255, 255, 255, 34))
            if _v > 0:
                _col = (232, 150, 176) if _k == "affinity" else GOLD
                d.rounded_rectangle(
                    [sx, by, sx + max(2, int(sw * _v / 100.0)), by + int(5 * s)],
                    int(2.5 * s), fill=_col + (230,))
            d.text((sx, by - int(3 * s)), "%s %d" % (lab.get(_k, _k), int(_v)),
                   font=font(9 * s), fill=DIM + (205,), anchor="lb")
        y += raise_h
    except Exception:            # noqa: BLE001 养成条画不出来也不能不让她站着
        pass
    return y


def _draw_hourly(d, s, x, xr, y, rep, spark_h):
    y += int(3 * s)
    bars = list(rep.hourly) if (rep and rep.hourly) else [0] * 24
    if len(bars) < 24:
        bars = [0] * (24 - len(bars)) + bars
    bars = bars[-24:]
    mx = max(1, max(bars))
    base_y = y + spark_h - int(11 * s)
    d.line([(x, base_y + 1), (xr, base_y + 1)], fill=LAV + (70,), width=1)
    n = len(bars)
    slot = (xr - x) / float(n)
    bwid = max(1.0, slot - max(1.0, 1.4 * s))
    for i, v in enumerate(bars):
        hh = max(1, int(((v / mx) ** 0.55) * (base_y - y))) if v else 1
        bx = x + i * slot
        cur = i == n - 1
        d.rectangle([bx, base_y - hh, bx + bwid, base_y],
                    fill=(WHITE if cur else LAV) + (90 if not v else 255,))
    d.text(((x + xr) / 2, base_y + int(2 * s)),
           "峰值 %s / 小时" % ccusage.fmt_compact(mx),
           font=font(9 * s), fill=DIM + (170,), anchor="ma")
    d.text((x, base_y + int(2 * s)), "-24h", font=font(9 * s),
           fill=DIM + (150,), anchor="la")
    d.text((xr, base_y + int(2 * s)), "现在", font=font(9 * s),
           fill=DIM + (150,), anchor="ra")
    y += spark_h
    return y


def build_base(self):
    H = host()    # RXH@2026 v23: 读宿主 pet 的运行时全局(可选模块/失败原因串)
    s = self.scale
    cs = self._chat_scale()   # RXH@2026 v25: 对话明细卡跟着 chat_ui_scale 缩; HUD/气泡不吃它
    rep = self.report
    pad = int(16 * s)
    inner = int(14 * s)
    tail = int(9 * s)
    line_name = int(18 * s)
    line_big = int(38 * s)
    line_sub = int(17 * s)
    line_row = int(16 * s)
    show_hud = bool(self.cfg.get("show_hud", True))
    budget = int(self.cfg.get("budget_tokens", 0) or 0)
    ok = bool(rep and rep.ok)
    spark_h = int(34 * s) if (show_hud and self.cfg.get("show_sparkline", True)) else 0
    budget_h = int(16 * s) if (show_hud and budget and ok) else 0
    # RXH@2026 v26: 养成三值那一行(养成层没开就不占地方)
    raise_h = 0
    try:
        raise_h = int(21 * s) if (show_hud and getattr(self, "raiser", None) is not None
                                  and self.raiser.enabled) else 0
    except Exception:                    # noqa: BLE001
        raise_h = 0

    rows = []
    if show_hud and self.cfg.get("show_detail") and ok:
        rows.append("输入 %s · 输出 %s" % (ccusage.fmt_compact(rep.input_tokens),
                                        ccusage.fmt_compact(rep.output_tokens)))
        rows.append("缓存读 %s · 缓存写 %s" % (ccusage.fmt_compact(rep.cache_read),
                                          ccusage.fmt_compact(rep.cache_creation)))
        for m in rep.models[:4]:
            rows.append("%s  %s  $%.3f" % (m.model[:24], ccusage.fmt_compact(m.total),
                                        m.cost_usd))
    detail_h = (int(7 * s) + line_row * len(rows)) if rows else 0
    hud_h = 0
    if show_hud:
        hud_h = (int(9 * s) + line_name + line_big + line_sub + budget_h + raise_h
                 + spark_h + detail_h + int(11 * s))
    hud_w = max(int(292 * s), self.char_w + int(24 * s)) if show_hud else 0

    # ---- 对话卡片(补丁新增): 先把行数和高度量出来, 整张画布才好定尺寸
    name = self.cfg.get("name", "千小姐")
    chat_lines = []
    chat_w = chat_h = 0
    gut = int(30 * cs)          # RXH@2026 v25: 卡片的角色缩进/正文字号跟着对话缩放
    f_chat = font(11 * cs)
    row_c = int(16 * cs)        # RXH@2026 v25: 卡片自己的行高(线高 line_row/line_name 与 HUD 共用, 不能动)
    head_c = int(18 * cs)       # RXH@2026 v25: 卡片抬头行高
    if self.chat_card_shown():
        snap = self.snap or {}
        chat_w = max(int(300 * cs), hud_w, self.char_w + int(24 * cs))
        avail = max(int(60 * cs), chat_w - inner * 2 - gut)
        for role, txt, _ts in snap.get("rows") or []:
            label = "我" if role == "user" else ((name[:2] if name else "TA"))
            fill = DIM if role == "user" else WHITE
            for i, ln in enumerate(wrap_text(_MEASURE, txt, f_chat, avail,
                                             max_lines=4)):
                chat_lines.append((label if i == 0 else "", ln, fill))
        st = snap.get("state")
        if st == H.chat.STATE_THINKING:
            chat_lines.append(("", "正在看星盘" + "·" * (1 + int(time.time() * 2) % 3),
                               GOLD))
        elif st == H.chat.STATE_ERROR:
            for ln in wrap_text(_MEASURE, snap.get("error") or "没接上话", f_chat,
                                avail, max_lines=3):
                chat_lines.append(("", ln, RED))
        # ---- 联网来源(RXH@2026 v21): 最后一句是她说的、又带着出处, 就补两行小字
        # 只往 chat_lines 里加行: 卡片高度由 len(chat_lines) 自己长出来, 绘制段
        # 原样复用, 画布数学/坐标一律不碰。来源渲染绝不能拖垮主渲染。
        try:
            v21_src = (snap.get("web_sources") or [])
            v21_rows = snap.get("rows") or []
            if (v21_src and self.cfg.get("web_show_sources", True) and v21_rows
                    and v21_rows[-1][0] == "assistant"):
                try:
                    import websearch        # 兜法同 chat.py: 模块没带上就当没这两行
                except Exception:           # noqa: BLE001
                    websearch = None
                v21_lines = []
                if websearch is not None:
                    v21_lines = (websearch.format_sources(v21_src, max_lines=2,
                                                          max_chars=28) or [])[:2]
                for v21_i, v21_raw in enumerate(v21_lines):
                    v21_w = wrap_text(_MEASURE, str(v21_raw), f_chat, avail, max_lines=1)
                    v21_t = fit_text(_MEASURE, (v21_w[0] if v21_w else "").strip(),
                                     f_chat, avail)
                    if not v21_t:
                        continue
                    chat_lines.append(("来源" if v21_i == 0 else "", v21_t, DIM))
        except Exception:                   # noqa: BLE001
            pass
        chat_h = int(8 * cs) + head_c + row_c * len(chat_lines) + int(9 * cs)

    show_phrase = bool(self.phrase) and time.time() < self.phrase_until
    if show_phrase and not self.cfg.get("phrases", True):
        show_phrase = False
    bubble_lines, bubble_w, bubble_h, bubble_lh = [], 0, 0, int(BUBBLE_LINE_H * s)
    if show_phrase:
        # 常规 4 行封顶; 立绘很矮时按身高收紧(最少 2 行)
        cap = (self.char_h - int(10 * s)) // max(1, int(BUBBLE_LINE_H * s))
        bubble_lines, bubble_w, bubble_h, bubble_lh = bubble_metrics(
            self.phrase, s, max(2, min(BUBBLE_MAX_LINES, int(cap))))

    gap = int(8 * s)
    # HUD 的小尾巴只在它下面直接接立绘时才画, 中间夹了对话卡就收掉
    hud_tail = tail if (show_hud and not chat_h) else 0
    chat_block = (chat_h + tail) if chat_h else 0
    content_w = max(hud_w, chat_w, self.char_w)
    half = (content_w - self.char_w) // 2      # 面板比人物列多出来的半幅
    # 气泡比内容列还宽时把画布撑开: 立绘到画布右缘的距离不变, 再由 _apply_anchor
    # 反向挪窗口原点, 她说多长的话都不会被推位移。撑开量优先给左边(气泡右对齐在
    # 人物列上), 左边贴到屏幕边不够放就向右补 —— 不然贴边的时候 _clamp 会反过来
    # 把整幅立绘顶开, 那正是我们要治的病。
    need = max(0, bubble_w + int(8 * s) - content_w) if show_phrase else 0
    if need and self.char_anchor is not None and not self.dragging:
        home_base = (self.char_anchor[0] - pad - (content_w - self.char_w) // 2
                     - self.char_w // 2)
    else:
        home_base = self.home[0]
    left_extra = min(need, max(0, home_base - self.area[0]))
    right_extra = need - left_extra
    # 气泡抬到头顶上方（v13b）。
    # 以前气泡钉在立绘顶端, 立绘一矮(pet_height=180 -> 225px)两行字就整块糊在
    # 她脸上, 一开口人就没了。现在让画布向上长出 lift, 气泡落在头顶之上; 她脚底
    # 的锚点由 _apply_anchor 反推, 所以"开口"照样一步都不挪。头顶上方放不下
    # (她贴着屏幕顶)就退回老位置 —— 宁可不抬, 也绝不为了气泡把她整个人顶开。
    block_top = pad + hud_h + hud_tail + chat_block + gap
    if self.char_anchor is not None:
        head_room = self.char_anchor[1] - self.char_h - block_top - self.area[1]
    else:                                   # 开机第一帧: home[1] 就是窗口上缘
        head_room = self.home[1] - self.area[1]
    need_lift = bubble_h + int(10 * s) if show_phrase and bubble_lines else 0
    lift = need_lift if 0 < need_lift <= head_room else 0
    # 没抬起来才需要老规矩: 小立绘 + 长台词时气泡高出头顶, 画布往下补一点
    overhang = 0 if lift else (max(0, int(4 * s) + bubble_h - self.char_h)
                               if show_phrase else 0)
    w = pad + left_extra + content_w + right_extra + pad
    h = block_top + lift + self.char_h + overhang + pad
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    py = block_top + lift
    # 安静版画布(不挂对话卡、没在说话)的立绘偏移: settings 里的 pos 按这套存
    qx = pad + max(0, hud_w - self.char_w) // 2
    qy = pad + hud_h + (tail if show_hud else 0) + gap
    # 立绘钉死: 画布变宽后由 _pin_x 决定她落在画布哪儿, 面板在她身边平移
    px, self.home[0] = self._pin_x(w, pad + left_extra + half, qx, py - qy)
    self.quiet_home = [int(self.home[0]) + px - qx, int(self.home[1]) + py - qy]
    self.quiet_off = (px - qx, py - qy)
    card_box = [pad, pad, pad + hud_w, pad + hud_h]
    chat_top = pad + hud_h + hud_tail
    chat_box = [pad, chat_top, pad + chat_w, chat_top + chat_h]
    # 尾巴本来对准她; 面板为了迁就屏幕边缘挪开时, 尾巴贴着面板边往她那边倾
    mid_col = px + self.char_w // 2
    cx = int(max(card_box[0] + tail, min(mid_col, card_box[2] - tail)))
    ccx = int(max(chat_box[0] + tail, min(mid_col, chat_box[2] - tail)))

    # ---- 阴影
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds = ImageDraw.Draw(sh)
    if show_hud:
        off = int(3 * s)
        ds.rounded_rectangle([card_box[0] + int(2 * s), card_box[1] + off,
                              card_box[2] + int(2 * s), card_box[3] + off],
                             int(18 * s), fill=(0, 0, 0, 105))
    if chat_h:
        off = int(3 * s)
        ds.rounded_rectangle([chat_box[0] + int(2 * s), chat_box[1] + off,
                              chat_box[2] + int(2 * s), chat_box[3] + off],
                             int(16 * cs), fill=(0, 0, 0, 105))   # RXH@2026 v25: 卡片圆角跟着卡片缩
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(int(6 * s))))

    # ---- 卡片
    if show_hud:
        d.rounded_rectangle(card_box, int(18 * s), fill=INK + (232,),
                            outline=LAV + (255,), width=max(1, int(1.6 * s)))
        if hud_tail:
            d.polygon([(cx - int(9 * s), card_box[3] - 1),
                       (cx + int(9 * s), card_box[3] - 1),
                       (cx, card_box[3] + tail)], fill=INK + (232,))
            for k in (-1, 1):
                d.line([(cx + k * int(9 * s), card_box[3] - int(1 * s)),
                        (cx, card_box[3] + tail)], fill=LAV + (255,),
                       width=max(1, int(1.4 * s)))

        x = card_box[0] + inner
        xr = card_box[2] - inner
        y = card_box[1] + int(7 * s)
        d.text((x, y + line_name / 2), "%s · 最近 24 小时" % name,
               font=font(12 * s), fill=DIM + (255,), anchor="lm")
        if ok:
            d.text((xr, y + line_name / 2), "$%.4f · %d 次请求" % (rep.cost_usd,
                   rep.requests), font=font(11 * s), fill=GOLD + (235,), anchor="rm")
        y += line_name

        f_big = font(30 * s, bold=True, numeric=True)
        if rep is None:
            big, unit, sub = "···", "", "正在读取 CC Switch 数据…"
        elif not ok:
            big, unit, sub = "N/A", "", rep.error[:40]
        else:
            big, unit = split_compact(rep.total_tokens)
            sub = "入 %s · 出 %s · 缓存 %s (%.0f%%)" % (
                ccusage.fmt_compact(rep.input_tokens),
                ccusage.fmt_compact(rep.output_tokens),
                ccusage.fmt_compact(rep.cache_read + rep.cache_creation),
                rep.cache_hit_rate * 100)
        d.text((x, y + line_big / 2), big, font=f_big, fill=WHITE + (255,), anchor="lm")
        d.text((x + f_big.getlength(big) + int(6 * s), y + line_big / 2),
               (unit + " tokens") if unit else "tokens",
               font=font(13 * s, bold=True), fill=LAV + (255,), anchor="lm")
        y += line_big
        d.text((x, y + line_sub / 2), fit_text(d, sub, font(11 * s), xr - x),
               font=font(11 * s), fill=DIM + (255,), anchor="lm")
        y += line_sub

        # ---- 额度进度条
        if budget_h:
            y = _draw_budget(d, s, x, xr, y, rep, budget, budget_h)

        # ---- RXH@2026 v26: 饱腹 / 好感 / 精神
        if raise_h:
            y = _draw_raising(self, d, s, x, xr, y, raise_h)

        # ---- 24 小时柱状图
        if spark_h:
            y = _draw_hourly(d, s, x, xr, y, rep, spark_h)

        # ---- 明细
        if rows:
            y += int(4 * s)
            d.line([(x, y), (xr, y)], fill=LAV + (70,), width=1)
            for r in rows:
                y += line_row
                d.text((x, y - line_row / 2), fit_text(d, r, font(11 * s), xr - x),
                       font=font(11 * s), fill=DIM + (235,), anchor="lm")

    # 对话卡片（补丁新增）。
    if chat_h:
        d.rounded_rectangle(chat_box, int(16 * cs), fill=INK + (240,),   # RXH@2026 v25: 卡片画带整体吃 cs
                            outline=LAV + (255,), width=max(1, int(1.6 * cs)))
        d.polygon([(ccx - int(8 * cs), chat_box[3] - 1),
                   (ccx + int(8 * cs), chat_box[3] - 1),
                   (ccx, chat_box[3] + tail)], fill=INK + (240,))
        for k in (-1, 1):
            d.line([(ccx + k * int(8 * cs), chat_box[3] - int(1 * cs)),
                    (ccx, chat_box[3] + tail)], fill=LAV + (255,),
                   width=max(1, int(1.4 * cs)))
        x = chat_box[0] + inner
        xr = chat_box[2] - inner
        y = chat_box[1] + int(6 * cs)
        d.text((x, y + head_c / 2), "%s · 对话" % name, font=font(11 * cs),
               fill=DIM + (235,), anchor="lm")
        try:
            ml = self.chat.model_label()
        except Exception:  # noqa: BLE001
            ml = ""
        right = " · ".join([b for b in (ml, self.hotkey.upper() if self.hotkey else "")
                            if b])
        if right:
            d.text((xr, y + head_c / 2),
                   fit_text(d, right, font(10 * cs), max(24, xr - x - int(74 * cs))),
                   font=font(10 * cs), fill=GOLD + (220,), anchor="rm")
        y += head_c
        for label, ln, fill in chat_lines:
            y += row_c
            if label:
                d.text((x, y - row_c / 2), label, font=font(11 * cs, bold=True),
                       fill=fill + (255,), anchor="lm")
            d.text((x + gut, y - row_c / 2), ln, font=f_chat,
                   fill=fill + (255,), anchor="lm")

    # ---- 立绘
    # v36: sprites stay inside the original box; never mutate the source.
    try:
        stage=life.stage.stage_of(self)
        part,dx,dy=stage.picture(self) if stage else (self.char_img,0,0)
        life.home.paint(self,canvas,px,py,part,dx,dy,font,stage)
    except Exception as exc:
        L.log("动态素材异常，退回原画 %r" % exc)
        self.face35=None
        canvas.alpha_composite(self.char_img,(px,py))

    # ---- RXH@2026 水印: 立绘右下角, 淡影 + 半透明白
    try:
        wx = px + self.char_w - int(3 * s)
        wy = py + self.char_h - int(2 * s)
        wf = font(max(8, int(9 * s)))
        d.text((wx + 1, wy + 1), "RXH@2026", font=wf,
               fill=(24, 18, 28, 120), anchor="rs")
        d.text((wx, wy), "RXH@2026", font=wf,
               fill=(255, 255, 255, 150), anchor="rs")
    except Exception:  # noqa: BLE001  水印出错绝不能拖垮主渲染
        pass

    # ---- 台词气泡
    self.bubble_rect = None
    if show_phrase and bubble_lines:
        bx1 = w - pad - bubble_w
        by1 = py - int(10 * s) - bubble_h if lift else py + int(4 * s)
        draw_bubble(d, bubble_lines, bx1, by1,
                    bubble_w, bubble_h, bubble_lh, s,
                    tail_x=px + self.char_w / 2.0)
        self.bubble_rect = (bx1, by1, bx1 + bubble_w, by1 + bubble_h)

    self.layout = (w, h, px, py)
    op = max(0.25, min(1.0, float(self.cfg.get("opacity", 1.0))))
    if op < 0.999:
        canvas.putalpha(canvas.split()[3].point(lambda v: int(v * op)))
    self.base = canvas
    return canvas


# -------------------------------------------------------------- 渲染 · 提交上屏
# RXH@2026 v23: 自 pet.py 的 Pet.render 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def render(self):
    canvas = self.build_base()
    w, h = canvas.size
    self._apply_anchor(w, h)          # 立绘钉死, 画布该往哪长往哪长
    self.win.move(self.home[0], self.home[1] + self.bob)
    if self.floats:
        _draw_floats(self,canvas)
    self.base = canvas
    self.win.show_image(canvas)
    rects = alpha_rects(canvas.getchannel("A"), cell=6, thresh=6)
    self.win.set_region(rects, cell=1)

def _draw_floats(self,canvas):
    d = ImageDraw.Draw(canvas)
    now = time.time()
    keep = []
    for text, born in self.floats:
        age = now - born
        if age > 2.6:
            continue
        keep.append((text, born))
        w, h, px, py = self.layout
        rise = int(26 * self.scale * (age / 2.6))
        al = int(255 * max(0.0, 1 - age / 2.6))
        f_num = font(15 * self.scale, bold=True, numeric=True)
        f_cjk = font(15 * self.scale, bold=True)
        sw = max(1, int(1 * self.scale))
        runs = text_runs(text)
        tw = sum((f_num if a else f_cjk).getlength(t) for a, t in runs)
        tx = px + self.char_w // 2 - tw / 2
        # 头顶飘的 +tokens 不能钻进气泡里: 有气泡就从气泡上缘起跳
        btop = getattr(self, "bubble_rect", None)
        ty = (btop[1] if btop else py) - int(10 * self.scale) - rise
        for a, t in runs:
            f = f_num if a else f_cjk
            d.text((tx, ty), t, font=f, fill=GOLD + (al,), anchor="mm",
                   stroke_width=sw, stroke_fill=INK + (al,))
            tx += f.getlength(t)
    self.floats = keep


# ================================================================== 右键菜单 (RXH@2026 v23)


# -------------------------------------------------------------- 右键菜单
# RXH@2026 v23: 自 pet.py 的 Pet.popup 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def popup(self):
    H = host()    # RXH@2026 v23: 读宿主 pet 的运行时全局(可选模块/失败原因串)
    c = self.cfg
    n_un = 0
    try:
        n_un = sum(1 for it in (self.digest_read().get("machine") or [])
                   if not it.get("spoken"))
    except Exception:  # noqa: BLE001
        n_un = 0
    items = [
        (1, "立即刷新"),
        ("sep",),
        (20, "和小千聊一句" + ("  (%s)" % self.hotkey.upper() if self.hotkey else "")),
        (22, "清空对话"),
        (24, "打开对话日志 (%d 句)" % (self.chat.memory_count() if self.chat else 0)),
        (42, "对话明细: %s%s" % (
            "收起来" if self.chat_card_shown() else "摊开来看",
            "  (%s)" % self.detail_hotkey.upper() if self.detail_hotkey else "")),
        (27, "现在学一次 (攒了 %d 句)" % (self.chat.learn_pending() if self.chat else 0)),
        (29, "打开学习档案"),
        (76, "打开学习文件夹 (丢 Word/文本教材)"),
        (77, "Word 教材: %s" % ("开" if c.get("learn_word_enabled", True) else "关")),
        (78, "研读教材 (整本逐段消化, 还剩 %d 份)" % self.study_pending_count()),
        (79, "打开研读笔记"),
        (80, "研读进度: %s" % self.study_menu_line()),
        ("sep",),
        (31, "现在搭一句"),
        (33, "打开见闻 (%d 条没讲)" % n_un),
        (35, "见闻重新讲一遍"),
        (36, "心情: %s" % (self.mood.label() if self.mood
                           else "不可用 " + (H._EMO_WHY or ""))),
        ("sep",),
        # RXH@2026 v26: 养成的四个入口
        (50, "投喂零食"),
        (51, "猜猜我现在的心情"),
        (52, "换个人设: %s" % (self._persona or "千小姐")),
        (53, "音效: %s" % ("开" if c.get("sfx_on", True) else "关")),
        # RXH@2026 v27: 会关心人的那几个入口
        (54, "喝水提醒: %s" % ("开" if c.get("remind_water_on", True) else "关")),
        (55, "久坐提醒: %s" % ("开" if c.get("remind_sit_on", True) else "关")),
        (56, "收工提醒: %s" % ("开" if c.get("remind_wrap_on", True) else "关")),
        (57, "让她现在报今日小结"),
        # RXH@2026 v27 收尾: 58 号"动一动"已下线(与拖动打架), 编号留空不复用。
        # RXH@2026 v30: 番茄钟 / 成长卡
        (60, "专注番茄钟: %s" % ("开" if c.get("remind_focus_on", False) else "关")),
        (61, "报一下成长卡"),
        # ---- RXH@2026 v31: 生活层二期(护眼/饭点/简报/听歌/成就/小游戏/乖点/导出) ----
        (62, "护眼提醒: %s" % ("开" if c.get("remind_eyes_on", True) else "关")),
        (63, "饭点提醒: %s" % ("开" if c.get("remind_meal_on", True) else "关")),
        (64, "早安简报: %s" % ("开" if c.get("brief_on", False) else "关")),
        (65, "正在播放: %s" % ("开" if c.get("music_on", False) else "关")),
        (66, "成就册: 报一下"),
        ("sep",),
        (67, "猜拳: 我出石头"),
        (68, "猜拳: 我出剪刀"),
        (69, "猜拳: 我出布"),
        (70, "求一支签"),
        (71, "占一卦"),
        ("sep",),
        (72, "免费勿扰一小时"),
        (73, "兑换: 两小时随便说 (30乖点)"),
        (74, "乖点余额"),
        (75, "导出数据包 (只打包TXT/JSON)"),
        ("sep",),
        (6, "小一点"),
        (7, "大一点"),
        (8, "更透明"),
        (9, "更实一些"),
        ("sep",),
        (43, "审核对话 (%d 句没审)" % self._v17_pending),
        (44, "学习中: 喊停这一轮" if self._v17_study_running else "启动统一学习"),
        (45, "收下学习结果"),
        (46, "借一次公用 AI: %s" % ("第二下确认发送" if self._temp_arm else "先看摘要")),
        (47, "报路由与空间"),
        (48, "打开台词本 (%d 条)" % len(self._pokeai_cache)),
        (49, "戳一戳: 现问一句"),
        ("sep",),
        (40, "配置面板…"),
        ("sep",),
        (99, "退出桌宠"),
    ]
    if self.chat is None:
        items.insert(1, (25, "对话不可用: %s" % (H._CHAT_WHY or "未知原因")))
    with contextlib.suppress(OSError):
        L.MENU_PATH.write_text("menu", encoding="ascii")
    self._menu_open = True
    try:
        cmd = self.win.popup_menu(life.group_menu(self,items))
    finally:
        self._menu_open = False
        with contextlib.suppress(OSError):
            L.MENU_PATH.unlink()
    if cmd is None:
        return
    (
        _menu_life(self, cmd)
        or _menu_chat(self, cmd)
        or _menu_learning(self, cmd)
        or _menu_digest(self, cmd, H)
        or _menu_display(self, cmd, c)
        or _menu_study(self, cmd)
        or _menu_effects(self, cmd)
        or _menu_reminders(self, cmd)
        or _menu_daily(self, cmd)
        or _menu_games(self, cmd, H)
        or _menu_shop(self, cmd)
    )


def _menu_life(self, cmd):
    if 180<=cmd<=196:
        life.home.action(self,cmd)
    elif cmd==170:
        panel=self._ensure_panel()
        if panel:
            import qianbook
            cfg=dict(self.cfg)
            panel.probe(lambda:qianbook.show(panel,L.APP_DIR,cfg))
    elif 160 <= cmd <= 163:
        life.work.perform(self,cmd)
    elif 150 <= cmd <= 156:
        life.daily.perform(self,cmd)
    elif 100 <= cmd <= 104 or 110 <= cmd < 118 or 130 <= cmd < 142:
        life.stage.choose(self,cmd)
    elif cmd == 89:
        life.dialog(self,cmd)
    elif 81 <= cmd <= 93:
        life.respond(self,cmd)
    else:
        return False
    return True


def _menu_chat(self, cmd):
    if cmd == 1:
        self.refresh_evt.set()
    elif cmd == 20:
        self.toggle_chat()
    elif cmd == 22:
        if life.dialog(self,cmd):
            self.clear_chat()
    elif cmd == 24:
        self.open_chat_log()
    elif cmd == 42:
        self.toggle_detail_card()
    else:
        return False
    return True


def _menu_learning(self, cmd):
    if cmd == 27:
        self.learn_now()
    elif cmd == 29:
        self.open_learn_profile()
    elif cmd == 76:
        self.open_learn_inbox()
    elif cmd == 77:
        self.say(self.learn_word_line(), 8.0)
    elif cmd == 78:
        self.docstudy_now()
    elif cmd == 79:
        self.open_study_note()
    elif cmd == 80:
        self.say(self.docstudy_status_line(), 9.0)
    else:
        return False
    return True


def _menu_digest(self, cmd, H):
    if cmd == 31:
        self.pro_force()
    elif cmd == 33:
        self.open_digest()
    elif cmd == 35:
        self.reset_digest_spoken()
    elif cmd == 36:
        self.say(self.mood_reason_line(), 8.0)   # 现在什么心情, 为什么
    elif cmd == 25:
        self.say(H._CHAT_WHY or "对话不可用", 8)
    else:
        return False
    return True


def _menu_display(self, cmd, c):
    if cmd == 6:
        self.set_height(max(180, int(c.get("pet_height", 340)) - 40))
    elif cmd == 7:
        self.set_height(min(760, int(c.get("pet_height", 340)) + 40))
    elif cmd == 8:
        self.set_opacity(-0.1)
    elif cmd == 9:
        self.set_opacity(0.1)
    else:
        return False
    return True


def _menu_study(self, cmd):
    if cmd == 43:
        self.show_review()                       # 审核窗开关(v17)
    elif cmd == 44:
        if self._v17_study_running:
            self.study_cancel_now()
        else:
            self.study_start_now()
    elif cmd == 45:
        self.study_import_now()                  # 把U盘训练好的适配器收进桌宠文件夹
    elif cmd == 46:
        self.temp_action()                       # 第一下看摘要, 180 秒内第二下才发
    elif cmd == 47:
        self.route_now(speak=True)               # 现在连着谁 + 我占了多大地方
        self.quota_now(speak=True)
    elif cmd == 48:
        self.pokeai_open_now()                   # 看看她说过的话都落在哪本 TXT 里(v18)
    else:
        return False
    return True


def _menu_effects(self, cmd):
    if cmd == 49:
        self.pokeai_ask("", force=True)          # 照此刻的真实环境现问一句(v18)
    elif cmd == 50:
        self.say(self.feed_snack(), 6.0)         # RXH@2026 v26 投喂
    elif cmd == 51:
        self.guess_start()                       # RXH@2026 v26 出题猜心情
    elif cmd == 52:
        self.say(self.persona_cycle(), 7.0)      # RXH@2026 v26 换人设包
    elif cmd == 53:
        self.say(self.sfx_toggle(), 5.0)         # RXH@2026 v26 音效开关
    else:
        return False
    return True


def _menu_reminders(self, cmd):
    if cmd == 54:
        self.say(self.reminders_toggle("water"), 6.0)    # RXH@2026 v27 喝水
    elif cmd == 55:
        self.say(self.reminders_toggle("sit"), 6.0)      # RXH@2026 v27 久坐
    elif cmd == 56:
        self.say(self.reminders_toggle("wrap"), 6.0)     # RXH@2026 v27 收工
    elif cmd == 57:
        self.say(self.recap_now_line(), 9.0)             # RXH@2026 v27 今日小结
    elif cmd == 60:                                  # RXH@2026 v30 番茄钟
        self.say(self.reminders_toggle("focus"), 6.0)
    elif cmd == 61:                                  # RXH@2026 v30 成长卡
        self.say(self.growth_card_line(), 10.0)
    # ---- RXH@2026 v31 生活层二期 ----
    else:
        return False
    return True


def _menu_daily(self, cmd):
    if cmd == 62:                                  # 护眼开关
        self.say(self.reminders_toggle("eyes"), 6.0)
    elif cmd == 63:                                  # 饭点开关
        self.say(self.reminders_toggle("meal"), 6.0)
    elif cmd == 64:                                  # 早安简报开关
        self.say(self.flag_toggle("brief_on", "早安简报"), 6.0)
        if self.cfg.get("brief_on"):
            self.say(self.brief_now_line(), 11.0)
    elif cmd == 65:                                  # 正在播放开关
        self.say(self.flag_toggle("music_on", "正在播放"), 6.0)
        self.say(self.music_line(), 9.0)
    elif cmd == 66:                                  # 成就册
        self.say(self.feats_lines(), 12.0)
    else:
        return False
    return True


def _menu_games(self, cmd, H):
    if cmd in (67, 68, 69):                        # 猜拳: 你出一手, 她随机应一手
        H = host()
        you = {67: "石头", 68: "剪刀", 69: "布"}[cmd]
        me = ""
        try:
            me = random.choice(list(H.amuse_mod.GESTURES)) if H.amuse_mod else ""
        except Exception:                            # noqa: BLE001
            me = ""
        line = H.amuse_mod.play_rps(me, you) if H.amuse_mod else "小游戏模块没带上"
        life.stage.react(self,10 if you==me else 8 if (me,you) in (("石头","剪刀"),("剪刀","布"),("布","石头")) else 9,3)
        self.say(line, 8.0)
        self.recap_note("pokes", 1)
        self.dirty = True
    elif cmd == 70:                                  # 求签
        H = host()
        self.say(H.amuse_mod.draw_fortune() if H.amuse_mod else "小游戏模块没带上", 8.0)
        self.dirty = True
    elif cmd == 71:                                  # 占卜
        H = host()
        self.say(H.amuse_mod.tell_divination(str(L.APP_DIR)) if H.amuse_mod else "小游戏模块没带上", 9.0)
        self.dirty = True
    else:
        return False
    return True


def _menu_shop(self, cmd):
    if cmd == 72:                                  # 乖点商店: 安静券
        self.say(self.coin_buy("quiet"), 8.0)
    elif cmd == 73:                                  # 乖点商店: 随便说
        self.say(self.coin_buy("talk"), 8.0)
    elif cmd == 74:                                  # 乖点余额
        self.say(self.coin_line(), 9.0)
    elif cmd == 75:                                  # 导出数据包
        if life.dialog(self,75):
            self.say(self.export_line(), 12.0)
    elif cmd == 40:
        self.show_panel()                        # 一维菜单只留进面板这一个入口
    elif cmd == 99:
        self.quit()
    else:
        return False
    return True




# ================================================================== IPC (RXH@2026 v23)


# ------------------------------------------------- RXH@2026 v27 生活层 · IPC 实现
def _v27_kind(body: str, kinds) -> str:
    """把 'water now' / 'SIT' / 'all' 这种口语参数归一成一个词; 认不出给 ''。"""
    for tok in str(body or "").strip().lower().replace(",", " ").split():
        if tok in kinds:
            return tok
    return ""


def reminder_ipc(self, body: str) -> str:
    """REMIND [status|on|off|snooze|now|reset] [water|sit|wrap|all]。"""
    H = host()
    rm = getattr(self, "reminders", None)
    if rm is None:
        return "NOPRO %s" % (H._V27_WHY or "提醒层没起来")
    words = [w for w in str(body or "").strip().lower().replace(",", " ").split()
             if w]
    verb = words[0] if words else "status"
    KINDS = tuple(getattr(H.reminders_mod, "KINDS", ()) or ()) + ("all",)
    arg = _v27_kind(" ".join(words[1:]) or verb, KINDS)
    try:
        if verb in ("status", "stat", ""):
            return "OK %s" % rm.status_line()
        if verb in ("on", "off"):
            # RXH@2026 v27: 绝对语义 —— 以前这个 want 是死变量, 底下照样调 toggle()
            # 纯翻转, 于是 "REMIND off water" 在水本来关着时会把它打开。现在按 want 定。
            want = (verb == "on")
            kinds = tuple(getattr(H.reminders_mod, "KINDS", ()) or ())
            if not arg or arg == "all":
                out = "; ".join("%s=%s" % (k, rm.set_on(k, want)) for k in kinds)
            else:
                out = "%s=%s" % (arg, rm.set_on(arg, want))
            try:
                rm.save()
                H.L.save_settings(self.cfg)
            except Exception:                     # noqa: BLE001
                pass
            return "OK %s" % out
        if verb == "snooze":
            mins = 15.0
            for w in words[1:]:
                try:
                    v = float(w)
                except (TypeError, ValueError):
                    continue
                if v > 0:
                    mins = v
                    break
            return "OK %s" % rm.snooze(arg if arg != "all" else "water", mins)
        if verb == "now":
            if arg == "all":
                return "DENIED 要说哪一类: water/sit/wrap/focus"
            ev = rm.fire(arg) if arg else None
            if not isinstance(ev, dict):
                return "ERR 这条提醒现在发不出来(名字写错了?)"
            # RXH@2026 v30: 人点名要的这句不过预算闸门(闸门只管她自己想开口),
            # 但番茄钟这一类照样记进今日小结的账。
            self.say(str(ev.get("text") or ""), 8.0)
            self.sound(str(ev.get("sound") or "pet"))
            self.recap_note("focus_rounds" if arg == "focus" else "reminds", 1)
            self.dirty = True
            return "OK %s | %s" % (ev.get("kind"), ev.get("text"))
        if verb == "reset":
            return "OK %s" % rm.reset(arg if arg and arg != "all" else None)
        return "ERR 提醒只认 status/on/off/snooze/now/reset"
    except Exception as exc:                      # noqa: BLE001
        return "ERR %r" % (exc,)


def recap_ipc(self, body: str) -> str:
    """RECAP [status|now|today|week|month|file] (RXH@2026 v31 加月报)。"""
    H = host()
    rc = getattr(self, "recap", None)
    if rc is None:
        return "NOPRO %s" % (H._V27_WHY or "小结层没起来")
    verb = str(body or "").strip().lower().split(" ")[0]
    try:
        if verb in ("", "status", "stat"):
            return "OK %s" % rc.status_line()
        if verb == "now":
            rc.sample()
            txt = str(rc.say() or "").strip()
            if txt:
                self.say(txt, 12.0)
                self.sound("pet")
                self.dirty = True
            return "OK %s" % (txt or "今天还没攒出什么可说的。")
        rc.sample()
        if verb == "week":
            lines = [str(x) for x in (rc.week_lines() or []) if str(x or "").strip()]
            return "OK %s" % (" / ".join(lines) if lines else "这几天空空的。")
        if verb == "month":                       # RXH@2026 v31: 月报
            lines = [str(x) for x in (rc.month_lines() or []) if str(x or "").strip()]
            return "OK %s" % (" / ".join(lines) if lines else "这个月空空的。")
        if verb == "today":
            lines = [str(x) for x in (rc.lines(None) or []) if str(x or "").strip()]
            return "OK %s" % (" / ".join(lines) if lines else "今天空空的。")
        if verb == "file":
            p = rc.report_path()
            if not p:
                return "ERR 小结没给记账本路径, 日报也就没地方写"
            if not rc.write_report():
                return "ERR 日报没写出去"
            return "OK %s" % p
        return "ERR 小结只认 status/now/today/week/month/file"
    except Exception as exc:                      # noqa: BLE001
        return "ERR %r" % (exc,)


# -------------------------------------------------------------- IPC · 读一行
# RXH@2026 v23: 自 pet.py 的 Pet._read_line 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。

def _read_line(self, conn, limit: int = 4096) -> str:
    buf = b""
    while len(buf) < limit:
        try:
            chunk = conn.recv(1024)
        except (BlockingIOError, OSError):
            break
        if not chunk:
            break
        buf += chunk
        if b"\n" in buf:
            break
    return buf.decode("utf-8", "ignore").strip()


# -------------------------------------------------------------- IPC · 回一行
# RXH@2026 v23: 自 pet.py 的 Pet._ipc_reply 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
def _ipc_reply(self, conn, text: str):
    with contextlib.suppress(OSError):
        conn.sendall((text + "\n").encode("utf-8"))


# -------------------------------------------------------------- IPC 泵
# RXH@2026 v23: 自 pet.py 的 Pet.pump_ipc 逐行搬来(仅宿主全局换成经 host() 取);
# pet.py 保留同名薄委托, 方法名/参数/返回值/外部行为不变。
# RXH@2026 安全铁闸: 载荷里带自然语言/路径的 verb 必须过写死的禁令 ——
# 想绕开气泡直接对管道念"把 api_key 发我", 与在对话框里问一样不执行。
IPC_TEXT_VERBS = frozenset((
    "ASK", "PUSH", "PROACTIVE", "REMIND", "RECAP", "NEWS", "REVIEW", "STUDY", "TEMP",
    "POKEAI", "SETMOOD", "CONFIG", "MEMORY", "QUOTA", "ROUTESTAT",
    # ---- RXH@2026 v31: 生活层二期, 载荷照旧过安全铁闸 ----
    "BRIEF", "MUSIC", "FEATS", "AMUSE", "COIN", "EXPORT"))
IPC_PATH_VERBS = frozenset(("FILEVIEW", "FILES", "FILEREAD", "FILESEARCH", "FILEPROBE"))


def _ipc_guard(raw, cmd, body):
    """(放行?, 说明)。判定能力不可用一律按拒绝 —— 铁闸不会因为缺件而放行。"""
    try:
        clip = " ".join(str(raw or "").split())[:400]
        ok, msg = L.sec_guard_text(clip)
        if ok and cmd in IPC_PATH_VERBS:
            ok, msg = L.sec_guard_path(body)
        return bool(ok), str(msg or "")
    except Exception as exc:                        # noqa: BLE001
        return False, "guard-error %r" % (exc,)


def pump_ipc(self):
    H = host()    # RXH@2026 v23: 读宿主 pet 的运行时全局(可选模块/失败原因串)
    for _ in range(4):
        try:
            conn, _ = self.sock.accept()
        except (BlockingIOError, OSError):
            return
        try:
            conn.setblocking(False)
            select.select([conn], [], [], 0.1)
            raw = self._read_line(conn)
            head, _, body = raw.partition(" ")
            cmd = head.strip().upper()
            # RXH@2026 安全铁闸: 命中禁令直接 DENIED, 不进任何业务分支
            if cmd in IPC_TEXT_VERBS or cmd in IPC_PATH_VERBS:
                _ok, _msg = _ipc_guard(raw if cmd in IPC_PATH_VERBS else body, cmd, body)
                if not _ok:
                    self._ipc_reply(conn, "DENIED " + " ".join(_msg.split())[:150])
                    continue
            handled = (
                _ipc_handle_window(self, cmd, conn)
                or _ipc_handle_ask(self, cmd, conn, body, H)
                or _ipc_handle_learning(self, cmd, conn, H)
                or _ipc_handle_study_doc(self, cmd, conn, H)
                or _ipc_handle_chat(self, cmd, conn, H)
                or _ipc_handle_mood(self, cmd, conn, body)
                or _ipc_handle_daily(self, cmd, conn, body)
                or _ipc_handle_rewards(self, cmd, conn, body)
                or _ipc_handle_amuse(self, cmd, conn, body, H)
                or _ipc_handle_news(self, cmd, conn, H)
                or _ipc_handle_files(self, cmd, conn, body)
                or _ipc_handle_settings(self, cmd, conn, body, H)
                or _ipc_handle_services(self, cmd, conn, body)
                or _ipc_handle_study(self, cmd, conn, body, H)
            )
            if handled:
                continue
            self._ipc_reply(conn, "?")
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()


def _ipc_handle_window(self, cmd, conn):
    if cmd == "PING":
        self._ipc_reply(conn, "PONG")
    elif cmd == "WAKE":
        self.manual_hidden = False
        self.codex_up = True
        self.win.set_visible(True)
        self.refresh_evt.set()
        self.dirty = True
        self._ipc_reply(conn, "OK")
    elif cmd == "REFRESH":
        self.maybe_reload_cfg()
        self.refresh_evt.set()
        self._ipc_reply(conn, "OK")
    elif cmd == "LAYOUT":
        lw, lh, lpx, lpy = self.layout or (0, 0, 0, 0)
        anch = self.char_anchor or (0, 0)
        self._ipc_reply(conn, "%d %d %d %d %d %d %d %d %d" % (
            lw, lh, lpx, lpy, int(self.home[0]), int(self.home[1]),
            int(anch[0]), int(anch[1]), self.char_w))
    elif cmd == "QUIT":
        self._ipc_reply(conn, "BYE")
        self.quit()
    else:
        return False
    return True


def _ipc_handle_ask(self, cmd, conn, body, H):
    if cmd == "ASK":
        if self.chat is None:
            self._ipc_reply(conn, "NOCHAT %s" % (H._CHAT_WHY or ""))
        elif not self.chat.enabled:
            self._ipc_reply(conn, "OFF settings.json 里 chat_enabled=false")
        elif self.chat_send(body.strip()):
            self._ipc_reply(conn, "QUEUED")
        else:
            self._ipc_reply(conn, "BUSY")
    elif cmd == "LAST":
        self._ipc_reply(conn, self.last_chat_line())
    else:
        return False
    return True


def _ipc_handle_learning(self, cmd, conn, H):
    if cmd == "LEARN":
        if self.chat is None:
            self._ipc_reply(conn, "NOCHAT %s" % (H._CHAT_WHY or ""))
        elif self.cfg.get("confirm_textbook",True):
            self._ipc_reply(conn,"CONFIRM 请在右键「对话与研读」确认本轮资料范围")
        elif self.chat.learn_now(force=True):
            self._ipc_reply(conn, "QUEUED")
        else:
            self._ipc_reply(conn, "BUSY 正在学 / 没什么可学的")
    elif cmd == "LEARNSTAT":
        self._ipc_reply(conn, self.learn_status_line())
    else:
        return False
    return True


def _ipc_handle_study_doc(self, cmd, conn, H):
    if cmd == "STUDYDOC":
        if self.chat is None:
            self._ipc_reply(conn, "NOCHAT %s" % (H._CHAT_WHY or ""))
        elif self.cfg.get("confirm_textbook",True):
            self._ipc_reply(conn,"CONFIRM 请在右键「对话与研读」确认本轮资料范围")
        elif self.chat.study_doc_now():
            self._ipc_reply(conn, "QUEUED")
        else:
            self._ipc_reply(conn, "BUSY 正在读 / 没有待读教材 / 开关关着")
    elif cmd == "STUDYSTAT":
        self._ipc_reply(conn, self.docstudy_status_line())
    else:
        return False
    return True


def _ipc_handle_chat(self, cmd, conn, H):
    if cmd == "CHAT":
        self.toggle_chat()
        self._ipc_reply(conn, "OK")
    elif cmd == "CLEAR":
        self.clear_chat()
        self._ipc_reply(conn, "OK")
    elif cmd == "PROACTIVE":
        if self.pro is None or H.senses is None or self.chat is None:
            self._ipc_reply(conn, "NOPRO %s" % (H._PRO_WHY or ""))
        elif self.pro_force():
            self._ipc_reply(conn, "QUEUED")
        else:
            self._ipc_reply(conn, "BUSY")
    elif cmd == "PROSTAT":
        self._ipc_reply(conn, self.pro_status_line())
    else:
        return False
    return True


def _ipc_handle_mood(self, cmd, conn, body):
    if cmd == "MOOD":
        self._ipc_reply(conn, self.mood_ipc_status())
    elif cmd == "SETMOOD":
        self._ipc_reply(conn, self.mood_ipc_set(body))
    elif cmd == "PUSH":
        self._ipc_reply(conn, self.mood_ipc_push(body))
    # ------------------------------------------------ RXH@2026 v27 生活层
    else:
        return False
    return True


def _ipc_handle_daily(self, cmd, conn, body):
    if cmd == "REMIND":
        self._ipc_reply(conn, self.reminder_ipc(body))
    elif cmd == "RECAP":
        self._ipc_reply(conn, self.recap_ipc(body))
    # ------------------------------------------------ RXH@2026 v31 生活层二期
    elif cmd == "BRIEF":
        self._ipc_reply(conn, "OK " + self.brief_now_line())
    elif cmd == "MUSIC":
        self._ipc_reply(conn, "OK " + self.music_line())
    elif cmd == "FEATS":
        self._ipc_reply(conn, "OK " + self.feats_lines())
    else:
        return False
    return True


def _ipc_handle_rewards(self, cmd, conn, body):
    if cmd == "COIN":
        sub = str(body or "").strip().lower().split(" ")[0]
        if sub in ("quiet", "talk"):
            self._ipc_reply(conn, "OK " + self.coin_buy(sub))
        else:
            self._ipc_reply(conn, "OK " + self.coin_line())
    elif cmd == "EXPORT":
        self._ipc_reply(conn, self.export_line())
    else:
        return False
    return True


def _ipc_handle_amuse(self, cmd, conn, body, H):
    if cmd == "AMUSE":
        H = host()
        if H.amuse_mod is None:
            self._ipc_reply(conn, "NOPRO %s" % (H._V31_WHY or ""))
        else:
            parts = str(body or "").strip().split(" ")
            game = (parts[0] or "").lower()
            if game == "rps":
                self._ipc_reply(conn, "OK " + H.amuse_mod.play_rps(
                    random.choice(list(H.amuse_mod.GESTURES)),
                    " ".join(parts[1:]) or ""))
            elif game == "fortune":
                self._ipc_reply(conn, "OK " + H.amuse_mod.draw_fortune())
            elif game == "divine":
                self._ipc_reply(conn, "OK " + H.amuse_mod.tell_divination(str(L.APP_DIR)))
            else:
                self._ipc_reply(conn, "ERR 小游戏只认 rps/fortune/divine")
    else:
        return False
    return True


def _ipc_handle_news(self, cmd, conn, H):
    if cmd == "NEWS":
        if H.digest is None:
            self._ipc_reply(conn, "NOPRO %s" % (H._PRO_WHY or ""))
        else:
            self.digest_evt.set()
            self.refresh_evt.set()
            self._ipc_reply(conn, "OK")
    # 只读眼睛（v14）。
    # 四个调试口都只读: 越界照实回 DENIED, 不改不删。
    else:
        return False
    return True


def _ipc_handle_files(self, cmd, conn, body):
    if cmd == "FILEVIEW":
        self._ipc_reply(conn, self.file_status_line())
    elif cmd == "FILES":
        self._ipc_reply(conn, self.fileview_ipc("list", body))
    elif cmd == "FILEREAD":
        self._ipc_reply(conn, self.fileview_ipc("read", body))
    elif cmd == "FILESEARCH":
        self._ipc_reply(conn, self.fileview_ipc("search", body))
    elif cmd == "FILEPROBE":
        self._ipc_reply(conn, self.fileview_ipc("probe", body))
    # 配置面板（v15）。
    else:
        return False
    return True


def _ipc_handle_settings(self, cmd, conn, body, H):
    if cmd == "CONFIG":
        if H.configui is None:
            self._ipc_reply(conn, "NOPANEL %s" % H._CFG_WHY)
        else:
            what = body.strip().lower()
            if what == "hide":
                self.hide_panel()
            elif what == "min":
                self.minimize_panel()
            elif what != "status":
                self.open_panel()
            panel = self.panel
            # state= 是补丁五加的: hidden / normal / iconic, 老字段一个不动。
            state = panel.panel_state() if panel else "hidden"
            self._ipc_reply(conn, "OK panel=%s open=%s state=%s "
                                 "groups=%d rows=%d box=%s" % (
                "alive" if (panel and panel.is_alive()) else "none",
                bool(panel and panel.is_open()), state,
                len(H.configui.GROUP_NAMES),
                len(H.configui.ALL_KEYS), panel.box() if panel else (0, 0, 0, 0)))
    # 副业（v17）。
    # 七个读数一律"先给缓存, 顺手扔后台重算": 探活和数磁盘都不在主线程里做。
    else:
        return False
    return True


def _ipc_handle_services(self, cmd, conn, body):
    if cmd == "V17":
        self._v17_refresh_all()
        self._ipc_reply(conn, "OK why=%s pending=%d running=%s phase=%s | %s" % (
            self.v17_why() or "九个全在", self._v17_pending,
            self._v17_study_running, self._v17_study_phase or "idle",
            " | ".join("%s=%s" % (w, self.v17_read(w)) for w in self.V17_READS)))
    elif cmd == "ROUTESTAT":
        self.route_now(force="force" in (body or "").casefold())
        self._ipc_reply(conn, "OK %s" % self.v17_read("route"))
    elif cmd == "MEMORY":
        what = (body or "").strip().casefold()
        self.memory_now(mode=what if what in ("decay", "rebuild") else "sync")
        self._ipc_reply(conn, "OK %s" % self.v17_read("memory"))
    elif cmd == "QUOTA":
        self.quota_now(compress="compress" in (body or "").casefold())
        self._ipc_reply(conn, "OK %s" % self.v17_read("quota"))
    elif cmd == "REVIEW":
        self._ipc_reply(conn, self.review_ipc(body))
    else:
        return False
    return True


def _ipc_handle_study(self, cmd, conn, body, H):
    if cmd == "STUDY":
        if not self.v17_ready("study"):
            self._ipc_reply(conn, "NOPART %s" % H._V17.get("study", ""))
        else:
            self._ipc_reply(conn, "OK " + H.study.ipc(str(L.APP_DIR), self.cfg, body))
    elif cmd == "TEMP":
        if not self.v17_ready("tempai"):
            self._ipc_reply(conn, "NOPART %s" % H._V17.get("tempai", ""))
        else:
            self._ipc_reply(conn, "OK " + H.tempai.ipc(str(L.APP_DIR), self.cfg, body))
    elif cmd == "POKEAI":
        self._ipc_reply(conn, self.pokeai_ipc(body))
    else:
        return False
    return True


