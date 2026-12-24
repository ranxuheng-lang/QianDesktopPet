# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
'''双击启动千小姐: 保证看门狗 + 桌宠都在跑, 且绝不会出现第二份。'''
from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher as L

WATCH_PORT = 47824


def watchdog_up():
    try:
        c = socket.create_connection(('127.0.0.1', WATCH_PORT), timeout=0.6)
        c.close()
        return True
    except OSError:
        return False


def start_watchdog():
    flags = 0x00000008 | 0x00000200 if os.name == 'nt' else 0
    try:
        subprocess.Popen(L.app_command('watchdog'), cwd=str(L.APP_DIR),
                         creationflags=flags, env=L.child_env(), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception as exc:
        L.log('launch: 看门狗启动失败 %r' % (exc,))


def toast(title, msg):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x40 | 0x1000)
    except Exception:
        pass


def main():
    with contextlib.suppress(OSError):
        (L.APP_DIR / 'pet.disabled').unlink()
    if not watchdog_up():
        start_watchdog()
        time.sleep(1.0)
    L.start_pet()
    for _ in range(16):
        if L.pet_running():
            return 0
        time.sleep(0.5)
    if not watchdog_up():
        start_watchdog()
    L.start_pet()
    for _ in range(16):
        if L.pet_running():
            return 0
        time.sleep(0.5)
    toast('千小姐桌宠', '没能启动桌宠。' + chr(10) + chr(10) + '可以看一眼日志: %s' % L.LOG_PATH)
    return 1


def run(argv=None):
    try:
        return main()
    except SystemExit as _e:
        return _e.code if isinstance(_e.code, int) else 0
    except BaseException:
        try:
            import traceback
            with open(str(L.APP_DIR / 'pet.startup.err'), 'a', encoding='utf-8') as _fh:
                _fh.write('[launch] %s' % traceback.format_exc())
        except OSError:
            pass
        return 1


if __name__ == '__main__':
    sys.exit(run())
