# 千小姐桌宠 · 窗口几何/外挂窗口外置层 (RXH@2026 v25: pet.py 拆分第三刀)。
#
# v22 第一刀搬纯函数(petlayout.py), v23 第二刀搬事件/渲染/菜单/IPC(petevents.py);
# 这一刀搬 Pet 类里"管三个 tkinter 外挂窗口"的几何族: 输入条(ensure_bar 一家)、
# 画布钉死(_clamp/_pin_x/_apply_anchor)、复盘窗(review 一家)、配置面板(panel 一家),
# 外加 v25 新来的 pump_chat_ui(对话缩放热重排)。
#
# 规矩与 petevents.py 完全一致: pet.py 原方法一个不消失, 全部退化成
# `return petrender.xxx(self)` 薄委托; self 的属性照旧走 self; 原 docstring 留在
# 门面; chatui/configui/reviewui/_V17/_CFG_WHY/L 这些可选模块与运行时全局绝不再
# import 第二遍 —— 一律 H = host() 之后走 H.xxx。
from __future__ import annotations

import sys    # RXH@2026 v25: host() 兜底取 sys.modules["pet"]
import time   # RXH@2026 v25: pump_chat_ui 的防抖时钟

HOST = None    # RXH@2026 v25: pet.py 导入时回填的宿主模块


def bind_host(mod):
    """RXH@2026 v25: 记下宿主 pet 模块, 搬来的实现照旧读它那一份运行时全局。"""
    global HOST
    HOST = mod


def host():
    """RXH@2026 v25: 取宿主模块; 万一没回填(单测本模块), 按名字补一次。"""
    if HOST is None:
        bind_host(sys.modules.get("pet") or __import__("pet"))
    return HOST


