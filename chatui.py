# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""千小姐的悬浮输入条 —— 一个无边框、置顶、跟桌宠同一套配色的小输入窗。

为什么单开一个线程跑 tkinter:
  桌宠主线程整条命都挂在 Win32 的消息循环上(run_message_loop), tkinter 也有
  自己的一套事件循环, 两者在一个线程里互相抢会把界面卡成幻灯片; 而且看门狗
  PING 不应答几次就强杀进程。所以这里把输入条丢进守护线程, 两边只用队列说话。

为什么不自己画输入框:
  桌宠本体是 Pillow 贴图 + UpdateLayeredWindow, 那里没有文本编辑控件, 中文输入
  法要自己接 WM_IME_COMPOSITION。tkinter 的 Entry 原生就能吃 IME, 省下这一大块
  最容易出错的代码 —— 代价只是构建时别再把 tkinter 排除掉。
"""
from __future__ import annotations

import queue
import threading
import contextlib

INK = "#1e224e"          # 深靛蓝, 和 pet.py 里的 INK 对齐
INK_DEEP = "#171a40"
LAV = "#96aaeb"
WHITE = "#f7f8ff"
DIM = "#b2beeb"
GOLD = "#d9c48a"
MAGIC = "#03030a"        # 透明色掩膜: 被涂到的地方直接透掉, 用来做圆角外框

SEND_HINT = "回车发送 · Esc 收起"


class InputBar:
    """一个无边框输入小窗。主线程只调 show/hide/set_status/pop_message。"""

    def __init__(self, scale: float = 1.0, theme: str = "千小姐",
                 on_visibility=None):
        self.scale = max(0.5, float(scale))
        self.theme_name = theme
        self.on_visibility = on_visibility      # 可见性变化时回调(桌宠用来重画)
        self._cmds: queue.Queue = queue.Queue()
        self._out: queue.Queue = queue.Queue()
        self._thread = None
        self._alive = False
        self._open = False
        self._root = None

    # ------------------------------------------------------------------ 状态
    def is_open(self) -> bool:
        return self._open

    def is_alive(self) -> bool:
        return self._alive

    # ------------------------------------------------------------ 主线程接口
    def start(self) -> bool:
        if self._thread:
            return True
        try:
            import tkinter  # noqa: F401  可用性探针: 没 tkinter 就别起线程, 删了它桌宠会在线程里炸
        except Exception:  # noqa: BLE001
            return False
        self._thread = threading.Thread(target=self._run, name="qian-input-bar",
                                        daemon=True)
        self._thread.start()
        return True

    def show(self, x: int, y: int, width: int | None = None, hint: str = "") -> None:
        self._cmds.put(("show", int(x), int(y), width, hint))

    def hide(self) -> None:
        self._cmds.put(("hide",))

    def toggle(self, x: int, y: int, width: int | None = None, hint: str = "") -> None:
        self._cmds.put(("toggle", int(x), int(y), width, hint))

    def set_status(self, text: str) -> None:
        self._cmds.put(("status", text))

    def pop_message(self) -> str | None:
        """取走用户刚发的一条话(没有就 None)。"""
        try:
            return self._out.get_nowait()
        except queue.Empty:
            return None

    def quit(self) -> None:
        if self._thread:
            self._cmds.put(("quit",))

    def close(self, timeout: float = 2.5) -> None:
        """退出前把 Tk 线程收干净。

        两条铁律, 违反任一条都会在进程结束时甩出
        'Tcl_AsyncDelete: async handler deleted by the wrong thread' 并带退出码 3:
          1) 不要在主线程里 root.after(...) —— 要做事就投 _cmds 队列;
          2) 不要在主线程里持有任何 tkinter 对象(连 bar._root 这种取一下也不行),
             最后一份引用必须由 Tk 线程释放。
        """
        if not self._thread:
            return
        self._cmds.put(("quit",))
        self._thread.join(timeout)
        self._thread = None

    # ------------------------------------------------------- tkinter 线程内部
    def _px(self, v: float) -> int:
        return max(1, int(round(v * self.scale)))

    def _run(self) -> None:
        """线程入口。所有 tkinter 对象都活在 _loop 的栈帧里。"""
        try:
            self._loop()
        finally:
            self._teardown()

    def _teardown(self) -> None:
        """在自家线程里拆掉解释器。

        顺序很重要: 必须等 _loop 那一帧退栈(局部变量里的 root/canvas/entry 才
        可能失去引用), 再 gc, 最后 destroy。反过来在 _loop 内部 gc 是无效的 ——
        正在执行的帧把控件全拽着, 拆不掉, 于是这些循环引用会活到进程结束,
        由主线程去回收, 甩出
        'Tcl_AsyncDelete: async handler deleted by the wrong thread' 并带退出码 3。
        """
        root = self._root
        self._root = None
        try:
            import gc
            for _ in range(3):
                gc.collect()
        except Exception:  # noqa: BLE001
            pass
        if root is not None:
            try:
                root.destroy()
            except Exception as exc:
                from launcher import report_fault
                report_fault("chatui._teardown", exc)
        self._alive = False
        self._open = False

    def _loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import font as tkfont
        except Exception:  # noqa: BLE001
            self._alive = False
            return
        self._alive = True
        s = self.scale
        root = tk.Tk(className="qianpet")
        self._root = root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        with contextlib.suppress(tk.TclError):
            root.attributes("-toolwindow", True)      # 别占任务栏
        try:
            root.attributes("-transparentcolor", MAGIC)
            root.configure(bg=MAGIC)
        except tk.TclError:
            root.configure(bg=INK)                     # 老系统不支持就退回方角
        root.withdraw()

        f_main = tkfont.Font(family="Microsoft YaHei UI", size=max(8, int(10 * s)))
        f_small = tkfont.Font(family="Microsoft YaHei UI", size=max(7, int(8 * s)))

        bar_w, bar_h = self._px(430), self._px(86)
        canvas = tk.Canvas(root, width=bar_w, height=bar_h, bg=MAGIC,
                           highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)

        pad = self._px(7)
        r = self._px(16)

        def box_of(width):
            return [pad, pad, int(width) - pad, bar_h - pad]

        bg = canvas.create_polygon(_round_points(box_of(bar_w), r), smooth=True,
                                   fill=INK, outline=LAV, width=max(1, self._px(1.4)))

        status = tk.Label(canvas, text=SEND_HINT, bg=INK, fg=DIM, font=f_small,
                          anchor="w")
        entry = tk.Entry(canvas, bg=INK_DEEP, fg=WHITE, insertbackground=LAV,
                         relief="flat", font=f_main, highlightthickness=1,
                         highlightbackground=LAV, highlightcolor=GOLD, bd=0)
        send = tk.Label(canvas, text="发送", bg=INK, fg=GOLD, font=f_small, cursor="hand2")

        ih = self._px(30)
        b0 = box_of(bar_w)
        w_status = canvas.create_window(b0[0] + self._px(11), b0[1] + self._px(24),
                                        window=status, anchor="w")
        w_entry = canvas.create_window(b0[0] + self._px(11), b0[3] - self._px(22),
                                       window=entry, anchor="w",
                                       width=b0[2] - b0[0] - self._px(78), height=ih)
        w_send = canvas.create_window(b0[2] - self._px(22), b0[3] - self._px(22),
                                      window=send, anchor="e")

        state = {"hint": "", "drag": None, "width": bar_w}

        def relayout(width):
            """宽度和桌宠卡片对齐之后, 底框和三个控件都得跟着挪位子。"""
            nonlocal bg
            box = box_of(width)
            canvas.delete(bg)
            bg = canvas.create_polygon(_round_points(box, r), smooth=True, fill=INK,
                                       outline=LAV, width=max(1, self._px(1.4)))
            canvas.coords(w_status, box[0] + self._px(11), box[1] + self._px(24))
            canvas.coords(w_entry, box[0] + self._px(11), box[3] - self._px(22))
            canvas.itemconfigure(w_entry, width=box[2] - box[0] - self._px(78))
            canvas.coords(w_send, box[2] - self._px(22), box[3] - self._px(22))
            canvas.configure(width=int(width), height=bar_h)

        def submit(_evt=None):
            text = entry.get().strip()
            if not text:
                return "break"
            entry.delete(0, "end")
            self._out.put(text)
            status.configure(text="千小姐正在看星盘…")
            return "break"

        def on_escape(_evt=None):
            hide()
            return "break"

        def show_at(x, y, w=None, hint=""):
            width = bar_w if not w else max(self._px(300), min(int(w), self._px(760)))
            state["hint"] = hint or SEND_HINT
            status.configure(text=(hint + "   ·   " + SEND_HINT) if hint else SEND_HINT)
            # 提示语(模型名 + 快捷键)可能比桌宠卡片还长, 量一下实际宽度, 不够就把条加宽,
            # 免得右边那句 "Esc 收起" 被切掉半截。
            try:
                root.update_idletasks()
                need = int(status.winfo_reqwidth()) + self._px(46)
            except tk.TclError:
                need = 0
            if need > width:
                width = min(need, self._px(760))
            if width != state["width"]:
                state["width"] = width
                relayout(width)
            # 夹进屏幕, 别让输入条有一半跑到显示器外面
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            x = max(0, min(int(x), sw - int(width) - 4))
            y = max(0, min(int(y), sh - bar_h - 4))
            root.geometry("+%d+%d" % (x, y))
            root.deiconify()
            root.lift()
            try:
                root.focus_force()
                entry.focus_set()
            except tk.TclError:
                pass
            self._open = True
            _notify(True)

        def hide():
            with contextlib.suppress(tk.TclError):
                root.withdraw()
            self._open = False
            _notify(False)

        def _notify(flag):
            cb = self.on_visibility
            if cb:
                try:
                    cb(flag)
                except Exception as exc:
                    from launcher import report_fault
                    report_fault("chatui._notify", exc)

        entry.bind("<Return>", submit)
        entry.bind("<KP_Enter>", submit)
        entry.bind("<Escape>", on_escape)
        canvas.bind("<Escape>", on_escape)
        send.bind("<Button-1>", submit)
        status.bind("<Button-1>", lambda e: entry.focus_set())

        # 无边框窗没有标题栏, 按住卡片任意空白处就能把它拖走
        for wdg in (canvas, status, send):
            wdg.bind("<Button-1>", lambda e: state.__setitem__(
                "drag", (e.x_root - root.winfo_x(), e.y_root - root.winfo_y())), add="+")
            wdg.bind("<B1-Motion>", lambda e: root.geometry(
                "+%d+%d" % (e.x_root - state["drag"][0], e.y_root - state["drag"][1])),
                add="+")

        def drain():
            while True:
                try:
                    cmd = self._cmds.get_nowait()
                except queue.Empty:
                    break
                kind = cmd[0]
                if kind == "show":
                    show_at(cmd[1], cmd[2], cmd[3], cmd[4] or "")
                elif kind == "toggle":
                    if self._open:
                        hide()
                    else:
                        show_at(cmd[1], cmd[2], cmd[3], cmd[4] or "")
                elif kind == "hide":
                    hide()
                elif kind == "status":
                    if cmd[1]:
                        status.configure(text=str(cmd[1]))
                elif kind == "probe":
                    # 让外部把一小段代码投递到 Tk 线程里执行。
                    # 千万别从主线程直接 root.after —— 那会跨线程注册 Tcl 异步
                    # 回调, 进程退出时报 "async handler deleted by the wrong thread"。
                    try:
                        cmd[1]()
                    except Exception as exc:
                        from launcher import report_fault
                        report_fault("chatui.drain", exc)
                elif kind == "quit":
                    root.quit()               # 让 mainloop 在自家线程里正常退出
                    return                    # 不再排下一次 drain
            root.after(70, drain)

        root.after(70, drain)
        try:
            root.mainloop()
        except Exception as exc:
            from launcher import report_fault
            report_fault("chatui._loop", exc)
        # 剩下的收尾交给 _teardown —— 那里 _loop 的帧已经退掉了


def _round_points(box, r):
    """圆角矩形的控制点(smooth=True 时 Tk 会用这些点拟合出圆角)。"""
    x1, y1, x2, y2 = box
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
