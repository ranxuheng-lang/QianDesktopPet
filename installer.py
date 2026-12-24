# -*- coding: utf-8 -*-
'''安装/卸载: 登录自启 + 每 5 分钟兜底计划任务 + Codex notify 钩子 + 桌面快捷方式。

exe 版和 py 版共用这一套, 差别只在 launcher.app_command() 生成的命令行:
    exe : 千小姐桌宠.exe --watchdog
    py  : pythonw.exe D:' + chr(92) + '桌宠' + chr(92) + 'watchdog.py
所有 PowerShell / 注册表细节都在这里处理, 不依赖任何外部脚本。
'''
from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes as wt
from pathlib import Path

import launcher as L

TASK_NAME = 'CodexTokenPet-Watchdog'
TASK_DESC = 'Qian pet watchdog: keep the pet alive whenever Codex is running'
WATCH_PORT = 47824
SQ = chr(39)
DQ = chr(34)
NL = chr(10)

LNK_NAME = '千小姐桌宠.lnk'



# ------------------------------------------------------------------ 实例互认与清理
def _exe_name(pid):
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x0400, 0, pid)          # QUERY_LIMITED_INFORMATION
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ''
    finally:
        k.CloseHandle(h)


def port_owners(port):
    pids = set()
    try:
        txt = subprocess.run(['netstat.exe', '-ano', '-p', 'TCP'],
                             capture_output=True, text=True, timeout=20).stdout
        for line in txt.splitlines():
            c = line.split()
            if len(c) >= 5 and c[0].upper() == 'TCP' and c[1].endswith(':' + str(port)) \
                    and c[3].upper() == 'LISTENING':
                pids.add(int(c[4]))
    except Exception:
        pass
    return pids


def kill_slot(port, mine):
    '''干掉占用该端口的旧实例(包括另一套 Python 版的)。'''
    killed = []
    k = ctypes.windll.kernel32
    for pid in sorted(port_owners(port)):
        if pid == os.getpid() or pid == mine:
            continue
        path = _exe_name(pid)
        if not path:
            continue
        h = k.OpenProcess(0x0001 | 0x0400, 0, pid)
        if not h:
            continue
        k.TerminateProcess(h, 0)
        k.CloseHandle(h)
        killed.append('%d:%s' % (pid, Path(path).name))
    if killed:
        for _ in range(20):
            if not port_owners(port):
                break
            time.sleep(0.25)
    return killed


def kill_other_versions():
    me = os.getpid()
    out = []
    out += kill_slot(L.LOCK_PORT, me)
    out += kill_slot(WATCH_PORT, me)
    return out


def _my_paths():
    out = set()
    if L.FROZEN:
        out.add(str(L.EXE_PATH).lower())
    else:
        out.add(str(L.pythonw()).lower())
    return out


def kill_foreign():
    killed = []
    k = ctypes.windll.kernel32
    mine = _my_paths()
    for port in (L.LOCK_PORT, WATCH_PORT):
        for pid in sorted(port_owners(port)):
            if pid == os.getpid():
                continue
            path = _exe_name(pid)
            if not path or path.lower() in mine:
                continue
            h = k.OpenProcess(0x0001 | 0x0400, 0, pid)
            if not h:
                continue
            k.TerminateProcess(h, 0)
            k.CloseHandle(h)
            killed.append('%d:%s' % (pid, Path(path).name))
        time.sleep(0.4)
    return killed


# ------------------------------------------------------------------ notify 钩子
def _cfg_path():
    return Path(os.path.expanduser('~/.' + 'codex/config.toml'))


def write_notify():
    '''幂等地把顶层 notify 换成当前版本的命令行(先删旧的再插新的)。'''
    cfg = _cfg_path()
    if not cfg.exists():
        return 'config.toml 不存在'
    raw = cfg.read_text(encoding='utf-8-sig')
    crlf = NL + chr(13) not in raw and chr(13) in raw
    lines = raw.split(NL)
    first_sec = next((i for i, t in enumerate(lines) if t.startswith('[')), len(lines))
    kept = [t for i, t in enumerate(lines)
            if not (i < first_sec and t.strip().startswith('notify'))]
    pos = next((i for i, t in enumerate(kept) if t.startswith('[')), len(kept))
    line = L.notify_line()
    if crlf:
        line = line + chr(13)
    kept.insert(pos, line)
    tmp = cfg.with_name(cfg.name + '.pet.tmp')
    tmp.write_text(NL.join(kept), encoding='utf-8')
    os.replace(tmp, cfg)
    return 'OK -> ' + line


