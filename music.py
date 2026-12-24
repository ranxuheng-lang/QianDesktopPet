# -*- coding: utf-8 -*-
"""RXH@2026 v31: 音乐感知 —— 用 Windows SMTC 看"现在放的是什么歌"。

只读: 不控制播放、不联网、不写盘。PowerShell 桥在后台线程里跑,
任何失败都退化成"没听到东西", 主线程永远不被它拖住。
"""
from __future__ import annotations

import subprocess
import threading
import time

__all__ = ["MusicWatch", "WATERMARK", "KEYS", "PS_SCRIPT"]

WATERMARK = "RXH@2026 v31"
KEYS = ("music_on", "music_poll_sec")
DEFAULT_POLL_SEC = 60.0
POLL_LO, POLL_HI = 15.0, 600.0
QUEUE_MAX = 3

# PS5.1 才有的 WinRT 桥; pwsh7/comtypes 都不保证在场, 所以走系统 powershell。
PS_SCRIPT = """
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($WinRtTask, $ResultType) {
  $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $asTask.Invoke($null, @($WinRtTask))
  $netTask.Wait(5000) | Out-Null
  $netTask.Result
}
$tm = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$op = $tm::RequestAsync()
$mgr = Await $op ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
if (-not $mgr) { "ERRMGR"; exit }
$s = $mgr.GetCurrentSession()
if (-not $s) { "NOSESSION"; exit }
$pi = $s.GetCurrentPlaybackInformation()
$ti = $s.GetTimelineProperties()
"{0}|{1}|{2}" -f $pi.PlaybackStatus, $ti.Title, $ti.Artist
"""


def _flag(cfg, key, default=False):
    try:
        v = cfg.get(key, default)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "on", "true", "yes", "y", "开", "开启", "启用", "是")
        return bool(v)
    except Exception:  # noqa: BLE001
        return bool(default)


class MusicWatch:
    """后台轮询 SMTC -> 把"换歌/开始放/停了"排进队列, 主线程 drain 走。"""

    def __init__(self, cfg=None, log=None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.log = log if callable(log) else (lambda _t: None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._last = None          # (status, title, artist)
        self._queue = []
        self._errors = 0
        self._next_at = 0.0

    def configure(self, cfg):
        if isinstance(cfg, dict):
            self.cfg = cfg

    def enabled(self) -> bool:
        return _flag(self.cfg, KEYS[0], False)

    def _poll_sec(self) -> float:
        try:
            v = float(self.cfg.get(KEYS[1], DEFAULT_POLL_SEC))
        except Exception:  # noqa: BLE001
            v = DEFAULT_POLL_SEC
        return max(POLL_LO, min(POLL_HI, v)) if v > 0 else DEFAULT_POLL_SEC

    # ---------------------------------------------------------------- 线程
    def start(self):
        try:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="qwen-music",
                                            daemon=True)
            self._thread.start()
        except Exception as exc:  # noqa: BLE001
            self._errors += 1
            try:
                self.log("音乐线程起不来: %r" % (exc,))
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        try:
            self._stop.set()
        except Exception:  # noqa: BLE001
            pass

    def _loop(self):
        while not self._stop.is_set():
            try:
                if self.enabled() and time.time() >= self._next_at:
                    self._next_at = time.time() + self._poll_sec()
                    self._sample_once()
            except Exception as exc:  # noqa: BLE001
                self._errors += 1
                try:
                    self.log("音乐轮询失败: %r" % (exc,))
                except Exception:  # noqa: BLE001
                    pass
            self._stop.wait(2.0)

    def _sample_once(self):
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                 "Bypass", "-Command", PS_SCRIPT],
                capture_output=True, text=True, timeout=10,
                creationflags=0x08000000,      # CREATE_NO_WINDOW
            )
            line = (out.stdout or "").strip().splitlines()
            cur = line[-1].strip() if line else ""
        except Exception as exc:  # noqa: BLE001
            self._errors += 1
            try:
                self.log("SMTC 桥失败: %r" % (exc,))
            except Exception:  # noqa: BLE001
                pass
            return
        if not cur or cur in ("NOSESSION", "ERRMGR"):
            cur = ""
        parts = [p.strip() for p in cur.split("|")]
        while len(parts) < 3:
            parts.append("")
        snap = (parts[0], parts[1], parts[2])
        if snap == self._last:
            return
        old = self._last
        self._last = snap
        if not snap[1]:
            if old and old[1]:
                self._push({"kind": "stopped", "title": old[1], "artist": old[2]})
            return
        if snap[0].lower().startswith("playing"):
            same = bool(old) and old[1] == snap[1]
            self._push({"kind": "same" if same else "track",
                        "title": snap[1], "artist": snap[2], "status": snap[0]})

    def _push(self, ev):
        with self._lock:
            self._queue.append(ev)
            del self._queue[:-QUEUE_MAX]

    # ---------------------------------------------------------------- 主线程
    def drain(self):
        """取走积压的事件(最多 QUEUE_MAX 条); 没开闸就顺手把线程叫醒。"""
        try:
            if self.enabled() and (self._thread is None or not self._thread.is_alive()):
                self.start()
            if not self.enabled():
                with self._lock:
                    self._queue.clear()
                return []
            with self._lock:
                out, self._queue = self._queue, []
            return out
        except Exception:  # noqa: BLE001
            return []

    def now_playing(self):
        return self._last if (self._last and self._last[1]) else None

    def status_line(self) -> str:
        try:
            if not self.enabled():
                return "%s 音乐感知: 关" % WATERMARK
            np = self.now_playing()
            who = ("%s - %s (%s)" % (np[2] or "?", np[1], np[0])) if np else "没在放"
            return "%s 音乐感知: 开 · %s · 每%d秒看一次" % (
                WATERMARK, who, int(self._poll_sec()))
        except Exception:  # noqa: BLE001
            return "%s 音乐感知: 读数失败" % WATERMARK
