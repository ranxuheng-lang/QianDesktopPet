# -*- coding: utf-8 -*-
'''千小姐桌宠 · 统一入口(PyInstaller 打的就是这个文件, exe 免 Python 直接跑)。

同一个 exe 靠参数扮演不同角色:
    千小姐桌宠.exe               双击: 拉起桌宠, 并顺手把自启三件套指到自己
    千小姐桌宠.exe --install     安装: 登录自启 + 计划任务 + Codex notify + 桌面快捷方式
    千小姐桌宠.exe --uninstall   卸载: 把上面那一套全部撤销
    千小姐桌宠.exe --pet         桌宠本体
    千小姐桌宠.exe --watchdog    看门狗(Codex 一启动就跟着启动)
    千小姐桌宠.exe --wakeup      Codex notify 钩子(Codex 每轮结束叫醒它)
    千小姐桌宠.exe --shortcut    只生成/删除桌面快捷方式(--shortcut --remove)
    千小姐桌宠.exe --doctor      自检, 结果写 pet.doctor.txt(--quiet 不弹窗)
    千小姐桌宠.exe --chat 你好   命令行跟千小姐说一句, 回复同时冒在桌宠气泡里
    千小姐桌宠.exe --chat        不带文字时只看上一条回复
    千小姐桌宠.exe --learn       让她现在就把你琢磨一遍(重写学习档案 TXT)
    千小姐桌宠.exe --proactive   不等随机时间, 现在就叫她主动搭一句
    千小姐桌宠.exe --news        抓一轮见闻(时政/科技/趣事)进「见闻 TXT」并列出来
    千小姐桌宠.exe --senses      打印她现在感觉到的周围(时间/电量/CPU/前台程序等)
    千小姐桌宠.exe --routes        看 CC Switch 三条路由各指向谁、探活通不通(不替你切)
    千小姐桌宠.exe --quota         看 300MB 三池水位与可压缩清单
                                     --quota compress 压一轮 / --quota restore 名字 还原一份
    千小姐桌宠.exe --memory 字     看记忆库读数, 带字就顺手召回一次
    千小姐桌宠.exe --review        列人工审核的待审句子(--keep 全留 / --drop 指纹 才删)
    千小姐桌宠.exe --unified       定期统一学习的状态与闸门(--start/--cancel/--import)
    千小姐桌宠.exe --study-import  收下工作区里学完的适配器(不写回 U 盘)
    千小姐桌宠.exe --temp 范围 文字 临时借一次公用 AI(--send 才真发, 默认只给摘要)
    千小姐桌宠.exe --pokeai       看戳一戳台词本(v18): dump N / env / ask / sweep
'''
from __future__ import annotations

import contextlib
import sys


def split_role():
    argv = sys.argv[1:]
    if argv and argv[0].startswith('--'):
        return argv[0][2:].strip().lower(), argv[1:]
    return 'launch', argv


