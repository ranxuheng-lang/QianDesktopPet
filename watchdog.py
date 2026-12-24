# -*- coding: utf-8 -*-
"""千小姐桌宠 · 看门狗: 保证 "Codex 一启动, 桌宠就跟着启动"。

为什么需要它:
  * 注册表 HKCU\\...\\Run 只在【登录】时生效, 跟 Codex 启不启动没关系;
  * Codex 会自己重写 ~/.codex/config.toml, 手工加的 notify 钩子会被抹掉(实测就被抹过一次);
  * 桌宠进程万一被杀 / 崩 / 被安全软件清掉, 没有任何东西把它拉回来。

本脚本每 3 秒检查一次: Codex 在跑而桌宠不在 -> 立刻后台把桌宠拉起。
另外每 60 秒检查 notify 钩子是否还在 config.toml 里, 被抹掉就自动补回去。

手动退出: 右键菜单"退出桌宠"会留下 pet.disabled 标记, 看门狗就不再自动复活;
下次 Codex 发通知(wakeup.py)或重新开机时标记自动清除。
"""
from __future__ import annotations

import contextlib
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher as L  # noqa: E402
# RXH@2026 v21: 收件夹(study 与 学习文件)自动定期备份; 模块级导入只做常量计算, 不写盘。
import autobackup  # noqa: E402

WATCH_PORT = 47824
DISABLED = L.APP_DIR / "pet.disabled"
CHECK_SEC = 3.0
HUNG_LIMIT = 3          # 连续 3 轮(约 12 秒)不应答 => 判定卡死, 直接强杀后换新实例
NOTIFY_SEC = 60.0

def boot_time() -> float:
    try:
        import ctypes
        return time.time() - ctypes.windll.kernel32.GetTickCount64() / 1000.0
    except Exception:  # noqa: BLE001
        return 0.0


def quit_by_user() -> bool:
    """pet.disabled 存在且是本次开机之后留下的 -> 用户主动退出的, 别打扰。"""
    try:
        st = DISABLED.stat()
    except OSError:
        return False
    if st.st_mtime >= boot_time():
        return True
    try:
        DISABLED.unlink()          # 上次开机留下的, 清掉
        L.log("看门狗: 清除上次开机遗留的 pet.disabled")
    except OSError:
        pass
    return False


def mark_quit() -> None:
    with contextlib.suppress(OSError):
        DISABLED.write_text("quit by user\n", encoding="utf-8")


def notify_ok() -> bool:
    cfg = os.path.expanduser("~/.codex/config.toml")
    try:
        with open(cfg, "r", encoding="utf-8-sig") as fh:
            for line in fh:
                if line.startswith("["):
                    return False          # 到了 section 层, 顶层没有 notify
                if line.strip().startswith("notify"):
                    return True
    except OSError:
        return True                       # 文件不存在, 交给 --install
    return False


def repair_notify() -> None:
    cfg = os.path.expanduser("~/.codex/config.toml")
    try:
        with open(cfg, "r", encoding="utf-8-sig") as fh:
            lines = fh.readlines()
        line = L.notify_line()
        # 只在顶层(第一个 [section] 之前)动手
        pos = next((i for i, t in enumerate(lines) if t.startswith("[")), len(lines))
        lines.insert(pos, line + "\n")
        tmp = cfg + ".pet.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.replace(tmp, cfg)
        L.log("看门狗: notify 钩子被抹掉了, 已自动补回 config.toml")
    except Exception as exc:  # noqa: BLE001
        L.log("看门狗: 补 notify 失败 %r" % (exc,))


LOCK_NAME = "Local\\CodexTokenPetWatchdog"
_LOCKS = []            # 关键: 必须长期持有引用, 否则 socket/句柄被 GC 掉, 锁就失效了


def _mutex_lock():
    """命名互斥体: 同一会话内只有一个看门狗, 进程退出后系统自动释放。"""
    try:
        import ctypes
        kern = ctypes.windll.kernel32
        h = kern.CreateMutexW(None, False, LOCK_NAME)
        if not h:
            return None
        ERROR_ALREADY_EXISTS = 183
        if kern.GetLastError() == ERROR_ALREADY_EXISTS:
            kern.CloseHandle(h)
            return None
        return h
    except Exception:  # noqa: BLE001
        return None


def acquire_watch_singleton():
    h = _mutex_lock()
    if h is None:
        return None
    _LOCKS.append(h)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    try:
        sock.bind(("127.0.0.1", WATCH_PORT))
        sock.listen(16)
        sock.setblocking(False)
    except OSError:
        with contextlib.suppress(OSError):
            sock.close()
        # 端口被占但互斥体是我们的 -> 说明上一个看门狗没退干净, 等它释放一次
        for _ in range(6):
            time.sleep(0.5)
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.bind(("127.0.0.1", WATCH_PORT))
            except OSError:
                probe.close()
                continue
            probe.close()
            try:
                sock.bind(("127.0.0.1", WATCH_PORT))
                sock.listen(16)
                sock.setblocking(False)
            except OSError:
                sock.close()
                return None
            _LOCKS.append(sock)
            return sock
        return None
    _LOCKS.append(sock)
    return sock