def drop_notify():
    cfg = _cfg_path()
    if not cfg.exists():
        return 'config.toml 不存在'
    lines = cfg.read_text(encoding='utf-8-sig').split(NL)
    first_sec = next((i for i, t in enumerate(lines) if t.startswith('[')), len(lines))
    kept = [t for i, t in enumerate(lines)
            if not (i < first_sec and t.strip().startswith('notify'))]
    if len(kept) == len(lines):
        return '本来就没有'
    tmp = cfg.with_name(cfg.name + '.pet.tmp')
    tmp.write_text(NL.join(kept), encoding='utf-8')
    os.replace(tmp, cfg)
    return '已移除'


# ------------------------------------------------------------------ 计划任务: 三级回退(模板 -> schtasks XML 重试 -> 内联注册)
def _sid():
    try:
        out = subprocess.run(['whoami.exe', '/user'], capture_output=True, text=True,
                             timeout=20).stdout
        for tok in out.replace(';', ' ').split():
            if tok.startswith('S-1-'):
                return tok.strip()
    except Exception:
        pass
    return ''


def _xesc(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace(SQ, '&apos;'))


def _end_task():
    try:
        subprocess.run(['schtasks.exe', '/End', '/TN', TASK_NAME],
                       capture_output=True, text=True, timeout=30)
    except Exception:
        pass
    return True


def remove_task():
    try:
        p = subprocess.run(['schtasks.exe', '/Delete', '/TN', TASK_NAME, '/F'],
                           capture_output=True, text=True, timeout=60)
        return '已删除' if p.returncode == 0 else '没有这个任务/删除失败'
    except Exception as exc:
        return '异常 ' + repr(exc)


def run_task():
    try:
        p = subprocess.run(['schtasks.exe', '/Run', '/TN', TASK_NAME],
                           capture_output=True, text=True, timeout=60)
        return p.returncode == 0
    except Exception:
        return False


def task_exists():
    try:
        p = subprocess.run(['schtasks.exe', '/Query', '/TN', TASK_NAME],
                           capture_output=True, text=True, timeout=30)
        return p.returncode == 0
    except Exception:
        return False


def _tmpl_path():
    cands = [L.APP_DIR / 'task.template.ps1', L.APP_DIR.parent / 'task.template.ps1']
    if L.FROZEN:
        mp = str(getattr(sys, '_MEIPASS', '') or '')
        if mp:
            cands.append(Path(mp) / 'task.template.ps1')
    for p in cands:
        try:
            if p.exists():
                return p
        except OSError:
            continue
    return None


def _task_xml_create():
    argv = L.app_command('watchdog')
    cmd, args = argv[0], ' '.join(argv[1:])
    sid = _sid()
    xml = '\n'.join([
        '<?xml version=' + DQ + '1.0' + DQ + ' encoding=' + DQ + 'UTF-16' + DQ + '?>',
        '<Task version=' + DQ + '1.2' + DQ + ' xmlns=' + DQ +
        'http://schemas.microsoft.com/windows/2004/02/mit/task' + DQ + '>',
        '  <RegistrationInfo><Description>' + _xesc(TASK_DESC) + '</Description></RegistrationInfo>',
        '  <Triggers>',
        '    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>',
        '    <TimeTrigger><Repetition><Interval>PT5M</Interval></Repetition>',
        '      <StartBoundary>' + time.strftime('%Y-%m-%dT%H:%M:%S') + '</StartBoundary><Enabled>true</Enabled>',
        '    </TimeTrigger>',
        '  </Triggers>',
        '  <Principals><Principal id=' + DQ + 'Author' + DQ + '>',
    ])
    if sid:
        xml += '\n'.join(['    <UserId>' + _xesc(sid) + '</UserId>',
                          '    <LogonType>InteractiveToken</LogonType>',
                          '    <RunLevel>LeastPrivilege</RunLevel>',
                          '  </Principal></Principals>'])
    else:
        xml += '\n'.join(['    <GroupId>S-1-5-32-545</GroupId>',
                          '    <LogonType>InteractiveToken</LogonType>',
                          '  </Principal></Principals>'])
    xml += '\n'.join([
        '  <Settings>',
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>',
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>',
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>',
        '    <AllowHardTerminate>true</AllowHardTerminate>',
        '    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>',
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>',
        '    <Priority>7</Priority>',
        '  </Settings>',
        '  <Actions Context=' + DQ + 'Author' + DQ + '><Exec>',
        '    <Command>' + _xesc(cmd) + '</Command>',
        '    <Arguments>' + _xesc(args) + '</Arguments>',
        '    <WorkingDirectory>' + _xesc(L.APP_DIR) + '</WorkingDirectory>',
        '  </Exec></Actions>',
        '</Task>',
    ])
    tmp = L.APP_DIR / 'pet.task.xml'
    tmp.write_text(xml, encoding='utf-16')
    p = subprocess.run(['schtasks.exe', '/Create', '/TN', TASK_NAME, '/XML', str(tmp), '/F'],
                       capture_output=True, text=True, timeout=60)
    rc = p.returncode
    try:
        subprocess.run(['schtasks.exe', '/Run', '/TN', TASK_NAME], capture_output=True,
                       text=True, timeout=60)
    except Exception:
        pass
    return ('已注册(每 5 分钟)' if rc == 0 else '失败 rc=' + str(rc) + ' ' + (p.stderr or p.stdout)[:120])