def doctor(quiet=False):
    """自检: 结果永远写 pet.doctor.txt; 双击运行(FROZEN 且没给 --quiet)才弹窗。

    弹窗是模态的 —— 从命令行调 --doctor 取证时会把调用方整个卡住(实测 >60s),
    所以给 --quiet 一条不弹的路, 非 quiet 的老行为一个字节没改。
    """
    import os
    import time
    import launcher as L
    rows = [
        'time            = %s' % time.strftime('%Y-%m-%d %H:%M:%S'),
        'frozen          = %s' % L.FROZEN,
        'sys.executable  = %s' % sys.executable,
        'APP_DIR         = %s' % L.APP_DIR,
        'ASSET_DIR       = %s' % L.ASSET_DIR,
        'sys.version     = %s' % sys.version.replace(chr(10), ' '),
        'sys._MEIPASS    = %s' % getattr(sys, '_MEIPASS', '-'),
        'external python = %s' % ('none (免 Python 运行)' if L.FROZEN else 'YES -> 还依赖系统 Python'),
    ]
    for mod in ('numpy', 'PIL', 'sqlite3', 'ctypes'):
        try:
            m = __import__(mod)
            rows.append('%-15s = %s' % (mod, getattr(m, '__file__', 'builtin')))
        except Exception as exc:
            rows.append('%-15s = FAIL %r' % (mod, (exc,)))
    _v17mod = ('router', 'memorydb', 'quota', 'compliance', 'review',
               'reviewui', 'study', 'tempai', 'fileview')
    _lost = []
    for mod in _v17mod:                       # 副业模块是运行期 import 的, 打包最容易漏
        try:
            __import__(mod)
        except Exception as exc:
            _lost.append('%s=%r' % (mod, exc))
    rows.append('v17 modules     = %s' % ('全在(%d 个)' % len(_v17mod) if not _lost
                                          else '缺: ' + '; '.join(_lost)))
    rows.append('cwd             = %s' % os.getcwd())
    try:
        import chatlog
        _lp = chatlog.path_for(L.APP_DIR, L.load_settings())
        _sz = _lp.stat().st_size if _lp.exists() else 0
        rows.append('chat log        = %s (%d 字节, 记忆里 %d 句)'
                    % (_lp, _sz, len(chatlog.parse(_lp))))
    except Exception as exc:
        rows.append('chat log        = FAIL %r' % (exc,))
    try:
        import learn
        _pp = learn.path_for(L.APP_DIR, L.load_settings())
        _machine, _user, _exists = learn.read(_pp)
        rows.append('learn profile   = %s (%d 字节, 她写了 %d 字, 我补充 %d 字)'
                    % (_pp, _pp.stat().st_size if _pp.exists() else 0,
                       len(_machine), len(_user)))
    except Exception as exc:
        rows.append('learn profile   = FAIL %r' % (exc,))
    try:
        import digest
        _dp = digest.path_for(L.APP_DIR, L.load_settings())
        rows.append('digest txt      = %s (%d 字节) %s'
                    % (_dp, _dp.stat().st_size if _dp.exists() else 0,
                       digest.summary(_dp)))
    except Exception as exc:
        rows.append('digest txt      = FAIL %r' % (exc,))
    try:
        import senses
        rows.append('senses          = %s' % senses.humanize(senses.sample()))
        _cfg = L.load_settings()
        rows.append('proactive       = on=%s freq=%s watch=%s news=%s'
                    % (_cfg.get('proactive_enabled', True),
                       _cfg.get('proactive_freq', 'normal'),
                       _cfg.get('proactive_watch_system', True),
                       _cfg.get('proactive_share_news', True)))
    except Exception as exc:
        rows.append('senses          = FAIL %r' % (exc,))
    rows.append('pythonw()       = %s' % L.pythonw())
    rows.append('app watchdog    = %s' % L.quote_cmd(L.app_command('watchdog')))
    rows.append('notify line     = %s' % L.notify_line())
    rows.append('pet running     = %s' % L.pet_running())
    rows.append('watermark       = %s' % getattr(L, 'WATERMARK', '-'))  # RXH@2026
    # RXH@2026 v20: settings.json 落盘键与 DEFAULTS 的差异只读数呈现, 不改任何行为
    try:
        import json as _json
        with open(L.SETTINGS_PATH, 'r', encoding='utf-8-sig') as _fh:
            _raw = _json.load(_fh)
        _raw = _raw if isinstance(_raw, dict) else {}
        _missing = sorted(k for k in L.DEFAULTS if k not in _raw)
        _extra = sorted(k for k in _raw if k not in L.DEFAULTS)
        rows.append('settings diff   = 文件缺 %d 键(走默认) / 文件多 %d 键(被忽略)'
                    % (len(_missing), len(_extra)))
        if _missing:
            rows.append('  缺: %s' % ', '.join(_missing[:16]))
        if _extra:
            rows.append('  多: %s' % ', '.join(_extra[:16]))
    except Exception as exc:  # noqa: BLE001 - 差异读数炸了也不能拖垮体检
        rows.append('settings diff   = FAIL %r' % (exc,))
    # RXH@2026 v21: study\ 自动备份(看门狗驱动)状态只读呈现
    try:
        import autobackup
        rows.append('study backup  = %s' % autobackup.status_line(L.load_settings() or {}))
    except Exception as exc:  # noqa: BLE001 - 备份模块没到位也不能拖垮体检
        rows.append('study backup  = 未就位(%r)' % (exc,))
    try:
        import installer
        rows.append('--- 自启三件套 ---')
        rows.extend(installer.self_check_report())
    except Exception as exc:
        rows.append('autostart check = FAIL %r' % (exc,))
    txt = chr(10).join(rows) + chr(10)
    with contextlib.suppress(OSError):
        (L.APP_DIR / 'pet.doctor.txt').write_text(txt, encoding='utf-8')
    if L.FROZEN and not quiet:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, txt, '千小姐桌宠 · 自检', 0x40)
        except Exception:
            pass
    elif sys.stdout is not None:
        # 打包成 GUI exe 后从命令行调 --doctor --quiet 时根本没有控制台, sys.stdout
        # 会是 None —— 直接 write 就把一次好端端的自检炸成 exit 1。自检结果上面已经
        # 落盘 pet.doctor.txt 了, 没控制台就安静返回 0。兜底转义写也再包一层 try。
        try:
            sys.stdout.write(txt)
        except Exception:
            try:
                sys.stdout.write(txt.encode('unicode_escape').decode('ascii'))
            except Exception:
                pass
    return 0


def _attach_console():
    '''--windowed 的 exe 默认没有控制台; 从命令行调 --chat 时把父控制台接上。

    接不上(比如双击运行、根本没有父控制台)就返回 None, 调用方改写字盘文件。
    '''
    try:
        if sys.stdout is not None and sys.stdout.isatty():
            return sys.stdout
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.kernel32.AttachConsole(-1)      # ATTACH_PARENT_PROCESS
        fh = open('conout$', 'w', encoding='utf-8')
        sys.stdout = fh
        return fh
    except Exception:
        return None


def chat_cli(argv):
    '''命令行对话: 优先让正在跑的桌宠去问(它带着上下文和气泡), 桌宠没起就自己打一次 API。'''
    import time
    import launcher as L
    out = _attach_console()
    fallback = L.APP_DIR / 'chat_cli.txt'

    def emit(line):
        # 控制台优先; 顺便往 chat_cli.txt 落一份 —— GUI 版 exe 从管道里调用时
        # AttachConsole 拿到的是真控制台, 重定向的 stdout 收不到字, 有文件才好核对。
        # 整轮累计交给 _emit_to: 以前每次 write_text 覆盖, 多行结果只剩最后一行。
        _emit_to(out, fallback, line)

    text = ' '.join(argv).strip().replace('\r', ' ').replace('\n', ' ')
    if not text:
        line = L.send_cmd('LAST')
        if line and line.startswith('OK '):
            emit(line[3:])
        elif line:
            emit(line)
        else:
            emit('桌宠没在运行 —— 用法: 千小姐桌宠.exe --chat 你好')
        return 0

    if L.pet_running():
        result = L.pet_ask(text) or 'NOCONN 桌宠没有应答'
    else:
        result = ''
        try:
            import chat as C
            import chatlog
            import learn
            c = C.Chat(L.load_settings(),
                       history_path=L.APP_DIR / 'chat_history.json',
                       log_path=chatlog.path_for(L.APP_DIR, L.load_settings()),
                       profile_path=learn.path_for(L.APP_DIR, L.load_settings()))
            if not c.ask(text):
                result = 'BUSY 千小姐正忙着'
            else:
                deadline = time.time() + 60.0
                while c.is_busy() and time.time() < deadline:
                    time.sleep(0.4)
                snap = c.snapshot()
                if snap.get('error'):
                    result = 'ERR ' + str(snap['error'])
                else:
                    rows = [r for r in snap.get('rows', []) if r and r[0] != 'system']
                    result = ('OK ' + rows[-1][1]) if rows else 'EMPTY 没拿到回复'
        except Exception as exc:
            result = 'FAIL %r' % (exc,)
        else:
            try:
                c.save_history()         # 桌宠下次起来时能看到这段命令行对话
            except Exception:
                pass
    if result.startswith('OK '):
        emit(result[3:])
    elif result.startswith('ERR '):
        emit('没问出来: ' + result[4:])
    else:
        emit(result)
    return 0


