# -*- coding: utf-8 -*-
"""极简 Win32 分层窗口(Per-Pixel Alpha), 只依赖标准库 + Pillow。

- UpdateLayeredWindow 呈现带 alpha 的画面, 立绘边缘干净, 不会有一块白底;
- 内置拖动 / 单击 / 双击 / 右键菜单;
- SetWindowRgn 让完全透明的地方不挡鼠标;
- SetTimer 驱动 on_tick, 用来做动画与轮询。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import (CFUNCTYPE, POINTER, Structure, byref, c_ubyte, c_uint, c_void_p,
                    c_wchar_p, c_int, c_long, c_ushort, c_size_t, c_ssize_t, sizeof)
from ctypes import wintypes as wt

# ---- 自己定义 Win32 类型别名(不同 Python 版本的 ctypes.wintypes 覆盖不全) ----
HANDLE = HWND = HDC = HBITMAP = HGDIOBJ = HRGN = HMENU = HINSTANCE = HMODULE = \
    HICON = HBRUSH = LPVOID = c_void_p
LPCWSTR = c_wchar_p
BOOL = c_int
UINT = c_uint
UINT_PTR = c_size_t
DWORD = c_uint
WORD = c_ushort
LONG = c_long
ATOM = c_ushort
WPARAM = c_size_t
LPARAM = c_ssize_t
LRESULT = c_ssize_t
MSG = wt.MSG
RECT = wt.RECT
# ------------------------------------------------------------------------------


from PIL import Image

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080

WM_TIMER = 0x0113
WM_HOTKEY = 0x0312
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_MOUSEMOVE = 0x0200
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_NULL = 0x0000

SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_HIDE = 0
SW_SHOW = 5

TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_SEPARATOR = 0x0001
MF_CHECKED = 0x0008
MF_UNCHECKED = 0x0010

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000        # 按住不放不要连发

AC_SRC_OVER = 0x00
ULW_ALPHA = 0x00000002
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0
RDH_RECTANGLES = 1
IDC_ARROW = 32512



class POINT(Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class SIZE(Structure):
    _fields_ = [("cx", LONG), ("cy", LONG)]


class BLENDFUNCTION(Structure):
    _fields_ = [("BlendOp", c_ubyte), ("BlendFlags", c_ubyte),
                ("SourceConstantAlpha", c_ubyte), ("AlphaFormat", c_ubyte)]


class BITMAPINFOHEADER(Structure):
    _fields_ = [("biSize", DWORD), ("biWidth", LONG), ("biHeight", LONG),
                ("biPlanes", WORD), ("biBitCount", WORD),
                ("biCompression", DWORD), ("biSizeImage", DWORD),
                ("biXPelsPerMeter", LONG), ("biYPelsPerMeter", LONG),
                ("biClrUsed", DWORD), ("biClrImportant", DWORD)]


class BITMAPINFO(Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", DWORD * 3)]


class RECTL(Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class RGNDATAHEADER(Structure):
    _fields_ = [("dwSize", DWORD), ("iType", DWORD), ("nCount", DWORD),
                ("nRgnSize", DWORD), ("rcBound", RECTL)]


class WNDCLASSEXW(Structure):
    _fields_ = [("cbSize", UINT), ("style", UINT), ("lpfnWndProc", c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", HINSTANCE), ("hIcon", HICON),
                ("hCursor", HANDLE), ("hbrBackground", HBRUSH),
                ("lpszMenuName", LPCWSTR), ("lpszClassName", LPCWSTR),
                ("hIconSm", HICON)]


WNDPROC = CFUNCTYPE(LRESULT, HWND, c_uint, WPARAM, LPARAM)

user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [HWND, c_uint, WPARAM, LPARAM]
user32.CreateWindowExW.restype = HWND
user32.CreateWindowExW.argtypes = [DWORD, LPCWSTR, LPCWSTR, DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   HWND, HMENU, HINSTANCE, LPVOID]
user32.UpdateLayeredWindow.restype = BOOL
user32.UpdateLayeredWindow.argtypes = [HWND, HDC, POINTER(POINT), POINTER(SIZE),
                                       HDC, POINTER(POINT), UINT,
                                       POINTER(BLENDFUNCTION), DWORD]
user32.SetWindowPos.restype = BOOL
user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.GetCursorPos.restype = BOOL
user32.GetCursorPos.argtypes = [POINTER(POINT)]
user32.SetForegroundWindow.restype = BOOL
user32.PostMessageW.restype = BOOL
user32.PostMessageW.argtypes = [HWND, c_uint, WPARAM, LPARAM]
user32.ShowWindow.restype = ctypes.c_int
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.DestroyWindow.restype = BOOL
user32.GetDC.restype = HDC
user32.ReleaseDC.restype = ctypes.c_int
user32.SetCapture.restype = HWND
user32.GetCapture.restype = HWND
user32.ReleaseCapture.restype = BOOL
user32.SetWindowRgn.restype = ctypes.c_int
user32.SetWindowRgn.argtypes = [HWND, HRGN, BOOL]
user32.CreatePopupMenu.restype = HMENU
user32.AppendMenuW.restype = BOOL
user32.AppendMenuW.argtypes = [HMENU, UINT, UINT_PTR, LPCWSTR]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.TrackPopupMenu.argtypes = [HMENU, UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, HWND, LPVOID]
user32.DestroyMenu.restype = BOOL
user32.LoadCursorW.restype = HANDLE
user32.LoadCursorW.argtypes = [HINSTANCE, c_void_p]
user32.RegisterClassExW.restype = ATOM
gdi32.CreateCompatibleDC.restype = HDC
gdi32.CreateCompatibleDC.argtypes = [HDC]
gdi32.CreateDIBSection.restype = HBITMAP
gdi32.CreateDIBSection.argtypes = [HDC, POINTER(BITMAPINFO), ctypes.c_uint,
                                   POINTER(c_void_p), HANDLE, ctypes.c_uint]
gdi32.SelectObject.restype = HGDIOBJ
gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
gdi32.DeleteObject.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [HGDIOBJ]
gdi32.DeleteDC.restype = ctypes.c_int
gdi32.DeleteDC.argtypes = [HDC]
gdi32.ExtCreateRegion.restype = HRGN
kernel32.GetModuleHandleW.restype = HMODULE
kernel32.GetModuleHandleW.argtypes = [LPCWSTR]
# —— 统一补齐参数类型 ——
# 句柄(HDC/HWND 等)是 64 位指针宽度的值, 未声明 argtypes 时 ctypes 按 C int
# 传递, 一旦句柄值 >= 0x80000000 就会抛
#   ArgumentError: argument 2: OverflowError: int too long to convert
# 典型触发点: ReleaseDC(None, screen_dc)。
user32.GetDC.argtypes = [HWND]
user32.ReleaseDC.argtypes = [HWND, HDC]
user32.SetForegroundWindow.argtypes = [HWND]
user32.SetCapture.argtypes = [HWND]
user32.GetCapture.argtypes = []
user32.ReleaseCapture.argtypes = []
user32.CreatePopupMenu.argtypes = []
user32.DestroyMenu.argtypes = [HMENU]
user32.DestroyWindow.argtypes = [HWND]
user32.RegisterClassExW.argtypes = [c_void_p]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetMessageW.restype = BOOL          # 保持 c_int: 才能拿到 -1 的错误语义
user32.GetMessageW.argtypes = [POINTER(MSG), HWND, UINT, UINT]
user32.TranslateMessage.argtypes = [POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DispatchMessageW.argtypes = [POINTER(MSG)]
user32.SetTimer.argtypes = [HWND, UINT_PTR, UINT, c_void_p]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetDpiForSystem.argtypes = []
user32.SetProcessDPIAware.argtypes = []
user32.SetProcessDpiAwarenessContext.argtypes = [c_void_p]
user32.SystemParametersInfoW.argtypes = [UINT, UINT, c_void_p, UINT]
user32.RegisterHotKey.argtypes = [HWND, UINT, UINT, UINT]
user32.RegisterHotKey.restype = BOOL
user32.UnregisterHotKey.argtypes = [HWND, UINT]
user32.UnregisterHotKey.restype = BOOL

_windows: dict[int, "LayeredWindow"] = {}
_proc_refs: list = []
_class_registered = [False]


def _wndproc(hwnd, msg, wparam, lparam):
    win = _windows.get(hwnd)
    if win is not None:
        try:
            r = win._handle(msg, wparam, lparam)
            if r is not None:
                return r
        except Exception as exc:  # noqa: BLE001 - 回调异常不能拖垮消息循环
            try:
                print("wndproc error: %r" % (exc,), file=sys.stderr)
            except Exception:  # noqa: BLE001
                pass
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_GLOBAL_PROC = WNDPROC(_wndproc)
_proc_refs.append(_GLOBAL_PROC)


def set_dpi_aware() -> float:
    """打开 Per-Monitor v2 感知, 返回缩放倍数(1.0 = 96dpi)。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass
    try:
        dpi = user32.GetDpiForSystem()
        if dpi:
            return dpi / 96.0
    except Exception:  # noqa: BLE001
        pass
    return 1.0