def _task_inline_register():
    D = chr(36)
    Q = chr(39)
    xml = str(L.APP_DIR / 'pet.task.xml')
    txt = NL.join([
        D + 'ErrorActionPreference = ' + Q + 'Stop' + Q,
        D + 'x = Get-Content -Raw ' + Q + xml + Q,
        D + 'o = Register-ScheduledTask -TaskName ' + Q + TASK_NAME + Q +
            ' -Xml ' + D + 'x -Force',
        'Write-Output REGISTERED',
    ]) + NL
    tmp = L.APP_DIR / 'pet.task.ps1'
    try:
        tmp.write_text(txt, encoding='utf-8-sig')
    except OSError as exc:
        return '写 ps1 失败 ' + repr(exc)
    rc, out = run_ps_file(str(tmp))
    return 'OK(Register-ScheduledTask)' if rc == 0 and 'REGISTERED' in out \
        else '失败 rc=' + str(rc) + ' ' + out[:150].replace(NL, ' ')


def _task_xml_register():
    for attempt in (0, 1, 2):
        _end_task()
        if attempt:
            remove_task()
        time.sleep(0.4)
        out = _task_xml_create()
        if out.startswith('已注册'):
            return out if not attempt else out + ' (第' + str(attempt + 1) + '次成功)'
    return _task_inline_register()


def install_task():
    _end_task()
    tmpl = _tmpl_path()
    if tmpl is None:
        return _task_xml_register()
    argv = L.app_command('watchdog')
    esc = lambda s: str(s).replace(SQ, SQ + SQ)
    try:
        ps = tmpl.read_text(encoding='utf-8-sig').format(
            exe=esc(argv[0]), args=esc(L.quote_cmd(argv[1:])),
            work=esc(L.APP_DIR), task=esc(TASK_NAME))
    except Exception as exc:
        return '模板渲染失败 ' + repr(exc)
    out = L.APP_DIR / 'pet.task.ps1'
    try:
        out.write_text(ps, encoding='utf-8-sig')
    except OSError as exc:
        return '写 pet.task.ps1 失败 ' + repr(exc)
    rc, msg = run_ps_file(str(out), timeout=180)
    if rc == 0 and task_exists():
        run_task()
        return '已注册 (Register-ScheduledTask, 登录 + 每 5 分钟)'
    L.log('计划任务模板方式失败, 回退 schtasks XML: %s' % msg[:300])
    _end_task()
    remove_task()
    time.sleep(0.4)
    res = _task_xml_register()
    if res.startswith('已注册'):
        return res + ' (schtasks XML 回退)'
    return '两种方式都失败: ' + (msg[:180].replace(NL, ' ') or res)