def drain_lock(sock) -> None:
    """把探测连接从 accept 队列里吃掉, 免得队列满了别人以为看门狗死了。"""
    if sock is None:
        return
    for _ in range(8):
        try:
            c, _addr = sock.accept()
        except OSError:
            return
        with contextlib.suppress(OSError):
            c.close()


AS_LOG_SEC = 900.0          # 同一个问题最多 15 分钟处理一次, 不刷屏
_last_as = [0.0]


def task_alive():
    # 计划任务(AtLogOn + 每 5 分钟)才是登录自启的主心骨; 判断不了就当作在, 不乱动
    try:
        import installer
        return bool(installer.task_exists())
    except Exception:
        return True


def repair_task():
    try:
        import installer
        return bool(installer.install_task())
    except Exception as exc:
        L.log('看门狗: 计划任务补注册失败 ' + repr(exc))
        return False


def autostart_health():
    # 注册表 Run 这条腿: 值必须存在且精确指向自己; 任务还在就当它兜住了底
    want = L.quote_cmd(L.app_command('watchdog'))
    try:
        import winreg
    except Exception as exc:
        return False, 'winreg import ' + repr(exc)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, L.RUN_KEY, 0, winreg.KEY_READ) as k:
            cur = str(winreg.QueryValueEx(k, L.RUN_VALUE)[0])
    except OSError as exc:
        if task_alive():
            return True, 'reg-read ' + repr(exc) + ' (计划任务兜底)'
        return False, 'reg-read ' + repr(exc) + ' want=' + repr(want)
    if cur != want:
        if task_alive():
            return True, 'reg-value ' + repr(cur) + ' (计划任务兜底)'
        return False, 'reg-value ' + repr(cur) + ' want=' + repr(want)
    return True, ''


def main_loop() -> None:
    L.log("看门狗已启动 (pid=%d)" % os.getpid())
    last_notify = 0.0
    was_up = None
    miss = 0
    while True:
        try:
            cfg = L.load_settings()
            only_codex = bool(cfg.get("only_when_codex_running", True))
            # RXH@2026 v21: 顺手驱动收件夹自动备份。循环每 CHECK_SEC 秒跑一轮, 而 run_if_due
            # 未到期时只读一个几十字节的标记文件（开关关了更是直接返回）, 近乎零成本;。
            # 这里单独套一层 try/except —— 备份再怎么出事也只记一行日志, 绝不能带崩看门狗本体。
            try:
                _bk_msg = autobackup.run_if_due(cfg)
                if _bk_msg:
                    L.log("自动备份: " + _bk_msg)
            except Exception as _bk_exc:  # noqa: BLE001 - 看门狗优先级高于备份
                L.log("自动备份异常: %r" % (_bk_exc,))
            up = L.pet_running()
            codex = L.codex_running()
            want = (not only_codex) or codex
            if up:
                miss = 0
            elif L.menu_busy():
                pass                       # 右键菜单开着(模态循环不响应 IPC), 不算卡死
            elif L.pet_process_alive():
                miss += 1                  # 进程在但不应答 -> 数着, 连续几轮就强杀
                if miss >= HUNG_LIMIT:
                    L.log("看门狗: 桌宠 pid=%d 连续 %d 轮不应答, 判定卡死, 已强制结束"
                          % (L.read_pid(), miss))
                    L.kill_pet_process()
                    miss = 0
                    time.sleep(1.2)        # 等单实例端口释放
                    if want and not quit_by_user():
                        if L.start_pet():
                            L.log("看门狗: 已用新实例替换卡死的桌宠")
                        else:
                            L.log("看门狗: 替换实例仍未应答, 下一轮继续处理")
            elif want and not quit_by_user():
                if L.start_pet():
                    L.log("看门狗: 桌宠不在, 已重新拉起 (codex=%s)" % codex)
                else:
                    L.log("看门狗: 拉起桌宠后仍未应答, 下一轮重试")
                miss = 0
                up = L.pet_running()
            if was_up != up:
                was_up = up
            now = time.time()
            if now - last_notify > NOTIFY_SEC:
                last_notify = now
                if not notify_ok():
                    repair_notify()
                ok_as, why = autostart_health()   # 登录自启两条腿: 计划任务(主) + 注册表(备)
                if not ok_as and now - _last_as[0] > AS_LOG_SEC:
                    _last_as[0] = now
                    L.set_autostart(True)
                    if not task_alive():
                        repair_task()
                    ok2, why2 = autostart_health()
                    L.log('看门狗: 登录自启项修复 -> ' + ('OK' if ok2 else '仍未成功: ' + why + ' | 复查: ' + why2))
        except Exception as exc:  # noqa: BLE001 - 看门狗自己绝不能死
            try:
                L.log("看门狗异常: %r" % (exc,))
            except Exception:  # noqa: BLE001
                pass
        drain_lock(_LOCKS[-1] if _LOCKS and isinstance(_LOCKS[-1], socket.socket) else None)
        time.sleep(CHECK_SEC)


def run(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--mark-quit' in argv:
        mark_quit()
        os._exit(0)
    _sock = acquire_watch_singleton()
    if _sock is None:
        return 0                # 已经有一个看门狗在跑了
    try:
        main_loop()
    except BaseException:
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(run())