def learn_cli(argv):
    '''命令行让她学一次: 桌宠在跑就交给桌宠(它会在气泡里播报), 没跑就自己学。

    学的是对话日志里他真实说过的话: 先算统计(口癖/句长/提问率/时段/情绪词),
    再让她自己把这些写成「千小姐学习档案.txt」—— 那个文件她可以改, 他也可以改。
    '''
    import time
    import launcher as L
    out = _attach_console()
    fallback = L.APP_DIR / 'learn_cli.txt'

    def emit(line):
        _emit_to(out, fallback, line)        # 整轮累计, 不再一行盖一行

    try:
        import learn as LR
        import chatlog
    except Exception as exc:
        emit('学习模块不可用: %r' % (exc,))
        return 1

    cfg = L.load_settings()
    path = LR.path_for(L.APP_DIR, cfg)
    if not bool(cfg.get('learn_enabled', True)):
        emit('学习开关是关的 (settings.json: learn_enabled=false), 这次仍然照做')

    if L.pet_running():
        ack = L.send_cmd('LEARN') or 'NOCONN 桌宠没有应答'
        if ack.split(' ', 1)[0].upper() == 'QUEUED':
            deadline = time.time() + 120.0
            while True:
                time.sleep(1.0)
                now = L.send_cmd('LEARNSTAT')
                if now is None:
                    ack = 'NOCONN 桌宠中途没了'
                    break
                if now.startswith('THINKING'):
                    if time.time() > deadline:
                        ack = 'TIMEOUT 还在学, 学完桌宠会自己说一声'
                        break
                    continue
                ack = now
                break
    else:
        ack = ''
        try:
            import chat as C
            c = C.Chat(cfg,
                       history_path=L.APP_DIR / 'chat_history.json',
                       log_path=chatlog.path_for(L.APP_DIR, cfg),
                       profile_path=path)
            if cfg.get("confirm_textbook",True):
                emit("请在桌宠右键菜单确认手动学习范围")
                return 1
            if not c.learn_now(force=True):
                ack = 'BUSY 没什么可学的 —— 先 --chat 说几句再来'
            else:
                deadline = time.time() + 120.0
                while c.learn_snapshot()['state'] == C.STATE_THINKING:
                    if time.time() > deadline:
                        break
                    time.sleep(0.5)
                snap = c.learn_snapshot()
                ack = ('ERR ' + str(snap.get('error'))) if snap.get(
                    'state') == C.STATE_ERROR else 'OK'
            try:
                c.save_history()
            except Exception:
                pass
        except Exception as exc:
            ack = 'FAIL %r' % (exc,)

    if ack.startswith('ERR '):
        emit('没学成: %s (档案没动: %s)' % (ack[4:], path))
        return 1
    if not ack.startswith('OK'):
        emit(ack)
        return 1
    size = path.stat().st_size if path.exists() else 0
    head = ''
    try:
        head = LR.preview(path, 2)
    except Exception:
        pass
    emit('她学完了 -> %s (%d 字节)' % (path, size))
    emit('档案摘要: ' + head if head else '档案还是空的 —— 再多聊几句吧')
    return 0


_emitted = {}


def _emit_to(out, fallback, line):
    """控制台优先; 顺便往文件落一份(整轮累计) —— GUI exe 从管道里调用时常接不上控制台。

    累计的内容只存在内存里, 所以每次调用都把文件重写成"这一轮的完整输出",
    既不丢前面的行, 也不掺上一次调用的旧行。
    """
    try:
        rows = _emitted.setdefault(str(fallback), [])
        rows.append(line)
        fallback.write_text(chr(10).join(rows) + chr(10), encoding='utf-8')
    except OSError:
        pass
    if out is not None:
        try:
            out.write(line + chr(10))
            out.flush()
        except Exception:
            pass


def _pro_engine_of(stat_line):
    """从 PROSTAT 那一长串里挑出引擎那截, 再抠 rev= 后面的数(版本号变了=有新结果)。"""
    for part in (stat_line or '').split('|'):
        part = part.strip()
        if part.startswith(('IDLE', 'ERR', 'THINKING')):
            tail = part.split('rev=', 1)
            return (tail[1].split()[0] if len(tail) > 1 else ''), part
    return '', ''


def digest_summary(cfg=None):
    import launcher as L
    try:
        import digest
        return digest.summary(digest.path_for(L.APP_DIR, cfg or L.load_settings()))
    except Exception as exc:
        return 'FAIL %r' % (exc,)


