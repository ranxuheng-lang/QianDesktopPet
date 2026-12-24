# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
'''Codex notify 钩子入口。

Codex 每轮对话结束时会执行 notify 里登记的命令, 并把事件 JSON 作为最后一个参数:
    千小姐桌宠.exe --wakeup {'type':'agent-turn-complete', ...}
    pythonw.exe D:' + chr(92) + '桌宠' + chr(92) + 'wakeup.py {'...}
本文件只做一件事: 让桌宠立刻出现(已在跑就唤醒, 没跑就后台拉起)。
要求: 极快退出, 任何情况下都不许抛异常、不许往 stdout 写东西。
'''
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def run(argv=None):
    # argv 只为兼容 wakeup.run(argv) 的调用形状留着: 唤醒只看有没有进程活着,
    # 事件 JSON 一个字都不影响动作, 解析它是纯浪费(也省掉一次列表拷贝)。
    try:                       # Codex 又活跃了 -> 取消「用户主动退出」的静默标记
        import launcher as L
        (L.APP_DIR / 'pet.disabled').unlink()
    except OSError:
        pass
    except Exception:
        pass
    try:
        import launcher as L
        if not L.wake_pet():
            L.start_pet()
    except BaseException:
        try:
            import launcher as _L
            _L.log('wakeup 异常: %r' % (sys.exc_info()[1],))
        except BaseException:
            pass
    os._exit(0)


if __name__ == '__main__':
    run()