def work_area() -> tuple[int, int, int, int]:
    """主显示器去掉任务栏后的可用区域 (left, top, right, bottom)。"""
    rect = RECT()
    try:
        if user32.SystemParametersInfoW(0x0030, 0, byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, user32.GetSystemMetrics(0) or 1920, user32.GetSystemMetrics(1) or 1080


def parse_hotkey(spec: str) -> tuple:
    """'ctrl+alt+q' / 'ctrl+shift+f12' -> (modifiers, vk)。认不出来返回 None。"""
    if not spec:
        return None
    names = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
             "option": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN,
             "super": MOD_WIN, "meta": MOD_WIN}
    mods = 0
    key = ""
    for part in str(spec).replace("'", "").split("+"):
        p = part.strip().lower()
        if not p:
            continue
        if p in names:
            mods |= names[p]
        else:
            key = p
    if not key:
        return None
    if not mods:
        # 不带修饰键的全局热键会把系统里正常敲的这个字母吃掉, 宁可拒绝注册
        return None
    if len(key) == 1:
        ch = key[0]
        if "a" <= ch <= "z":
            return mods | MOD_NOREPEAT, ord(ch.upper())
        if "0" <= ch <= "9":
            return mods | MOD_NOREPEAT, ord(ch)
        return None
    if key.startswith("f") and key[1:].isdigit():
        n = int(key[1:])
        if 1 <= n <= 24:
            return mods | MOD_NOREPEAT, 0x70 + (n - 1)      # VK_F1
        return None
    vk = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
          "esc": 0x1B, "escape": 0x1B, "up": 0x26, "down": 0x28,
          "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
          "insert": 0x2D, "delete": 0x2E, "printscreen": 0x2C}.get(key)
    return (mods | MOD_NOREPEAT, vk) if vk else None