def _ensure_bar(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    chatui = H.chatui
    L = H.L
    if self.bar is not None and self.bar.is_alive():
        return self.bar
    if chatui is None or self.chat is None:
        return None
    try:
        bar = chatui.InputBar(scale=self._chat_scale(), on_visibility=self._bar_visibility)
        if not bar.start():
            return None
    except Exception as exc:  # noqa: BLE001
        L.log("输入条启动失败: %r" % (exc,))
        return None
    self.bar = bar
    return bar


def _bar_visibility(self, flag):
    self.chat_open = bool(flag)
    self.dirty = True


def _bar_anchor(self):
    w, h = (self.layout[0], self.layout[1]) if self.layout else (320, 420)
    px = self.layout[2] if self.layout else 0
    ax, ay, ar, ab = self.area
    cs = self._chat_scale()  # RXH@2026 v24: 贴脚锚点跟着输入条一起缩
    bar_h = int(96 * cs)
    bar_w = max(int(w), int(320 * cs))
    cx = self.home[0] + px + self.char_w // 2
    x = max(ax, min(cx - bar_w // 2, max(ax, ar - bar_w)))
    y = self.home[1] + h + int(4 * self.scale)
    if y + bar_h > ab:
        y = max(ay, self.home[1] - bar_h - int(4 * self.scale))
    return x, y, bar_w


def _chat_hint(self):
    name = self.cfg.get("name", "千小姐")
    try:
        return "问%s点什么 · %s" % (name, self.chat.model_label())
    except Exception:  # noqa: BLE001
        return "问%s点什么" % name


def pump_chat_ui(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    L = H.L
    when = self._chat_rescale_at
    if not when or time.time() < when:
        return
    self._chat_rescale_at = 0.0
    was_open = bool(self.chat_open)
    if self.bar is not None:
        try:
            self.bar.close()
        except Exception as exc:  # noqa: BLE001
            L.log("输入条关闭失败(重排缩放): %r" % (exc,))
        self.bar = None
        self.chat_open = False
    if self.review_panel is not None:
        try:
            self.review_panel.close()
        except Exception as exc:  # noqa: BLE001
            L.log("审核窗关闭失败(重排缩放): %r" % (exc,))
        self.review_panel = None
    self._review_sig = ""
    if was_open and self.chat is not None:
        bar = self._ensure_bar()
        if bar is not None:
            x, y, w = self._bar_anchor()
            bar.show(x, y, w, self._chat_hint())
            self._chat_at = time.time()


def _clamp(self, w, h):
    ax, ay, ar, ab = self.area
    # FIXDRAG20261215: 竖向按"立绘本体"夹, 不再按整幅画布夹。
    # 原实现强求整张画布待在屏内, 可画布会随 HUD/对话卡/气泡长高: 对话卡一摊开
    # 画布从 349 涨到 710, ab-h 从 467 缩到 106, 于是 home[1] 被从 467 硬顶到 106
    # —— 她当场往上窜 361px; 卡片一收又掉回来。画布反复变高变矮, 她就反复乱窜。
    # 更糟的是 h >= ab-ay 时直接 home[1]=ay 顶到屏幕最上, 立绘整张被推出屏外,
    # 看上去就是"人没了"。现在只保证她人在屏里(头顶不出屏、脚不穿地板),
    # 画布装不下的面板部分任它出屏被裁掉。与 win32layer._clamp_pos 同一条规则。
    lay = getattr(self, "layout", None)
    if lay:
        # FIXDRAG20261215: 横竖都只按"立绘本体"夹。画布随 HUD/对话卡/气泡变宽变高
        # 时, 只要她还合法, home 就不该动 —— 原来横向强求整幅画布留在屏内
        # (ar - w), 画布一宽 ar-w 就变小, 贴边时她被画布宽度推着横移(实测 152px),
        # 这也是窜的一部分。画布装不下的那截面板出屏被裁掉即可, 面板该往哪挪
        # 由 _pin_x 负责(它就是为此存在的)。
        lpx, lpy = int(lay[2]), int(lay[3])
        lo = ax - lpx
        self.home[0] = max(lo, min(self.home[0], max(lo, ar - lpx - self.char_w)))
        lo = ay - lpy
        self.home[1] = max(lo, min(self.home[1], max(lo, ab - lpy - self.char_h)))
        return
    self.home[0] = max(ax, min(self.home[0], max(ax, ar - w)))
    self.home[1] = max(ay, min(self.home[1], max(ay, ab - h)))


def _pin_x(self, w, q, qx, dy):
    ax, _ay, ar, _ab = self.area
    hi = max(ax, ar - w)
    if self.dragging:
        return q, max(ax, min(self.home[0], hi))
    if self.char_anchor is None:                       # 开机第一帧
        self.home[1] = int(self.home[1]) - dy
        mid = int(self.home[0]) + qx
    else:
        mid = self.char_anchor[0] - self.char_w // 2   # 她想待的那个屏幕 x
    home = max(ax, min(mid - q, hi))
    return max(0, min(mid - home, w - self.char_w)), home


def _apply_anchor(self, w, h):
    _cw, _ch, px, py = self.layout
    cx = px + self.char_w // 2
    cy = py + self.char_h
    if self.char_anchor is None or self.dragging:
        self._clamp(w, h)             # 开机/拖拽落点: 先夹回屏幕内再认锚点
        self.char_anchor = (self.home[0] + cx, self.home[1] + cy)
        return
    self.home[0] = self.char_anchor[0] - cx
    self.home[1] = self.char_anchor[1] - cy
    self._clamp(w, h)                 # 贴边放不下时让面板挪, 不让她瞬移
    # FIXDRAG20261215: 夹完要把锚点跟回来。原来不回写 —— home 被 _clamp 挪走了,
    # char_anchor 还留在原地; 下一次 layout 一变(气泡/对话卡出现或收掉)又拿老锚点
    # 反推 home, 于是"夹走→弹回→再夹走"来回震荡, 就是松手后上下乱窜。
    self.char_anchor = (self.home[0] + cx, self.home[1] + cy)


def _ensure_review_panel(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    reviewui = H.reviewui
    L = H.L
    self._v17_state()
    if self.review_panel is not None and self.review_panel.is_alive():
        return self.review_panel
    if reviewui is None:
        return None
    try:
        win = reviewui.ReviewWindow(scale=self._chat_scale())   # RXH@2026 v25: 复盘窗跟着对话窗口缩放
        if not win.start():
            return None
    except Exception as exc:  # noqa: BLE001
        L.log("审核窗启动失败: %r" % (exc,))
        return None
    self.review_panel = win
    self._review_sig = ""
    return win


def review_anchor(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    reviewui = H.reviewui
    cx, cy, cw, _ch = self.char_screen()
    cs = self._chat_scale()   # RXH@2026 v25: 复盘窗的宽高间距都按对话缩放算
    w = int(getattr(reviewui, "WIN_W", 760) * cs)
    h = int(getattr(reviewui, "WIN_H", 520) * cs)
    ax, ay, ar, ab = self.area
    gap = int(12 * cs)
    x = cx + cw + gap
    if x + w > ar:
        x = cx - w - gap
    x = max(ax, min(x, max(ax, ar - w)))
    y = max(ay, min(cy, max(ay, ab - h)))
    return x, y


def open_review(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    _V17 = H._V17
    win = self._ensure_review_panel()
    if win is None:
        self.v17_voice("审核窗起不来: %s" % (_V17.get("reviewui") or "这台机器的 Python 没带 tkinter"), 9)
        return None
    win.open_at(*self.review_anchor())
    self._review_sig = ""
    self.review_rows_now()
    return win


def show_review(self):
    win = self.review_panel
    if win is not None and win.is_alive() and win.panel_state() == "normal":
        self.hide_review()
    else:
        self.open_review()


def hide_review(self):
    if self.review_panel is not None:
        self.review_panel.hide()
        self._review_sig = ""


def minimize_review(self):
    if self.review_panel is not None:
        self.review_panel.minimize()


def _review_got(self, data: dict):
    snap = {"sig": str(data.get("sig") or ""),
            "watermark": float(data.get("watermark") or 0.0),
            "rows": list(data.get("rows") or []), "force": True}
    self._review_snap = snap
    if snap["sig"] == self._review_sig:
        return
    win = self.review_panel
    if win is not None and win.is_alive() and win.is_open():
        self._review_sig = snap["sig"]
        win.sync(snap)


def _ensure_panel(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    configui = H.configui
    L = H.L
    if self.panel is not None and self.panel.is_alive():
        return self.panel
    if configui is None:
        return None
    try:
        panel = configui.ConfigPanel(scale=self.scale)
        if not panel.start():
            return None
    except Exception as exc:  # noqa: BLE001
        L.log("配置面板启动失败: %r" % (exc,))
        return None
    self.panel = panel
    return panel


def char_screen(self):
    x, y = int(self.home[0]), int(self.home[1])
    if self.layout:
        _lw, _lh, lpx, lpy = self.layout
        x += int(lpx)
        y += int(lpy)
    return x, y, self.char_w, self.char_h


def panel_anchor(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    configui = H.configui
    cx, cy, cw, _ch = self.char_screen()
    pw = int(configui.PANEL_W * self.scale)
    ph = int(configui.PANEL_H * self.scale)
    ax, ay, ar, ab = self.area
    gap = int(12 * self.scale)
    x = cx - pw - gap
    if x < ax:
        x = cx + cw + gap
    x = max(ax, min(x, max(ax, ar - pw)))
    y = max(ay, min(cy, max(ay, ab - ph)))
    return x, y


def panel_snapshot(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    configui = H.configui
    L = H.L
    self._v17_state()
    snap = dict((k, self.cfg.get(k)) for k in configui.SETTING_KEYS)
    if getattr(self,'work38',None):
        snap.update(self.work38.snapshot(self.cfg))
    day=getattr(self,'routine',None)
    if day:
        snap.update({'@day_now':day.status(),'@day_count':day.summary(),
                     '@day_hobby':day.interest(),'@day_week':day.diary()})
    snap["pos"] = [int(self.home[0]), int(self.home[1])]
    snap["anchor"] = [int(v) for v in (self.char_anchor or self.home)]
    snap[configui.KEY_AUTOSTART] = bool(L.autostart_enabled())
    snap["chat_model"] = self.chat.model_label() if self.chat else "不可用"
    # ---- 副业读数(v17): 只吃缓存, 面板永远不会为了一个数去碰磁盘/网络 ----
    for what in self.V17_READS:
        snap[self.V17_CACHE[what]] = self.v17_read(what)
    # ---- 副业按钮(v17): cycle 行的按钮文字就是这里的值, 点了走 run 动作 ----
    running = bool(self._v17_study_running)
    win = self.review_panel
    opened = bool(win is not None and win.is_alive() and win.is_open())
    snap["@route_recheck"] = "重新探一次路由"
    snap["@memory_decay"] = "手动老化一轮"
    snap["@memory_rebuild"] = "照对话日志重建记忆库"
    snap["@compress_run"] = "现在压一次"
    snap["@study_start"] = "学习中: 点我喊停" if running else "启动统一学习"
    snap["@study_cancel"] = "喊停这一轮" if running else "手上没在学习"
    snap["@review_open"] = "收起审核窗" if opened else "摊开待审清单"
    snap["@temp_run"] = "第二下: 确认发出去" if self._temp_arm else "看要发的是什么"
    # ---- 戳一戳(v18): 三个按钮的现名字, 全部只从手里的缓存算, 不碰磁盘/网络 ----
    snap["@pokeai_ask"] = "现在现问一句"
    snap["@pokeai_forget"] = "忘掉「%s」" % self._pokeai_worst_text() \
        if self._pokeai_cache else "本子还空着"
    snap["@pokeai_open"] = "打开台词本 (%d 条)" % len(self._pokeai_cache)
    return snap


def push_panel_snapshot(self, panel):
    snap = self.panel_snapshot()
    sig = repr(sorted(snap.items(), key=lambda kv: kv[0]))
    if sig != self._panel_sig:
        self._panel_sig = sig
        panel.sync(snap)


def open_panel(self):
    H = host()   # RXH@2026 v25: 宿主全局走回填, 不二次 import 可选模块
    _CFG_WHY = H._CFG_WHY
    panel = self._ensure_panel()
    if panel is None:
        self.say("配置面板打不开: %s" % (_CFG_WHY or "这台机器的 Python 没带 tkinter"), 7)
        return None
    panel.open_at(*self.panel_anchor())
    self._panel_sig = ""
    self.push_panel_snapshot(panel)
    return panel


def show_panel(self):
    panel = self.panel
    if panel is not None and panel.is_alive() and panel.panel_state() == "normal":
        self.hide_panel()
    else:
        self.open_panel()


def minimize_panel(self):
    if self.panel is not None:
        self.panel.minimize()


def hide_panel(self):
    if self.panel is not None:
        self.panel.hide()
        self._panel_sig = ""
