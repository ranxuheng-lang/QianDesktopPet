# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""千小姐的「感官」 —— 她能感觉到这台机器上正在发生什么。

设计约束(很重要, 别改):
  · 只用标准库 + ctypes, 一次采样控制在毫秒级, 所以可以放在主线程的 tick 里;
    慢的那几项(磁盘/盘符)在模块内部按 30 秒缓存, 不会每秒去碰硬盘。
  · 这一层只负责"感觉到了什么", 不负责"该说什么" —— 说什么/多久说一次在 proactive.py。
  · 绝不联网。联网的见闻在 digest.py, 那个只能在工作线程里调。

她能感觉到的事:
  你离开了一会儿又回来了 / 你走神很久了 / 插了个 U 盘 / 拔了电源 / 电量掉了 /
  C 盘快满了 / 刚刚清出几个 G / CPU 突然很忙 / 内存紧张 / Codex 打开或关掉 /
  你切到某个具体的程序 / 机器重启过了 / 天亮了 / 到点了 / 深夜还在敲键盘
"""
from __future__ import annotations

import ctypes
import os
import shutil
import time

IS_WIN = (os.name == "nt") and hasattr(ctypes, "windll")
_u32 = ctypes.windll.user32 if IS_WIN else None
_k32 = ctypes.windll.kernel32 if IS_WIN else None

SLOW_INTERVAL = 30.0          # 磁盘/盘符这类要碰硬盘的, 半分钟看一次就够


# ------------------------------------------------------------------------- 结构体
class _LASTINPUT(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint), ("dwMemoryLoad", ctypes.c_uint),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class _POWER(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", ctypes.c_int),
                ("BatteryFullLifeTime", ctypes.c_int)]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint), ("dwHighDateTime", ctypes.c_uint)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _ft(v) -> int:
    return (int(v.dwHighDateTime) << 32) | int(v.dwLowDateTime)


# 常见程序 -> 人话名字。名单外的程序一律当"没看见":
# 她不该说出"你正在用 com.some.corp.exe"这种让人后背发凉的话。
APP_LABELS = {
    "chrome.exe": "Chrome", "msedge.exe": "Edge", "firefox.exe": "Firefox",
    "code.exe": "VS Code", "cursor.exe": "Cursor", "idea64.exe": "IDEA",
    "python.exe": "Python", "pythonw.exe": "Python", "cmd.exe": "命令行",
    "windowsterminal.exe": "终端", "wt.exe": "终端", "powershell.exe": "PowerShell",
    "explorer.exe": None, "taskmgr.exe": "任务管理器", "notepad.exe": "记事本",
    "wechat.exe": "微信", "weixin.exe": "微信", "qq.exe": "QQ", "dingtalk.exe": "钉钉",
    "feishu.exe": "飞书", "qqbrowser.exe": "QQ 浏览器", "spotify.exe": "Spotify",
    "netease music.exe": "网易云", "cloudmusic.exe": "网易云音乐",
    "steam.exe": "Steam", "steamwebhelper.exe": None,
    "obs64.exe": "OBS", "discord.exe": "Discord", "telegram.exe": "Telegram",
    "photos.exe": "照片", "wmplayer.exe": "播放器", "mpv.exe": "播放器",
    "potplayer.exe": "PotPlayer", "photosapp.exe": "照片",
    "figma.exe": "Figma", "figma_agent.exe": None, "draw.io.exe": "draw.io",
    "blender.exe": "Blender", "photoshop.exe": "Photoshop",
    "word.exe": "Word", "excel.exe": "Excel", "powerpnt.exe": "PPT",
    "msedgewebview2.exe": None, "applicationframehost.exe": None,
    "searchui.exe": None, "startmenuexperiencehost.exe": None,
    "everything.exe": "Everything", "typora.exe": "Typora",
    "4kvideodownloader.exe": None, "biliju.exe": "哔哩哔哩", "bilibili.exe": "哔哩哔哩",
    "codex.exe": "Codex", "chatgpt.exe": "ChatGPT",
    "iastask.exe": None, "rdclientax.exe": "远程桌面", "mstsc.exe": "远程桌面",
    "devenv.exe": "Visual Studio", "jetbrains rdm.exe": "Rider",
}


# --------------------------------------------------------------------------- 各项感官
def idle_minutes() -> float:
    """距离最后一次动鼠标/敲键盘过了几分钟(你没碰电脑多久, 不是她睡了多久)。"""
    if not IS_WIN:
        return 0.0
    try:
        info = _LASTINPUT()
        info.cbSize = ctypes.sizeof(info)
        if not _u32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        tick = _k32.GetTickCount64()
        return max(0.0, (tick - info.dwTime) / 1000.0 / 60.0)
    except Exception:  # noqa: BLE001
        return 0.0


def cpu_percent(prev) -> tuple:
    """两次 GetSystemTimes 的差值算 CPU 占用; prev 是上一次留下的 (idle, total)。"""
    if not IS_WIN:
        return None, prev
    try:
        i, k, u = _FILETIME(), _FILETIME(), _FILETIME()
        if not _k32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
            return None, prev
        cur = (_ft(i), _ft(k) + _ft(u))
        if not prev:
            return None, cur
        di, dt = cur[0] - prev[0], cur[1] - prev[1]
        if dt <= 0:
            return None, cur
        return round(max(0.0, min(100.0, 100.0 * (1.0 - di / dt))), 1), cur
    except Exception:  # noqa: BLE001
        return None, prev


def memory_percent():
    if not IS_WIN:
        return None
    try:
        st = _MEMSTAT()
        st.dwLength = ctypes.sizeof(st)
        if not _k32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return float(st.dwMemoryLoad)
    except Exception:  # noqa: BLE001
        return None


def power() -> tuple:
    """(插着交流电吗, 电量百分比)。台式机没有电池 -> (True, None)。"""
    if not IS_WIN:
        return None, None
    try:
        ps = _POWER()
        if not _k32.GetSystemPowerStatus(ctypes.byref(ps)):
            return None, None
        ac = {0: False, 1: True}.get(int(ps.ACLineStatus))
        bat = None
        if int(ps.BatteryLifePercent) != 255:
            bat = int(ps.BatteryLifePercent)
        return ac, bat
    except Exception:  # noqa: BLE001
        return None, None


def uptime_minutes():
    if not IS_WIN:
        return None
    try:
        return _k32.GetTickCount64() / 1000.0 / 60.0
    except Exception:  # noqa: BLE001
        return None


def drives_string(mask: int) -> str:
    return "".join(chr(ord("A") + i) for i in range(26) if mask & (1 << i))


def _disk_slow() -> dict:
    """盘符 + 系统盘余量。慢, 由 sample() 内部按 30 秒限流。"""
    out = {"drives": "", "disk_free_gb": None, "disk_used_pct": None, "disk_total_gb": None}
    try:
        if IS_WIN:
            out["drives"] = drives_string(_k32.GetLogicalDrives())
    except Exception:  # noqa: BLE001
        pass
    root = (os.environ.get("SystemDrive") or "C:") + "\\" if IS_WIN else "/"
    try:
        use = shutil.disk_usage(root)
        out["disk_free_gb"] = round(use.free / 1024.0 ** 3, 1)
        out["disk_total_gb"] = round(use.total / 1024.0 ** 3, 1)
        out["disk_used_pct"] = round(100.0 * use.used / use.total, 1) if use.total else None
    except OSError:
        pass
    return out


def _exe_of(hwnd) -> str:
    pid = ctypes.c_uint()
    try:
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        h = _k32.OpenProcess(0x1000, False, pid.value)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint(1024)
            if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return ""
            return (buf.value or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        finally:
            _k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""


def _is_fullscreen(hwnd) -> bool:
    """窗口铺满整个桌面(看片/投屏/全屏写代码) -> 这时候她不该插话。"""
    try:
        r, d = _RECT(), _RECT()
        if not _u32.GetWindowRect(hwnd, ctypes.byref(r)):
            return False
        if not _u32.GetWindowRect(_u32.GetDesktopWindow(), ctypes.byref(d)):
            return False
        w, hgt = r.right - r.left, r.bottom - r.top
        dw, dh = d.right - d.left, d.bottom - d.top
        return dw > 0 and w >= dw - 4 and hgt >= dh - 4
    except Exception:  # noqa: BLE001
        return False


def foreground() -> dict:
    """当前前台是哪个程序。只取程序名, 不读标题正文 —— 标题里可能有他的私事。"""
    out = {"app": "", "app_label": "", "fullscreen": False}
    if not IS_WIN:
        return out
    try:
        hwnd = _u32.GetForegroundWindow()
        if not hwnd:
            return out
        exe = _exe_of(hwnd)
        out["app"] = exe
        if exe and exe in APP_LABELS:
            out["app_label"] = APP_LABELS[exe] or ""
        out["fullscreen"] = _is_fullscreen(hwnd)
    except Exception:  # noqa: BLE001
        pass
    return out


def session_of(hour: int) -> str:
    if hour < 5:
        return "深夜"
    if hour < 8:
        return "清晨"
    if hour < 11:
        return "上午"
    if hour < 14:
        return "午后"
    if hour < 18:
        return "下午"
    if hour < 23:
        return "晚上"
    return "深夜"


_cpu_prev = None               # CPU 要靠跨调用差值, 基准得存在模块里
_slow_cache = (0.0, {})


# ------------------------------------------------------------------------------ 采样
def sample(codex_up=None, slow: bool = True) -> dict:
    """取一份当前状态。主线程每秒调一次也没问题(慢项内部已限流)。"""
    global _cpu_prev, _slow_cache
    now = time.time()
    lt = time.localtime(now)
    cpu, _cpu_prev = cpu_percent(_cpu_prev)
    if slow and (now - _slow_cache[0]) >= SLOW_INTERVAL:
        _slow_cache = (now, _disk_slow())
    slow_vals = _slow_cache[1]
    ac, bat = power()
    fg = foreground()
    return {
        "ts": now,
        "hour": lt.tm_hour, "minute": lt.tm_min, "dow": lt.tm_wday,
        "day": (lt.tm_year, lt.tm_yday),
        "session": session_of(lt.tm_hour),
        "clock": time.strftime("%H:%M", lt),
        "idle_min": round(idle_minutes(), 1),
        "cpu": cpu, "mem_pct": memory_percent(),
        "ac": ac, "battery": bat, "uptime_min": uptime_minutes(),
        "drives": slow_vals.get("drives", ""),
        "disk_free_gb": slow_vals.get("disk_free_gb"),
        "disk_used_pct": slow_vals.get("disk_used_pct"),
        "disk_total_gb": slow_vals.get("disk_total_gb"),
        "app": fg["app"], "app_label": fg["app_label"], "fullscreen": fg["fullscreen"],
        "codex": codex_up,
    }


def _ev(kind, label, detail="", weight=3):
    return {"kind": kind, "label": label, "detail": detail,
            "weight": weight, "at": time.time()}


# ------------------------------------------------------------------------------ 变化
def diff(prev, cur, cfg=None) -> list:
    """对比两份采样 -> "她感觉到了什么"。阈值全在 settings.json 里, 可热改。"""
    cfg = cfg or {}
    if not prev:
        return []
    away = max(2.0, float(cfg.get("senses_away_minutes", 8) or 8))
    gone = max(5.0, float(cfg.get("senses_gone_minutes", 25) or 25))
    disk_low = float(cfg.get("senses_disk_low_gb", 8) or 8)
    out = []
    try:
        # ---- 人的动静
        idle_c = float(cur.get("idle_min") or 0)
        idle_p = float(prev.get("idle_min") or 0)
        if idle_c < 1.0 <= away and idle_p >= away:
            out.append(_ev("back", "你回来了", "离开了 %.0f 分钟" % idle_p, 7))
        if idle_c >= gone > idle_p:
            out.append(_ev("gone", "他走神了", "有 %.0f 分钟没碰电脑" % idle_c, 4))
        # ---- 时间
        if cur.get("day") != prev.get("day"):
            out.append(_ev("new_day", "新的一天", str(cur.get("session", "")), 6))
        if cur.get("session") != prev.get("session"):
            out.append(_ev("session", "时段变了", str(cur.get("session", "")),
                          8 if cur.get("session") == "深夜" else 3))
        if int(cur.get("dow", 0)) == 5 and int(prev.get("dow", 0)) != 5:
            out.append(_ev("weekend", "周六了", "", 5))
        # ---- 机器
        up_c, up_p = cur.get("uptime_min"), prev.get("uptime_min")
        if up_c is not None and up_p is not None and up_c < up_p - 1:
            out.append(_ev("rebooted", "机器重启过了", "开机 %.0f 分钟" % up_c, 7))
        if cur.get("cpu") is not None and prev.get("cpu") is not None:
            if cur["cpu"] >= 85 > prev["cpu"]:
                out.append(_ev("cpu_high", "CPU 很忙", "刚刚 %.0f%%" % cur["cpu"], 4))
        if cur.get("mem_pct") is not None and prev.get("mem_pct") is not None:
            if cur["mem_pct"] >= 88 > prev["mem_pct"]:
                out.append(_ev("mem_high", "内存吃紧", "用了 %.0f%%" % cur["mem_pct"], 4))
        # ---- 电源
        if cur.get("ac") is False and prev.get("ac") is True:
            out.append(_ev("unplug", "拔了电源",
                          ("剩 %d%%" % cur["battery"]) if cur.get("battery") is not None else "", 6))
        if cur.get("ac") is True and prev.get("ac") is False:
            out.append(_ev("plug", "插上电源了", "", 4))
        if cur.get("battery") is not None and prev.get("battery") is not None:
            if cur["battery"] <= 20 < prev["battery"]:
                out.append(_ev("battery_low", "电量不多了", "剩 %d%%" % cur["battery"], 7))
        # ---- 盘
        d_c, d_p = cur.get("drives", ""), prev.get("drives", "")
        added = "".join(ch for ch in d_c if ch not in d_p)
        lost = "".join(ch for ch in d_p if ch not in d_c)
        if added:
            out.append(_ev("new_drive", "多了个盘", "%s: 盘" % added, 6))
        if lost:
            out.append(_ev("drive_gone", "盘拔掉了", "%s: 盘" % lost, 4))
        f_c, f_p = cur.get("disk_free_gb"), prev.get("disk_free_gb")
        if f_c is not None and f_p is not None:
            if 0 <= f_c < disk_low <= f_p:
                out.append(_ev("disk_low", "系统盘快满了", "只剩 %.0f G" % f_c, 7))
            if f_c - f_p >= 3.0:
                out.append(_ev("disk_freed", "腾出空间了", "多出 %.0f G" % (f_c - f_p), 3))
            if f_p - f_c >= 5.0:
                out.append(_ev("disk_grew", "盘一下子少了", "%.0f G 去哪了" % (f_p - f_c), 3))
        # 他在干什么（只认名单里的程序）。
        lab_c, lab_p = cur.get("app_label") or "", prev.get("app_label") or ""
        if lab_c and lab_c != lab_p and idle_c < 1.0:
            out.append(_ev("app_focus", "他在用%s" % lab_c, lab_c, 3))
        if cur.get("fullscreen") and not prev.get("fullscreen"):
            out.append(_ev("fullscreen_on", "全屏了", "", 2))
        # ---- Codex
        if cur.get("codex") is True and prev.get("codex") is False:
            out.append(_ev("codex_up", "Codex 打开了", "", 6))
        if cur.get("codex") is False and prev.get("codex") is True:
            out.append(_ev("codex_down", "Codex 关掉了", "", 4))
    except Exception:  # noqa: BLE001 - 感官出错也不能把桌宠带崩
        return out
    return out


def humanize(s: dict) -> str:
    """把一份采样压成一行字, 给 --senses / --doctor 看。"""
    return ("现在 %s(%s) 空闲%.1f分 CPU%s 内存%s 系统盘%s 电源%s 开机%s 前台%s%s Codex%s" % (
        s.get("clock", "?"), s.get("session", "?"), float(s.get("idle_min") or 0),
        "-" if s.get("cpu") is None else "%d%%" % s["cpu"],
        "-" if s.get("mem_pct") is None else "%d%%" % s["mem_pct"],
        "-" if s.get("disk_free_gb") is None else "剩%.0fG" % s["disk_free_gb"],
        {True: "插着", False: "电池"}.get(s.get("ac"), "-"),
        "-" if s.get("uptime_min") is None else "%.0f分" % s["uptime_min"],
        s.get("app_label") or s.get("app") or "-",
        " 全屏" if s.get("fullscreen") else "",
        {True: "在", False: "不在"}.get(s.get("codex"), "-")))