def senses_cli(argv):
    """命令行看一眼她现在感觉到什么(纯本地, 不发网络, 不动桌宠)。"""
    import launcher as L
    out = _attach_console()
    emit = lambda s: _emit_to(out, L.APP_DIR / 'senses_cli.txt', s)
    try:
        import senses
    except Exception as exc:
        emit('感知模块不可用: %r' % (exc,))
        return 1
    s = senses.sample()
    emit(senses.humanize(s))
    emit('细节: %r' % (s,))
    return 0


def news_cli(argv):
    """命令行抓见闻: 桌宠在跑就把活儿交给它(网络在它的工作线程里), 没跑就自己抓。"""
    import time
    import launcher as L
    out = _attach_console()
    emit = lambda s: _emit_to(out, L.APP_DIR / 'news_cli.txt', s)
    try:
        import digest
    except Exception as exc:
        emit('见闻模块不可用: %r' % (exc,))
        return 1
    cfg = L.load_settings()
    path = digest.path_for(L.APP_DIR, cfg)
    if L.pet_running():
        before = digest.stat(path)
        ack = L.send_cmd('NEWS') or 'NOCONN 桌宠没有应答'
        emit('桌宠回执: %s (抓一轮大约 5~40 秒, 等它写盘)' % ack)
        deadline = time.time() + 90.0
        while time.time() < deadline:
            time.sleep(2.0)
            if digest.stat(path) != before:
                break
    else:
        wrote, n_un, meta = digest.refresh(path, cfg, force=True)
        emit('抓见闻: 写入=%s 未讲%d %s' % (wrote, n_un, meta or ''))
    emit('见闻文件: %s' % path)
    emit('库存: %s' % digest.summary(path))
    data = digest.read_items(path)
    un = [it for it in (data.get('machine') or []) if not it.get('spoken')]
    for it in un[:12]:
        emit('  [%s·%s] %s' % (it['src'], it['kind'], it['title'][:60]))
    if data.get('user'):
        emit('  他自己塞的: ' + ' / '.join(it['title'][:40] for it in data['user'][:5]))
    if not un:
        emit('  一条都没抓到 —— 看网络, 或把 settings.json 里 digest_sources 换掉')
    return 0


def pro_cli(argv):
    """命令行叫她主动搭一句: 桌宠在跑就命令它(气泡跟着说), 没跑就自己组织一句。"""
    import time
    import launcher as L
    out = _attach_console()
    emit = lambda s: _emit_to(out, L.APP_DIR / 'proactive_cli.txt', s)
    try:
        import proactive as PR
        import senses
    except Exception as exc:
        emit('搭话模块不可用: %r' % (exc,))
        return 1
    cfg = L.load_settings()

    if L.pet_running():
        ack = L.send_cmd('PROACTIVE') or 'NOCONN 桌宠没有应答'
        if ack.split(' ', 1)[0].upper() != 'QUEUED':
            emit('桌宠没接单: %s (她在聊天/在想事?)' % ack)
            return 1
        before, _ = _pro_engine_of(L.send_cmd('PROSTAT'))
        deadline = time.time() + 75.0
        while time.time() < deadline:
            time.sleep(1.0)
            stat = L.send_cmd('PROSTAT') or ''
            rev, eng = _pro_engine_of(stat)
            if rev and rev != before:
                last = L.send_cmd('LAST') or ''
                emit('她主动说了: ' + (last[3:] if last.startswith('OK ') else last))
                emit('引擎: %s' % eng)
                emit('节流: %s' % stat.split('|')[0].strip())
                emit('见闻: %s' % digest_summary(cfg))
                return 0
        emit('60 秒内没等到结果, 她还在想: %s' % (L.send_cmd('PROSTAT') or ''))
        return 1

    # 桌宠没在跑: 自己起一个对话引擎打一次(记忆/见闻 TXT 都在同一个文件夹)
    try:
        import chat as C
        import chatlog
        import learn
        import digest
    except Exception as exc:
        emit('对话模块不可用: %r' % (exc,))
        return 1
    pro = PR.Proactor(cfg)
    data = digest.read_items(digest.path_for(L.APP_DIR, cfg))
    news = [it for it in (data.get('machine') or []) if not it.get('spoken')]
    topic = pro.plan([], news, data.get('user') or [], {'now': time.time()})
    if topic is None:
        topic = {'kind': 'check_in', 'source': 'senses', 'label': '随口一句',
                 'material': '此刻没什么特别的事, 就随口和他搭一句',
                 'fallback': '在忙吗? 我在这儿陪你', 'weight': 3, 'key': '', 'title': ''}
    topic['guide'] = pro.guide(topic)
    emit('选题: [%s] %s' % (topic['kind'], str(topic.get('material') or '')[:70]))
    emit('此刻周围: %s' % senses.humanize(senses.sample()))
    try:
        c = C.Chat(cfg, history_path=L.APP_DIR / 'chat_history.json',
                   log_path=chatlog.path_for(L.APP_DIR, cfg),
                   profile_path=learn.path_for(L.APP_DIR, cfg))
        if not c.proactive(topic):
            emit('发不出去: chat_enabled / proactive_enabled 有开关是关的')
            return 1
        deadline = time.time() + 75.0
        while c.proactive_snapshot()['state'] == C.STATE_THINKING and time.time() < deadline:
            time.sleep(0.5)
        snap = c.proactive_snapshot()
        text = (snap.get('text') or '').strip()
        if text:
            emit('她主动说了: ' + text)
            if topic.get('source') == 'digest' and topic.get('key'):
                digest.mark_spoken(digest.path_for(L.APP_DIR, cfg), topic['key'])
            try:
                c.save_history()
            except Exception:
                pass
            return 0
        emit('没说出来: %s' % (snap.get('error') or '模型没给话'))
        emit('本地兜底句本会是: %s' % topic.get('fallback'))
        return 1
    except Exception as exc:
        emit('调用失败: %r' % (exc,))
        return 1