# ------------------------------------------------------------------ 看门狗
def spawn_watchdog():
    flags = 0x00000008 | 0x00000200 if os.name == 'nt' else 0
    try:
        subprocess.Popen(L.app_command('watchdog'), cwd=str(L.APP_DIR),
                         creationflags=flags, env=L.child_env(), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def our_watchdog_up():
    mine = _my_paths()
    for pid in sorted(port_owners(WATCH_PORT)):
        if pid == os.getpid():
            continue
        path = _exe_name(pid)
        if path and path.lower() in mine:
            return True
    return False


def wait_our_watchdog(rounds=14):
    for _ in range(rounds):
        if our_watchdog_up():
            return True
        time.sleep(0.5)
    return False


# ------------------------------------------------------------------ 桌面快捷方式
def run_ps_file(path, timeout=120):
    try:
        p = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                            '-ExecutionPolicy', 'Bypass', '-File', str(path)],
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or '') + (p.stderr or '')
    except Exception as exc:
        return 1, repr(exc)


def _ps_text():
    D = chr(36)
    Q = chr(39)
    L = [
        D + 'ErrorActionPreference = ' + Q + 'Stop' + Q,
        D + 'ws = New-Object -ComObject WScript.Shell',
        D + 'sc = ' + D + 'ws.CreateShortcut(' + Q + '{lnk}' + Q + ')',
        D + 'sc.TargetPath = ' + Q + '{target}' + Q,
        D + 'sc.Arguments = ' + Q + '{args}' + Q,
        D + 'sc.WorkingDirectory = ' + Q + '{workdir}' + Q,
        D + 'sc.IconLocation = ' + Q + '{icon},0' + Q,
        D + 'sc.Description = ' + Q + '千小姐桌宠' + Q,
        D + 'sc.WindowStyle = 1',
        D + 'sc.Save()',
        'Write-Output SHORTCUT_OK',
    ]
    return NL.join(L) + NL


def desktop_dir():
    for key in ('USERPROFILE', 'PUBLIC'):
        base = os.environ.get(key)
        if not base:
            continue
        for sub in ('Desktop', '桌面'):
            p = Path(base) / sub
            if p.is_dir():
                return p
        return Path(base) / 'Desktop'
    return Path('.')


def make_desktop_shortcut(create=True):
    lnk = desktop_dir() / LNK_NAME
    if not create:
        try:
            lnk.unlink()
            return '已删除 ' + str(lnk)
        except OSError:
            return '本来就没有'
    if L.FROZEN:
        argv = [str(L.EXE_PATH), '--launch']
    else:
        argv = L.app_command('launch')
    icon = L.ASSET_DIR / 'pet.ico'
    if not icon.exists():
        icon = Path(argv[0])
    esc = lambda s: str(s).replace(SQ, SQ + SQ)
    ps = _ps_text().format(lnk=esc(lnk), target=esc(argv[0]),
                           args=esc(L.quote_cmd(argv[1:])),
                           workdir=esc(L.APP_DIR), icon=esc(icon))
    tmp = L.APP_DIR / 'pet.shortcut.ps1'
    try:
        tmp.write_text(ps, encoding='utf-8-sig')
    except OSError as exc:
        return '写脚本失败 ' + repr(exc)
    rc, out = run_ps_file(str(tmp))
    if rc == 0 and lnk.exists():
        return '已生成 -> ' + str(lnk)
    return '失败 rc=' + str(rc) + ' ' + out[:160].replace(NL, ' ')


# ------------------------------------------------------------------ 自检: 自启三件套是否指向自己
def read_run_value():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, L.RUN_KEY, 0, winreg.KEY_READ) as k:
            v, _t = winreg.QueryValueEx(k, L.RUN_VALUE)
        return str(v)
    except OSError:
        return ''


def read_notify_value():
    cfg = _cfg_path()
    if not cfg.exists():
        return ''
    for line in cfg.read_text(encoding='utf-8-sig').split(NL):
        if line.startswith('['):
            break
        if line.strip().startswith('notify'):
            return line.strip()
    return ''


def self_ok():
    if read_run_value() != L.quote_cmd(L.app_command('watchdog')):
        return False
    if read_notify_value() != L.notify_line().strip():
        return False
    return task_exists()


def self_check_report():
    lines = ['期望 Run     : ' + L.quote_cmd(L.app_command('watchdog')),
             '当前 Run     : ' + (read_run_value() or '(空)'),
             '期望 notify  : ' + L.notify_line().strip(),
             '当前 notify  : ' + (read_notify_value() or '(空)'),
             '计划任务     : ' + ('存在' if task_exists() else '缺失'),
             '结论         : ' + ('三件套都指向这一份, 自启完整' if self_ok() else '需要重装, 即将自动 --install')]
    return lines