def _premultiply_bgra(im: Image.Image) -> bytes:
    """RGBA -> 预乘 BGRA 字节串(UpdateLayeredWindow 要求预乘)。"""
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    r, g, b, a = im.split()
    rgb = Image.merge("RGB", (r, g, b))
    pm = Image.composite(rgb, Image.new("RGB", im.size, (0, 0, 0)), a)
    pr, pg, pb = pm.split()
    return Image.merge("RGBA", (pb, pg, pr, a)).tobytes()


class LayeredWindow:
    """无边框 / 置顶 / 逐像素透明的窗口。"""

    CLASS = "CodexTokenPetWnd"

    def __init__(self, x: int, y: int, w: int, h: int):
        self.hwnd = None
        self.pos = [int(x), int(y)]
        self.size = [int(w), int(h)]
        self.visible = True
        self.topmost = True
        self._press = None          # [grab_dx, grab_dy, start_cx, start_cy]
        self._press_t = 0.0         # RXH@2026 v26: 左键按下时刻, 用于区分"戳"与"抚摸"
        self.dragging = False
        self._dib = None            # cached premultiplied surface
        self._bits = None
        self._mem_dc = None
        self._surf_size = None
        # 回调
        self.on_tick = None
        self.on_click = None        # (x, y, held) -> bool 已处理; held=按下秒数
        self.on_dblclick = None
        self.on_rclick = None
        self.on_closed = None
        self.on_dragged = None      # drag end -> (nx, ny)
        self.on_dragstart = None    # drag begin
        self.on_dragmove = None     # every move while dragging -> (nx, ny)
        self.on_hotkey = None       # 全局热键按下 -> (hotkey_id)
        self._hotkeys = {}          # id -> (mods, vk)
        self._owner_tid = None      # 建窗线程 id: DestroyWindow 只认它(E-15 实测)

    # ---------------------------------------------------------------- 生命周期
    def create(self, title: str = "Codex 桌宠"):
        inst = kernel32.GetModuleHandleW(None)
        if not _class_registered[0]:
            wc = WNDCLASSEXW()
            wc.cbSize = sizeof(wc)
            wc.lpfnWndProc = ctypes.cast(_GLOBAL_PROC, c_void_p).value
            wc.hInstance = inst
            wc.hCursor = user32.LoadCursorW(None, c_void_p(IDC_ARROW))
            wc.lpszClassName = self.CLASS
            atom = user32.RegisterClassExW(byref(wc))
            if not atom:
                err = ctypes.get_last_error()
                if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                    raise OSError("RegisterClassExW 失败: %d" % err)
            _class_registered[0] = True
        ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        self.hwnd = user32.CreateWindowExW(ex, self.CLASS, title, WS_POPUP,
                                           self.pos[0], self.pos[1], self.size[0],
                                           self.size[1], None, None, inst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败: %d" % ctypes.get_last_error())
        _windows[self.hwnd] = self
        self._owner_tid = kernel32.GetCurrentThreadId()
        user32.ShowWindow(self.hwnd, SW_SHOW)
        return self

    def _free_surface(self):
        if self._dib:
            gdi32.DeleteObject(self._dib)
        if self._mem_dc:
            gdi32.DeleteDC(self._mem_dc)
        self._dib = None
        self._bits = None
        self._mem_dc = None
        self._surf_size = None

    def _paint(self, x, y, w, h):
        # Blit the cached premultiplied surface at screen (x, y)
        screen_dc = user32.GetDC(None)
        pt_dst = POINT(int(x), int(y))
        size = SIZE(int(w), int(h))
        pt_src = POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        ok = user32.UpdateLayeredWindow(self.hwnd, screen_dc, byref(pt_dst), byref(size),
                                        self._mem_dc, byref(pt_src), SWP_NOACTIVATE,
                                        byref(blend), ULW_ALPHA)
        user32.ReleaseDC(None, screen_dc)
        return ok

    def reposition(self, x, y):
        # Move by re-blitting the cached surface: no rebuild, no flicker
        self.pos = [int(x), int(y)]
        if not self.hwnd:
            return
        if self._dib and self.visible and self._surf_size:
            if self._paint(self.pos[0], self.pos[1], self._surf_size[0], self._surf_size[1]):
                return
        user32.SetWindowPos(self.hwnd, None, self.pos[0], self.pos[1], 0, 0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def _grab_offset(self, wx, wy):
        pt = POINT()
        if user32.GetCursorPos(byref(pt)):
            cx, cy = pt.x, pt.y
        else:
            cx, cy = self.pos[0] + wx, self.pos[1] + wy
        return [cx - self.pos[0], cy - self.pos[1], cx, cy]

    # FIXDRAG20261215: 拖拽时的"人物占位盒" = (立绘宽, 立绘高, 立绘在画布内 px, py)。
    # 由 pet.on_drag_start 置上, pet.on_dragged 清空; None 时退回旧的整幅画布夹法。
    _drag_hold = None

    def _clamp_pos(self, nx, ny):
        ax, ay, ar, ab = work_area()
        hold = self._drag_hold
        if hold:
            # 拖的是"她这个人", 不是这幅画布。画布会随 HUD/对话卡/气泡长高
            # (本机实测: 安静态高 349, 开卡片+说话高 710), 按画布夹会把想放到
            # 地板上的她顶回上半屏, 松手后 _apply_anchor 又按新画布尺寸把她拽
            # 回来 —— 一来一回就是"拖动之后上下乱窜"。这里只保证立绘本体在屏内:
            # 头顶不出屏、脚底不穿地板, 画布多出来的面板部分出屏被裁掉即可。
            sw, sh, lpx, lpy = (int(v) for v in hold)
            lo = ax - lpx
            nx = max(lo, min(int(nx), max(lo, ar - lpx - sw)))
            top = int(ny) + lpy                        # 头顶的屏幕 y
            top = max(ay, min(top, max(ay, ab - sh)))  # 头不顶出屏, 脚不穿地板
            return nx, top - lpy
        w, h = self.size
        nx = max(ax, min(int(nx), max(ax, ar - w)))
        ny = max(ay, min(int(ny), max(ay, ab - h)))
        return nx, ny

    # ------------------------------------------------------------------- 热键
    def register_hotkey(self, spec: str, hot_id: int = 1) -> bool:
        """注册一个系统级热键(桌宠没焦点也能按)。失败通常是撞了别人的快捷键。"""
        parsed = parse_hotkey(spec)
        if not parsed or not self.hwnd:
            return False
        mods, vk = parsed
        ctypes.set_last_error(0)
        if not user32.RegisterHotKey(self.hwnd, hot_id, mods, vk):
            self._hotkeys.pop(hot_id, None)
            return False
        self._hotkeys[hot_id] = (mods, vk)
        return True

    def unregister_hotkey(self, hot_id: int) -> None:
        """注销其中一个热键。重绑之前必须先注销: 同一个 hwnd + 同一个 id 再注册,
        RegisterHotKey 会直接回 ERROR_HOTKEY_ALREADY_REGISTERED。"""
        if self._hotkeys.pop(hot_id, None) is None or not self.hwnd:
            return
        try:
            user32.UnregisterHotKey(self.hwnd, hot_id)
        except Exception:  # noqa: BLE001
            pass

    def unregister_hotkeys(self) -> None:
        for hot_id in list(self._hotkeys):
            self.unregister_hotkey(hot_id)

    def destroy(self):
        if self.hwnd:
            # R15(a) 护栏: DestroyWindow 只能由建窗线程调; 其它线程调会被系统直接拒绝
            # (E-15 实测: 返回 0, lasterr=5 ERROR_ACCESS_DENIED, 窗口原封不动)。
            # 现网 quit() 走主线程(on_tick->pump_ipc), 打不到这条, 留着防以后挪线程。
            if self._owner_tid is not None and \
                    kernel32.GetCurrentThreadId() != self._owner_tid:
                self.close()        # PostMessage(WM_CLOSE), 交回建窗线程去拆
                return
            self.unregister_hotkeys()
            hwnd, self.hwnd = self.hwnd, None
            # R15(b) 真修: _windows 的映射必须留到 DestroyWindow 【之后】再弹。
            # WM_DESTROY 是在 DestroyWindow 里同步派发的, 而 _wndproc 头一步就是
            # _windows.get(hwnd) —— 先弹就查不到窗口对象, 落进 DefWindowProcW,
            # _handle 里的 PostQuitMessage 永远不执行, run_message_loop 的 GetMessageW
            # 就此堵死: 窗口拆了, 进程却不退, 只能等看门狗强杀。
            # (E-15 实测: 先弹=循环不退出; 后弹=GetMessage 返回 0, 正常退出)
            user32.DestroyWindow(hwnd)
            _windows.pop(hwnd, None)
            self.visible = False
            # 句柄没了 -> move/resize/reposition/show_image/set_region 全部自动变空操作。
            # 不然 quit 之后同一次 tick 的收尾还会拿死句柄去 UpdateLayeredWindow,
            # 得 1400(ERROR_INVALID_WINDOW_HANDLE), 日志里凭空多一条 traceback。
        self._free_surface()

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ------------------------------------------------------------------- 几何
    def move(self, x: int, y: int, repaint=False):
        # FIXDRAG20261215: 只在"画布尺寸和已贴的 surface 不一致"时才走整幅重贴,
        # 平时照旧 SetWindowPos —— 呼吸浮动每 80ms 调一次这里, 无条件
        # UpdateLayeredWindow 会把整张画布反复重贴, 白烧 CPU 还会掉帧。
        self.pos = [int(x), int(y)]
        if not self.hwnd:
            return
        if repaint or (self._dib and self.visible and self._surf_size
                       and tuple(self._surf_size) != (self.size[0], self.size[1])):
            self.reposition(x, y)
            return
        user32.SetWindowPos(self.hwnd, None, self.pos[0], self.pos[1], 0, 0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def resize(self, w: int, h: int):
        self.size = [int(w), int(h)]
        if self.hwnd:
            user32.SetWindowPos(self.hwnd, None, 0, 0, self.size[0], self.size[1],
                                SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)

    def set_visible(self, flag: bool):
        if not self.hwnd or self.visible == flag:
            return
        self.visible = flag
        user32.ShowWindow(self.hwnd, SW_SHOW if flag else SW_HIDE)

    # ------------------------------------------------------------------- 画面
    def show_image(self, im: Image.Image):
        if not self.hwnd or not self.visible:
            return
        w, h = im.size
        self.size = [w, h]
        data = _premultiply_bgra(im)
        if self._dib is None or self._surf_size != (w, h):
            self._free_surface()
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bmi.bmiHeader.biSizeImage = len(data)
            screen_dc = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            user32.ReleaseDC(None, screen_dc)
            bits = c_void_p()
            dib = gdi32.CreateDIBSection(mem_dc, byref(bmi), DIB_RGB_COLORS, byref(bits),
                                         None, 0)
            if not dib or not mem_dc:
                if mem_dc:
                    gdi32.DeleteDC(mem_dc)
                raise OSError("CreateDIBSection failed: %d" % ctypes.get_last_error())
            gdi32.SelectObject(mem_dc, dib)
            self._mem_dc = mem_dc
            self._dib = dib
            self._bits = bits
            self._surf_size = (w, h)
        ctypes.memmove(self._bits, data, len(data))
        if not self._paint(self.pos[0], self.pos[1], w, h):
            raise OSError("UpdateLayeredWindow failed: %d" % ctypes.get_last_error())

    def set_region(self, rects, cell: int = 4):
        """限制窗口命中区域, 完全透明的地方不挡鼠标。rects 以 cell 为单位。"""
        if not self.hwnd:
            return
        scaled = [(x0 * cell, y0 * cell, x1 * cell, y1 * cell) for x0, y0, x1, y1 in rects]
        scaled = [r for r in scaled if r[2] > r[0] and r[3] > r[1]]
        if not scaled:
            user32.SetWindowRgn(self.hwnd, None, True)
            return
        minx = min(r[0] for r in scaled); miny = min(r[1] for r in scaled)
        maxx = max(r[2] for r in scaled); maxy = max(r[3] for r in scaled)
        n = len(scaled)
        hdr = RGNDATAHEADER()
        hdr.dwSize = sizeof(RGNDATAHEADER)
        hdr.iType = RDH_RECTANGLES
        hdr.nCount = n
        hdr.nRgnSize = n * 16
        hdr.rcBound = RECTL(minx, miny, maxx, maxy)
        total = sizeof(RGNDATAHEADER) + n * 16
        buf = (ctypes.c_char * total)()
        ctypes.memmove(buf, byref(hdr), sizeof(hdr))
        base = ctypes.addressof(buf) + sizeof(hdr)
        for i, (x0, y0, x1, y1) in enumerate(scaled):
            r = RECTL(x0, y0, x1, y1)
            ctypes.memmove(base + i * 16, byref(r), 16)
        rgn = gdi32.ExtCreateRegion(None, total, buf)
        if rgn:
            user32.SetWindowRgn(self.hwnd, rgn, True)
            gdi32.DeleteObject(rgn)

    # ------------------------------------------------------------------- 菜单
    def popup_menu(self, items, pos=None):
        """items: [("sep",) | (id, 文本[, 是否勾选])]; 返回选中的 id 或 None。"""
        if not self.hwnd:
            return None
        menu = user32.CreatePopupMenu()
        if not menu:
            return None
        valid = set()
        def fill(parent, rows):
            for row in rows:
                mid = row[0]
                if mid == "sep":
                    ok = user32.AppendMenuW(parent, MF_SEPARATOR, 0, None)
                elif mid == "group":
                    child = user32.CreatePopupMenu()
                    if not child:
                        raise ctypes.WinError()
                    ok = user32.AppendMenuW(parent, 0x0010, child, row[1])
                    if ok:
                        fill(child, row[2])
                    else:
                        user32.DestroyMenu(child)
                else:
                    valid.add(mid)
                    flag = MF_CHECKED if len(row)>2 and row[2] else MF_UNCHECKED
                    ok = user32.AppendMenuW(parent, MF_STRING|flag, mid, row[1])
                if not ok:
                    raise ctypes.WinError()
        try:
            fill(menu,items)
        except Exception:
            user32.DestroyMenu(menu)
            raise
        pt = POINT()
        if pos:
            pt.x, pt.y = int(pos[0]), int(pos[1])
        else:
            user32.GetCursorPos(byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                    pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        return cmd if cmd in valid else None

    def notice(self, title, message, confirm=False):
        show = user32.MessageBoxW
        show.argtypes = [HWND, LPCWSTR, LPCWSTR, UINT]
        show.restype = ctypes.c_int
        return show(self.hwnd, message, title, 0x40000 | (0x124 if confirm else 0x40)) == 6

    # --------------------------------------------------------------- 消息处理
    def _handle(self, msg, wparam, lparam):
        if msg == WM_TIMER:
            if self.on_tick:
                self.on_tick()
            return 0
        if msg == WM_HOTKEY:
            if self.on_hotkey:
                self.on_hotkey(int(wparam))
            return 0
        if msg in (WM_LBUTTONDOWN, WM_LBUTTONDBLCLK, WM_MOUSEMOVE, WM_LBUTTONUP):
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if msg == WM_LBUTTONDOWN:
                self._press = self._grab_offset(x, y)
                self._press_t = time.time()   # RXH@2026 v26
                self.dragging = False
                user32.SetCapture(self.hwnd)
                return 0
            if msg == WM_LBUTTONDBLCLK:
                if self.on_dblclick:
                    self.on_dblclick(x, y)
                return 0
            if msg == WM_MOUSEMOVE and self._press is not None:
                pt = POINT()
                if not user32.GetCursorPos(byref(pt)):
                    return 0
                if not self.dragging:
                    if abs(pt.x - self._press[2]) <= 3 and abs(pt.y - self._press[3]) <= 3:
                        return 0
                    self.dragging = True
                    if self.on_dragstart:
                        self.on_dragstart()
                nx, ny = self._clamp_pos(pt.x - self._press[0], pt.y - self._press[1])
                if self.on_dragmove and self.on_dragmove(nx, ny):
                    return 0
                if [nx, ny] != self.pos:
                    self.reposition(nx, ny)
                return 0
            if msg == WM_LBUTTONUP:
                was_drag = self.dragging
                self._press = None
                self.dragging = False
                user32.ReleaseCapture()
                if not was_drag:
                    if self.on_click:
                        # RXH@2026 v26: 把按住时长一起交出去(长按=抚摸)
                        held = time.time() - self._press_t if self._press_t else 0.0
                        self._press_t = 0.0
                        self.on_click(x, y, held)
                elif self.on_dragged:
                    self.on_dragged(self.pos[0], self.pos[1])
                return 0
        if msg == WM_RBUTTONUP:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if self.on_rclick:
                self.on_rclick(x, y)
            return 0
        if msg == WM_CLOSE:
            if self.on_closed:
                self.on_closed()
            else:
                self.destroy()
            return 0
        if msg == WM_DESTROY:
            _windows.pop(self.hwnd, None)
            user32.PostQuitMessage(0)
            return 0
        return None


def run_message_loop(win: LayeredWindow, tick_ms: int = 120) -> None:
    user32.SetTimer(win.hwnd, 1, int(tick_ms), None)
    msg = MSG()
    while True:
        r = user32.GetMessageW(byref(msg), None, 0, 0)
        if r in (0, -1):
            break
        user32.TranslateMessage(byref(msg))
        user32.DispatchMessageW(byref(msg))