# ------------------------------------------------------------------- v17 副业取证
def _v17_emit(name):
    """副业命令行统一口径: 桌宠在跑就要她那份读数(和配置面板同源), 没跑就本地直算。

    读数落在桌宠下级子文件夹 study/result/cli 里, 不再往桌宠根目录扔文件。
    """
    import launcher as L
    out = _attach_console()
    fallback = L.APP_DIR / "study" / "result" / "cli" / name
    try:
        fallback.parent.mkdir(parents=True, exist_ok=True)   # _emit_to 把写失败吞了, 目录得自己备好
    except OSError:
        fallback = L.APP_DIR / name      # 子目录建不出来就退回老地方, 别把取证读数弄丢
    return lambda s: _emit_to(out, fallback, s)


def _v17_pet_says(emit, cmd):
    """问一句拿得到就回话, 拿不到(没跑/模块没带上/没应答)回 None, 调用方自己算。"""
    import launcher as L
    if not L.pet_running():
        return None
    ack = L.send_cmd(cmd)
    head = (ack or "").split(" ", 1)[0].upper()
    if not ack or head in ("NOPART", "NOCONN", "ERR", "?"):
        emit("桌宠没答上(%s) —— 改成本地自己算" % (ack or "无应答"))
        return None
    return ack


def routes_cli(argv):
    """看一眼 CC Switch 的三条路由各指向谁、探活通不通(只看, 绝不替你切路由)。"""
    import launcher as L
    emit = _v17_emit("routes_cli.txt")
    ack = _v17_pet_says(emit, "ROUTESTAT force")
    if ack:
        emit("桌宠: " + ack)
        return 0
    cfg = L.load_settings()
    try:
        import router
    except Exception as exc:
        emit("路由模块不可用: %r" % (exc,))
        return 1
    for mode in (router.MODE_DAILY, router.MODE_STUDY, router.MODE_TEMP):
        emit("[%s]" % router.MODE_CN.get(mode, mode))
        for ln in router.describe(cfg, mode).splitlines():
            emit("  " + ln)
    emit("面板口径一行: " + router.line(cfg))
    emit("提醒: 切路由只能在配置面板「路由」页手点, 命令行不改默认路由。")
    return 0


def _gz_under(app_dir):
    """桌宠自己下级目录里压出来的全部 .gz(只有这些允许还原)。"""
    import os
    found = []
    for root, _dirs, names in os.walk(app_dir):
        for nm in names:
            if nm.endswith(".gz"):
                found.append(os.path.join(root, nm))
    found.sort()
    return found


def _quota_restore(emit, app, cfg, args):
    """--quota restore [名字]: 不带名字就列能还原的, 带名字就还原那一份(带校验)。"""
    import os
    import quota
    files = _gz_under(app)
    if not args:
        if not files:
            emit("桌宠下级目录里没有压出来的 .gz, 没什么能还原")
            return 0
        emit("能还原的 %d 份:" % len(files))
        for f in files[:30]:
            emit("  " + os.path.relpath(f, app))
        emit("还原其中一份: 千小姐桌宠.exe --quota restore <上面那个名字>")
        return 0
    want = str(args[0]).strip().lower()
    if want.endswith(".gz"):
        want = want[:-3]
    hits = [f for f in files if os.path.basename(f)[:-3].lower() == want]
    if not hits:
        hits = [f for f in files if want in os.path.basename(f).lower()]
    if not hits:
        emit("没找到能对上的 .gz: %s" % args[0])
        return 1
    if len(hits) > 1:
        emit("%s 对上了 %d 份, 说全一点:" % (args[0], len(hits)))
        for f in hits[:30]:
            emit("  " + os.path.relpath(f, app))
        return 1
    ok, why = quota.restore_file(hits[0])
    emit("还原 %s: %s" % (os.path.basename(hits[0]), why))
    emit("还原后: " + quota.status_line(app, cfg))
    return 0 if ok else 1


