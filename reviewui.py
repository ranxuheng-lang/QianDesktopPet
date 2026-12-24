# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""对话审核窗(v17) —— 人工审核后选择性保留, 未保留的即删去。

Windows 传统样式(和配置面板一套血脉): 系统标题栏 + 系统灰底 + 原生控件,
能最小化、能关掉、能拖高。跟桌宠主线程之间只走两条队列(照 configui 那两条
铁律: 主线程一个 tkinter 对象都不碰, Tk 线程只交回纯数据), 否则退出时
Tcl_AsyncDelete 会把进程砸成退出码 3。

勾选框默认全勾 = 保留。谁想删掉哪句就取消勾, 按「应用」之后:
  · TXT 里那几句被删掉(chatlog.write_all 重写)
  · SQLite 派生索引里对应那条一起忘掉(memorydb.forget)
  · 审核水位推到"现在", 这之前的都算审过了, 下次学习打包才拿得到
"""
from __future__ import annotations

import queue
import threading
import time
import contextlib

TITLE = "千小姐 · 对话审核"
HINT = "勾上 = 保留 · 取消勾 = 应用后从对话日志里删掉 · 未保留的不进学习包"
WIN_W, WIN_H = 760, 520
FACE = "#f0f0f0"
EDGE = "#a0a0a0"
SUB = "#444444"
UI_FONT = "Microsoft YaHei UI"


class ReviewWindow:
    """一块置顶的审核窗。主线程只许调下面那几个纯投递方法。"""

    def __init__(self, scale: float = 1.0):
        self.scale = max(0.5, float(scale))
        self._cmds: queue.Queue = queue.Queue()
        self._out: queue.Queue = queue.Queue()
        self._thread = None
        self._alive = False
        self._state = "hidden"
        self._root = None
        self._box = (0, 0, 0, 0)
        self._why = ""

    # ------------------------------------------------------------------ 状态
    def panel_state(self) -> str:
        return self._state

    def is_open(self) -> bool:
        return self._state != "hidden"

    def is_alive(self) -> bool:
        return self._alive

    def box(self) -> tuple:
        return self._box

    # ------------------------------------------------------------ 主线程接口
    def start(self) -> bool:
        if self._thread:
            return True
        try:
            import tkinter  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            self._why = repr(exc)
            return False
        self._thread = threading.Thread(target=self._run, name="qian-review",
                                         daemon=True)
        self._thread.start()
        return True

    def open_at(self, x: int, y: int) -> None:
        self._cmds.put(("open", int(x), int(y)))

    def minimize(self) -> None:
        self._cmds.put(("min",))

    def hide(self) -> None:
        self._cmds.put(("hide",))

    def sync(self, snapshot: dict) -> None:
        self._cmds.put(("sync", dict(snapshot)))

    def pop_actions(self, limit: int = 16) -> list:
        got = []
        while len(got) < limit:
            try:
                got.append(self._out.get_nowait())
            except queue.Empty:
                break
        return got

    def probe(self, fn) -> None:
        self._cmds.put(("probe", fn))

    def close(self, timeout: float = 2.5) -> None:
        if not self._thread:
            return
        self._cmds.put(("quit",))
        self._thread.join(timeout)
        self._thread = None

    # ------------------------------------------------------- tkinter 线程内部
    def _px(self, v: float) -> int:
        return max(1, int(round(v * self.scale)))

    def _run(self) -> None:
        try:
            self._loop()
        finally:
            self._teardown()

    def _teardown(self) -> None:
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
                report_fault("reviewui._teardown", exc)
        self._alive = False
        self._state = "hidden"
        self._box = (0, 0, 0, 0)

    def _loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk
            from tkinter import font as tkfont
        except Exception:  # noqa: BLE001
            self._alive = False
            return
        self._alive = True
        px = self._px
        root = tk.Tk(className="qianpetreview")
        self._root = root
        root.title(TITLE)
        root.resizable(True, True)
        root.attributes("-topmost", True)
        root.withdraw()

        sty = ttk.Style(root)
        for cand in ("winnative", "vista", "xpnative", "alt", "default"):
            if cand in sty.theme_names():
                sty.theme_use(cand)
                break
        f_main = tkfont.Font(family=UI_FONT, size=max(8, int(9 * self.scale)))
        f_small = tkfont.Font(family=UI_FONT, size=max(7, int(8 * self.scale)))
        sty.configure(".", font=f_main)

        W, H = px(WIN_W), px(WIN_H)
        root.geometry("%dx%d" % (W, H))

        st = {"vars": [], "rows": [], "busy": False, "sig": ""}

        # ---------------------------------------------------------------- 底部
        foot = ttk.Frame(root)
        foot.pack(fill="x", side="bottom")
        right = ttk.Frame(foot)
        right.pack(side="right", padx=(px(4), px(7)))
        ttk.Button(right, text="最小化", width=px(7), command=lambda: minimize()).pack(
            side="left", padx=(0, px(4)), pady=(px(3), px(7)))
        ttk.Button(right, text="关闭", width=px(8), command=lambda: hide()).pack(
            side="left", pady=(px(3), px(7)))
        status = tk.Label(foot, text=HINT, anchor="w", relief="sunken", bd=1,
                          font=f_small, padx=px(5), pady=px(2))
        status.pack(side="left", fill="x", expand=True, padx=(px(7), px(4)),
                    pady=(px(3), px(7)))
        bar = ttk.Frame(root)
        bar.pack(fill="x", padx=px(7), pady=(px(5), px(0)))
        count = ttk.Label(bar, text="待审 0 句")
        count.pack(side="left")
        for txt, cmd in (("全保留", lambda: set_all(True)),
                         ("全不保留", lambda: set_all(False)),
                         ("反选", lambda: invert()),
                         ("应用(删掉没勾的)", lambda: commit())):
            ttk.Button(bar, text=txt, command=cmd).pack(side="right", padx=(px(4), 0))

        # ---------------------------------------------------------------- 列表
        host_wrap = ttk.Frame(root)
        host_wrap.pack(fill="both", expand=True, padx=px(7), pady=px(5))
        canvas = tk.Canvas(host_wrap, bg="white", highlightthickness=1,
                           highlightbackground=EDGE, bd=0, takefocus=0,
                           yscrollincrement=px(22))
        vsb = ttk.Scrollbar(host_wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        host = ttk.Frame(canvas)
        hw = canvas.create_window((0, 0), window=host, anchor="nw")

        def refit(_evt=None):
            try:
                w = max(1, canvas.winfo_width() - px(6))
                canvas.itemconfigure(hw, width=w)
                h = max(host.winfo_reqheight(), host.winfo_height())
                canvas.configure(scrollregion=(0, 0, w, max(1, h)))
            except tk.TclError:
                pass

        canvas.bind("<Configure>", refit)
        host.bind("<Configure>", refit)

        def wheel(evt):
            try:
                w = root.winfo_containing(evt.x_root, evt.y_root)
            except (KeyError, tk.TclError):
                w = None
            while w is not None and w is not root:
                if w.winfo_class() in ("Text", "TEntry", "Entry"):
                    return None
                w = getattr(w, "master", None)
            with contextlib.suppress(tk.TclError):
                canvas.yview_scroll(-2 if evt.delta > 0 else 2, "units")
            return "break"

        root.bind_all("<MouseWheel>", wheel)

        def repaint(rows):
            """整表重画(句数不多, 一次最多 review_batch_size 句)。"""
            st["busy"] = True
            for kid in host.winfo_children():
                kid.destroy()
            st["vars"] = []
            st["rows"] = list(rows)
            for it in rows:
                keep = tk.BooleanVar(master=root, value=True)
                when = time.strftime("%m-%d %H:%M", time.localtime(it.get("ts") or 0))
                text = "%s  %s: %s" % (when, it.get("label") or "?",
                                       (it.get("content") or "")[:78])
                cb = ttk.Checkbutton(host, text=text, variable=keep)
                cb.pack(anchor="w", fill="x", padx=px(4), pady=px(1))
                st["vars"].append((it.get("tag"), keep))
            count.configure(text="待审 %d 句 · 默认全保留" % len(rows))
            refit()
            root.after_idle(refit)
            st["busy"] = False

        def set_all(on):
            for _tag, var in st["vars"]:
                var.set(on)
            status.configure(text="勾到 %s 了, 按「应用」才算数" % ("全" if on else "光"))

        def invert():
            for _tag, var in st["vars"]:
                var.set(not var.get())

        def commit():
            if st["busy"]:
                return
            drop = [tag for tag, var in st["vars"] if not var.get()]
            until = time.time()
            self._out.put(("apply", {"drop": drop, "until": until}))
            status.configure(text="已交给桌宠: 删掉 %d 句, 水位推到此刻" % len(drop))

        def sync_snapshot(snap):
            rows = snap.get("rows") or []
            sig = snap.get("sig") or str(len(rows))
            if sig == st["sig"] and not snap.get("force"):
                return
            st["sig"] = sig
            repaint(rows)
            wm = float(snap.get("watermark") or 0)
            if wm:
                status.configure(text="上次审到 %s · 现在 %d 句待审"
                                 % (time.strftime("%Y-%m-%d %H:%M", time.localtime(wm)),
                                    len(rows)))

        def open_at(x, y):
            try:
                root.deiconify()
                root.geometry("%dx%d+%d+%d" % (W, H, int(x), int(y)))
                root.lift()
            except tk.TclError:
                pass
            sync_vis()

        def minimize():
            if panel_state() == "hidden":
                return
            with contextlib.suppress(tk.TclError):
                root.iconify()
            sync_vis()

        def hide():
            with contextlib.suppress(tk.TclError):
                root.withdraw()
            sync_vis()

        def panel_state():
            return self._state

        def sync_vis():
            try:
                if not root.winfo_viewable():
                    self._state = "hidden"
                    self._box = (0, 0, 0, 0)
                    return
                self._state = "iconic" if root.state() == "iconic" else "normal"
                self._box = (root.winfo_rootx(), root.winfo_rooty(),
                             root.winfo_width(), root.winfo_height())
            except tk.TclError:
                self._state = "hidden"
                self._box = (0, 0, 0, 0)

        def handle(cmd):
            act = cmd[0]
            if act == "open":
                open_at(cmd[1], cmd[2])
            elif act == "min":
                minimize()
            elif act == "hide":
                hide()
            elif act == "sync":
                sync_snapshot(cmd[1] or {})
            elif act == "probe":
                cmd[1]()
            elif act == "quit":
                root.quit()
                return False
            return True

        def drain():
            while True:
                try:
                    cmd = self._cmds.get_nowait()
                except queue.Empty:
                    break
                if cmd[0] == "quit":
                    handle(cmd)
                    return
                try:
                    handle(cmd)
                except Exception as exc:  # noqa: BLE001
                    self._out.put(("error", repr(exc)))
            sync_vis()
            root.after(80, drain)

        root.after(80, drain)
        try:
            root.mainloop()
        except Exception as exc:
            from launcher import report_fault
            report_fault("reviewui._loop", exc)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    win = ReviewWindow(1.0)
    if not win.start():
        print("起不来:", win._why)
        raise SystemExit(1)
    now = time.time()
    win.sync({"sig": "demo", "watermark": now - 60,
              "rows": [{"tag": "t%d" % i, "ts": now - i * 9,
                        "label": "他说" if i % 2 == 0 else "她说",
                        "content": "演示句子 %d —— 今天先把答辩稿改完" % i}
                       for i in range(12)]})
    win.open_at(200, 120)
    deadline = time.time() + 25
    while time.time() < deadline:
        for act in win.pop_actions():
            print("收到:", act)
        time.sleep(0.2)
    win.close()
    print("closed, state=", win.panel_state())