# ------------------------------------------------------------------ 汇报
def report(steps, tag='安装', quiet=False):
    lines = ['%s  千小姐桌宠 · %s · %s' % (
        time.strftime('%Y-%m-%d %H:%M:%S'), tag,
        '免 Python 绿色版 (exe)' if L.FROZEN else 'Python 源码版')]
    lines += [' - ' + s for s in steps]
    txt = NL.join(lines) + NL
    with contextlib.suppress(OSError):
        (L.APP_DIR / 'install.log').write_text(txt, encoding='utf-8')
    if L.FROZEN and not quiet:
        try:
            ctypes.windll.user32.MessageBoxW(0, txt, '千小姐桌宠 · ' + tag, 0x40)
        except Exception:
            pass
    elif not L.FROZEN:
        try:
            sys.stdout.write(txt)
            sys.stdout.flush()
        except Exception:
            sys.stdout.write(txt.encode('unicode_escape').decode('ascii'))
    return txt


# ------------------------------------------------------------------ 安装/卸载
def install(argv=None):
    quiet = bool(argv and any(str(a) in ('-q', '--quiet') for a in argv))
    steps = []
    with contextlib.suppress(OSError):
        (L.APP_DIR / 'pet.disabled').unlink()
    # RXH@2026 v23: 升级安装时清掉比当前构建更早的历史崩溃现场/日志, 防旧文件误导排障
    try:
        # 参照物: frozen 取 exe 本体, 源码版取 main.py (v23 初版误用零参 _exe_name(),
        # 其真签名是 _exe_name(pid), 真机 --install 直接 TypeError, 已修并上静态锁)
        _refP = L.EXE_PATH if L.FROZEN else (L.APP_DIR / 'main.py')
        if _refP and _refP.exists():
            _exp = _refP.stat().st_mtime
            for _legacy in ('pet.startup.err', 'pet.selftest.err'):
                _f = L.APP_DIR / _legacy
                if _f.exists() and _f.stat().st_mtime < _exp:
                    _f.unlink()
                    steps.append('清理历史日志  : 已删 ' + _legacy)
    except OSError:
        pass
    steps.append('自身位置      : ' + str(L.APP_DIR))
    steps.append('运行方式      : ' + ('免 Python 绿色版 exe' if L.FROZEN else 'Python 源码版'))
    if L.set_autostart(True):
        steps.append('注册表登录自启: OK -> ' + L.quote_cmd(L.app_command('watchdog')))
    else:
        steps.append('注册表登录自启: FAIL')
    steps.append('Codex notify  : ' + write_notify())
    gone = kill_foreign()
    steps.append('清理另一套实例: ' + (', '.join(gone) if gone else '无'))
    steps.append('计划任务(5min): ' + install_task())
    if not wait_our_watchdog():
        gone += kill_foreign()
        spawn_watchdog()
        wait_our_watchdog(10)
    steps.append('看门狗(exe)   : ' + ('已上线' if our_watchdog_up() else '未上线(桌宠仍可用)'))
    gone += kill_foreign()
    if gone:
        steps.append('再次清理      : ' + ', '.join(sorted(set(gone))))
    ok = L.start_pet()
    steps.append('桌宠本体      : ' + ('已上线' if ok else '未成功, 见 pet.startup.err'))
    steps.append('桌面快捷方式  : ' + make_desktop_shortcut())
    steps.append('自启完整性    : ' + ('OK' if self_ok() else '仍有偏差, 再跑一次 --install'))
    report(steps, '安装', quiet)
    return 0 if ok else 1


def uninstall(argv=None):
    quiet = bool(argv and any(str(a) in ('-q', '--quiet') for a in argv))
    steps = []
    try:
        L._send(b'QUIT')
    except Exception:
        pass
    steps.append('注册表登录自启: ' + ('已移除' if L.set_autostart(False) else 'FAIL'))
    _end_task()
    steps.append('计划任务(5min): ' + remove_task())
    steps.append('Codex notify  : ' + drop_notify())
    steps.append('桌面快捷方式  : ' + make_desktop_shortcut(create=False))
    killed = kill_other_versions()
    steps.append('结束进程      : ' + (', '.join(killed) if killed else '无'))
    with contextlib.suppress(OSError):
        (L.APP_DIR / 'pet.disabled').write_text('uninstalled', encoding='utf-8')
    report(steps, '卸载', quiet)
    return 0