def quota_cli(argv):
    """300MB 三池水位与可压缩清单; compress 才压一轮, restore 才还原(都只碰桌宠自己的产物)。"""
    import launcher as L
    emit = _v17_emit("quota_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    if argv and argv[0] in ("--restore", "restore"):
        import quota
        quota.ensure(app, cfg)
        return _quota_restore(emit, app, cfg, argv[1:])
    force = bool(argv and argv[0] in ("--compress", "compress"))
    if not force:
        ack = _v17_pet_says(emit, "QUOTA")
        if ack:
            emit("桌宠: " + ack)
    try:
        import quota
    except Exception as exc:
        emit("空间模块不可用: %r" % (exc,))
        return 1
    quota.ensure(app, cfg)
    for ln in quota.report_lines(app, cfg):
        emit(ln)
    cand = quota.candidates(app, cfg)
    emit("按面板清单挑出可压 %d 项:" % len(cand))
    for c in cand[:10]:
        emit("  [%s] %s  %s" % (c.get("kind_cn") or c["kind"],
                                quota.human(c["bytes"]), c["path"]))
    if len(cand) > 10:
        emit("  ...还有 %d 项没列出来" % (len(cand) - 10))
    if force:
        rep = quota.compress_run(app, cfg, force=True)
        emit("压缩: 成功%d项 失败%d项 省 %s %s"
             % (len(rep["done"]), len(rep["failed"]),
                quota.human(rep.get("saved") or 0), rep.get("skipped_reason") or ""))
        for bad in rep["failed"][:5]:
            emit("  失败: " + bad[:160])
        emit("压完: " + quota.status_line(app, cfg))
    return 0


def memory_cli(argv):
    """记忆库读数: 事实/事件/沉睡各几条、现在第几阶段, 带字就顺手召回一次。"""
    import launcher as L
    emit = _v17_emit("memory_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    ack = _v17_pet_says(emit, "MEMORY")
    if ack:
        emit("桌宠: " + ack)
    try:
        import memorydb
    except Exception as exc:
        emit("记忆模块不可用: %r" % (exc,))
        return 1
    st = memorydb.stats(app, cfg)
    if not st.get("ok"):
        emit("打不开记忆库: %s" % st.get("error"))
        return 1
    emit("库文件: %s" % st["path"])
    emit("事实 %d 条 / 事件 %d 条 / 沉睡 %d 条 / 累计召回 %d 次"
         % (st["fact"], st["event"], st["dormant"], st["recalled"]))
    emit("成长阶段: %s(%d 条, 下一档: %s, 这轮召回条数 %d)"
         % (st.get("stage"), st.get("count", 0), st.get("next", "?"), st.get("recall_k", 0)))
    q = " ".join(str(a) for a in argv).strip()
    if q:
        got = memorydb.recall(app, cfg, q)
        emit("拿「%s」召回 %d 条:" % (q[:40], len(got)))
        for m in got:
            emit("  [%.2f·%s] %s" % (float(m.get("strength") or 0.0),
                                     m.get("type"), str(m.get("content") or "")[:80]))
        blk = memorydb.block(app, cfg, q)
        emit("真拼进 system 的那一段(%d 字): %s"
             % (len(blk), blk.replace("\n", " / ")[:260] or "(空 —— 这轮她不额外翻记忆)"))
    return 0


def review_cli(argv):
    """对话记录人工审核: 列待审句子; --keep 全留(只推进水位), --drop <指纹> 才删。

    需求书 §5: 人工审核后选择性保留 —— 只有没被保留的那几句才删, 而且删的是桌宠自己
    写的对话 TXT 和她自己的记忆库, 用户盘上的原始文件一个字节都不碰。
    桌宠在跑时不做写操作(让她自己的审核窗来改, 免得两个进程抢同一份 TXT)。
    """
    import time
    import launcher as L
    emit = _v17_emit("review_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    try:
        import review
    except Exception as exc:
        emit("审核模块不可用: %r" % (exc,))
        return 1
    flags = [a for a in argv if str(a).startswith("--")]
    tags = [str(a) for a in argv if not str(a).startswith("--")]
    emit(review.stat(app, cfg))
    rows = review.pending(app, cfg)
    for r in rows[:30]:
        emit("  %s %s: %s" % (r["tag"], r["label"],
                              r["content"][:60].replace("\n", " ")))
    if len(rows) > 30:
        emit("  ...还有 %d 条没列出来(全在审核窗里翻)" % (len(rows) - 30))
    if not flags:
        emit("口径: 全留 -> --keep ; 不保留某几句 -> --drop <指纹>... ; 其余一律不动。")
        return 0
    if L.pet_running():
        emit("桌宠正在跑, 命令行不写她的对话记录 —— 用配置面板/右键的审核窗勾。")
        return 1
    if "--drop" in flags:
        if not tags:
            emit("--drop 后面一个指纹都没给, 什么都没删(这是好事)。")
            return 1
        r = review.apply(app, cfg, tags, time.time())
        emit("删掉不保留的: %r" % (r,))
    elif "--keep" in flags:
        r = review.apply(app, cfg, [], time.time())
        emit("本轮 %d 条全部保留: %r" % (len(rows), r))
    else:
        emit("认不出的开关: %s (--keep / --drop)" % " ".join(flags))
        return 1
    emit("审完: " + review.stat(app, cfg))
    return 0


def unified_cli(argv):
    """定期统一学习的读数与遥控: 默认只看, --start/--cancel/--import 需要桌宠在跑。

    开工前必过路由闸门(学习全程公用 AI 断开, CC Switch 得指着 U 盘那家本地供应商);
    盘上用户数据只读, 中间产物进桌宠文件夹, 训练工作区在 X:\\QianWorkspace。
    """
    import launcher as L
    emit = _v17_emit("study_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    try:
        import study
    except Exception as exc:
        emit("统学模块不可用: %r" % (exc,))
        return 1
    verb = str(argv[0]).strip().casefold() if argv else ""
    if verb in ("--start", "start", "--cancel", "cancel", "--import", "import"):
        if not L.pet_running():
            emit("桌宠没在跑: 命令行拉起的进程一退, 学习的线程就没了 —— "
                 "开工/停手/收下结果请在配置面板「统学」页点(或先把桌宠启动)。")
            return 1
        rest = " ".join(str(a) for a in argv[1:]).strip()
        cmd = {"--start": "STUDY start", "start": "STUDY start",
               "--cancel": "STUDY cancel", "cancel": "STUDY cancel",
               "--import": "STUDY import", "import": "STUDY import"}[verb]
        if rest:
            cmd += " " + rest
        ack = L.send_cmd(cmd) or "NOCONN 桌宠没有应答"
        emit("桌宠: " + ack)
        return 0 if "NO " not in ack.upper() and not ack.startswith("NOCONN") else 1
    ack = _v17_pet_says(emit, "STUDY describe")
    if ack:
        emit("桌宠: " + ack)
    for ln in study.describe(app, cfg).splitlines():
        emit(ln)
    pf = study.preflight(app, cfg)
    emit("闸门: %s" % ("可以开工" if pf.get("ok") else "开不了 —— " + str(pf.get("error") or "?")))
    ws, why = study.workspace(cfg)
    emit("训练工作区: %s (%s)" % (ws or "找不到", why))
    if ws:
        job = study.newest_job(ws)
        if job:
            emit("工作区最近的作业: %s -> %r" % (job, study.out_status(ws, job)))
    for h in study.history(app)[-3:]:
        emit("  历史: %s job=%s 样本=%s %s" % (h.get("at"), h.get("job"),
                                             h.get("samples"), h.get("phase")))
    return 0


def study_import_cli(argv):
    """把 U 盘工作区里学完的适配器收进桌宠文件夹(不写回 U 盘)。"""
    return unified_cli(["--import"] + list(argv))


def temp_cli(argv):
    """临时借一次公用 AI 处理一条数据: 默认只打印"将要发出去什么", --send 才真发。

    需求书 §3/§6: 临时处理不改默认路由, 结果三不进(不进学习库/不进记忆抽取/不进成长阶段),
    默认不落地; 总开关和允许范围都在配置面板「临时」页。
    """
    import launcher as L
    emit = _v17_emit("temp_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    try:
        import tempai
    except Exception as exc:
        emit("临时处理模块不可用: %r" % (exc,))
        return 1
    emit(tempai.stat(cfg))
    if not tempai.enabled(cfg):
        emit("面板里「临时公用 AI 处理」是关着的 —— 先去「临时」页打开, 再选允许的数据范围。")
        return 1
    send = bool(argv and str(argv[0]) in ("--send", "send"))
    rest = [str(a) for a in argv if not str(a).startswith("--")]
    scope = rest[0] if rest else "text"
    text = " ".join(rest[1:]) if len(rest) > 1 else ""
    if not text:
        emit("用法: --temp [--send] <范围> <文字>, 范围 = "
             + "/".join(tempai.allowed_scopes(cfg)) + " (未给的允许范围会被拒)。")
        return 1
    ack = _v17_pet_says(emit, "TEMP list")
    if ack:
        emit("最近的临时处理: " + ack)
    if not send:
        emit(tempai.preview_text(tempai.preflight(app, cfg, scope, text)))
        emit("上面就是将要发出去的全部内容 —— 确认无误再加 --send。")
        return 0
    r = tempai.run(app, cfg, scope, text, confirmed=True)
    if r.get("ok"):
        emit("回话: " + str(r.get("reply") or "(空)"))
        emit("去向: %s (三不进: 不进学习库/不进记忆/不改成长阶段)"
             % ("按面板设置落了一份到 study\\result\\temp\\"
                if bool(cfg.get("temp_result_save", False)) else "只在屏幕上说一遍, 不写盘"))
        return 0
    emit("没发出去 [%s] %s" % (r.get("stage") or "?", r.get("error") or "?"))
    return 1
def pokeai_cli(argv):
    """戳一戳台词本(v18): 默认报一行读数; dump/env/ask/sweep 各管一件。

    桌宠在跑时读数和清扫都问她要(和配置面板同源), 没跑就本地自己算。
    """
    import launcher as L
    emit = _v17_emit("pokeai_cli.txt")
    cfg = L.load_settings()
    app = str(L.APP_DIR)
    try:
        import pokeai
    except Exception as exc:
        emit("戳一戳模块不可用: %r" % (exc,))
        return 1
    sub = (str(argv[0]) if argv else "stat").strip().casefold()
    rest = [str(a) for a in (argv or [])[1:]]
    path = pokeai.path_for(app, cfg)
    if sub in ("stat", "now", "sweep") and L.pet_running():
        ack = _v17_pet_says(emit, "POKEAI " + ("now" if sub != "sweep" else "sweep"))
        if ack:
            emit(ack)
            return 0
    entries = pokeai.read_entries(path, cfg)
    if sub in ("stat", "now"):
        emit(pokeai.status_line(cfg, path, entries, "命令行看的(桌宠没在跑)"))
        for ln in pokeai.dump_lines(entries, 6, cfg):
            emit("  " + ln)
        return 0
    if sub == "dump":
        n = int(rest[0]) if rest and str(rest[0]).isdigit() else 20
        rows = pokeai.dump_lines(entries, n, cfg)
        emit("台词本 %s 共 %d 条, 末尾 %d 条:" % (path.name, pokeai.count(entries), len(rows)))
        for ln in rows:
            emit("  " + ln)
        return 0
    if sub == "env":
        emit(pokeai.env_text(cfg, _pokeai_sample(), _pokeai_weather(app, cfg), ""))
        emit("↑ 这就是将要发给 AI 的全部内容 —— 里面没有你和她讲过的任何一句话。")
        return 0
    if sub == "sweep":
        kept, dropped = pokeai.decay(entries, cfg, pokeai.now_time(), pokeai.size_kb(path))
        if dropped is None:
            emit(pokeai.status_line(cfg, path, entries, "这一轮没到遗忘线, 一条都没丢"))
            return 0
        ok, why = pokeai.write_entries(path, kept, cfg)
        emit("%s忘掉一句:「%s」(现在还剩 %d 条)%s"
             % ("写好了: " if ok else "没写成: ", (dropped.get("text") or "")[:40],
                pokeai.count(kept), (" " + why) if why else ""))
        return 0 if ok else 1
    if sub == "ask":
        ack = _v17_pet_says(emit, "POKEAI ask")
        if ack and ack.strip().upper().endswith("TRUE"):
            emit("这一句交给桌宠现编了(她那边会进气泡, 也记进台词本): " + ack)
            return 0
        import chat as C
        import router
        env = pokeai.env_text(cfg, _pokeai_sample(), _pokeai_weather(app, cfg), "")
        # 桌宠不在： 命令行借同一张嘴问一句（同一张条子/同一个两发口径/同一个收口）。
        r = C.pro_send(cfg, pokeai.poke_topic(cfg, env),
                       gate=lambda: router.gate(cfg, "daily"))
        if not r.get("ok"):
            emit("没现编出来: %s" % (r.get("error") or "?"))
            return 1
        emit("现编一句: %s" % r.get("text"))
        e = pokeai.make_entry(r["text"], env=env)
        dup = pokeai.is_duplicate(entries, e["text"], cfg)
        if dup is not None:
            kept, _ = pokeai.reinforce(entries, dup["text"], cfg)
            ok, why = pokeai.write_entries(path, kept, cfg)
            emit("%s这句 %d 小时内说过, 改为重新记牢%s" % ("写好了: " if ok else "没写成: ",
                                                        int(pokeai._float_cfg(cfg, "pokeai_dup_hours", 24.0, 0.0, 168.0)),
                                                        (" " + why) if why else ""))
        else:
            ok, why, after = pokeai.append_entry(path, e, cfg)
            emit("%s台词本现在 %d 条%s" % ("写好了: " if ok else "没写成: ",
                                        pokeai.count(after), (" " + why) if why else ""))
        return 0 if ok else 1
    emit("用法: --pokeai [stat|dump N|env|ask|sweep]")
    return 1


def _pokeai_sample():
    """命令行自己取一份传感器读数(桌宠在跑时不必, 那是她的事)。"""
    try:
        import senses
        return senses.sample(codex_up=None, slow=False)
    except Exception:  # noqa: BLE001
        return {}


def _pokeai_weather(app, cfg):
    """天气从见闻那本里捞一条洗干净的; 捞不到就当作没这条。"""
    try:
        import digest
        for it in digest.read_items(digest.path_for(app, cfg)).get("machine") or []:
            if it.get("kind") == "weather":
                return it.get("title") or ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def main():
    role, argv = split_role()
    try:                                 # 桌宠没在跑时命令行替她裁一次日志(v17)
        import launcher as L
        if not L.pet_running():
            L.trim_log()
    except Exception:                    # noqa: BLE001 - 裁日志失败不误正事
        pass
    if role == 'pet':
        import pet
        pet.main()
        return 0
    if role == 'watchdog':
        import watchdog
        return watchdog.run(argv)
    if role == 'mark-quit':
        import watchdog
        watchdog.mark_quit()
        return 0
    if role == 'wakeup':
        import wakeup
        wakeup.run(argv)
        return 0
    if role == 'doctor':
        return doctor(quiet='--quiet' in argv)
    # RXH@2026 v20: 装后全链路自检, 供打包闸门调用; 结果也写 pet.selftest.txt
    if role == 'selftest':
        import selftest
        return int(selftest.run())
    if role in ('chat', 'ask'):
        return chat_cli(argv)
    if role in ('learn', 'study'):
        return learn_cli(argv)
    if role in ('proactive', 'pro', 'talk'):
        return pro_cli(argv)
    if role in ('news', 'digest'):
        return news_cli(argv)
    if role == 'senses':
        return senses_cli(argv)
    if role in ('routes', 'route'):
        return routes_cli(argv)
    if role == 'quota':
        return quota_cli(argv)
    if role == 'memory':
        return memory_cli(argv)
    if role == 'review':
        return review_cli(argv)
    if role in ('unified', 'study-report', 'studyrun'):
        return unified_cli(argv)
    if role == 'study-import':
        return study_import_cli(argv)
    if role == 'temp':
        return temp_cli(argv)
    if role == 'pokeai':
        return pokeai_cli(argv)
    if role == 'install':
        import installer
        return installer.install(argv)
    if role == 'uninstall':
        import installer
        return installer.uninstall(argv)
    if role in ('shortcut', 'lnk'):
        import installer
        rm = bool(argv and argv[0] in ('-r', '--remove', 'remove'))
        installer.report(['桌面快捷方式: ' + installer.make_desktop_shortcut(create=not rm)],
                         '快捷方式', bool(argv and '--quiet' in argv))
        return 0
    if role in ('launch', 'start', ''):
        import launch
        code = launch.run(argv)
        try:
            import launcher as L
            import installer
            if not installer.self_ok():
                L.log('launch: 自启三件套不完整, 自动补装')
                installer.install(['--quiet'])
        except Exception as exc:
            try:
                import launcher as L
                L.log('launch: 自动补装失败 %r' % (exc,))
            except Exception:
                pass
        return code
    import launcher as L
    L.log('未知角色: %s (argv=%r)' % (role, argv))
    return 2


if __name__ == '__main__':
    try:
        _code = main()
    except SystemExit as _e:
        _code = _e.code if isinstance(_e.code, int) else 0
    except BaseException:
        _code = 1
        try:
            import os as _os
            import traceback
            _base = _os.path.dirname(_os.path.abspath(sys.executable)) if getattr(sys, 'frozen', False) else _os.path.dirname(_os.path.abspath(__file__))
            with open(_os.path.join(_base, 'pet.startup.err'), 'a', encoding='utf-8') as _fh:
                _fh.write('[main] %s' % traceback.format_exc())
        except OSError:
            pass
    sys.exit(_code if isinstance(_code, int) else 0)
