# -*- coding: utf-8 -*-
"""Codex 桌宠 · 千小姐 —— 常驻桌面, 实时显示最近 24 小时的 token 消耗。

数据来自 CC Switch 的本地数据库 (~/.cc-switch/cc-switch.db), 只读访问。
渲染 = Pillow 合成一张带 alpha 的画布, 再用 UpdateLayeredWindow 贴到
一个无边框 / 置顶 / 逐像素透明的 Win32 窗口上, 所以立绘背景是透明的。

RXH@2026: 立绘三级兜底(_load_sprite), 立绘右下角带水印; 版本号见 launcher.WATERMARK。
"""
from __future__ import annotations

import collections
import math             # noqa: F401  RXH@2026 v23: 呼吸浮动随 on_tick 住进 petevents, 这里只留依赖语义
import queue
import random
import select           # noqa: F401  RXH@2026 v23: 收包等待随 pump_ipc 住进 petevents
import socket
import sys
import threading
import time
import qianlife as life
import traceback        # noqa: F401  RXH@2026 v23: 渲染失败的日志栈随 on_tick 住进 petevents
from pathlib import Path

_HERE = Path(__file__).resolve().parent
FROZEN_PET = bool(getattr(sys, 'frozen', False))
if not FROZEN_PET:                         # exe 版自带依赖, 不需要任何 sys.path 兜底
    sys.path.insert(0, str(_HERE))
    sys.path.insert(0, str(_HERE / 'libs'))   # 自带依赖副本, 优先于用户级 site-packages


# ---------------------------------------------------------------- 依赖兜底
# 看门狗/计划任务拉起的子进程, 环境块来自登录时的注册表, 用户级 site-packages
# (pip --user 装的 numpy / Pillow) 可能不在 sys.path 上 -> 启动即 ModuleNotFoundError。
# 这里显式把候选目录补进 sys.path, 并把现场信息写进 pet.startup.err 方便排查。
def _diag(mod, added):
    try:
        import os
        base = Path(sys.executable).resolve().parent if FROZEN_PET else Path(__file__).resolve().parent
        with open(str(base / 'pet.startup.err'), 'a',

                  encoding="utf-8") as fh:
            fh.write("[%s] %s 缺失 -> 补路径 %s\n  exe=%s\n  cwd=%s\n  USERPROFILE=%r APPDATA=%r\n"
                     "  PYTHONPATH=%r\n  sys.path=%r\n"
                     % (time.strftime("%H:%M:%S"), mod, added, sys.executable,
                        os.getcwd(), os.environ.get("USERPROFILE"), os.environ.get("APPDATA"),
                        os.environ.get("PYTHONPATH"), sys.path))
    except OSError:
        pass


def _fix_user_site():
    if FROZEN_PET:
        return []
    import glob
    import os
    cands = [str(Path(__file__).resolve().parent / "libs")]
    try:
        import site
        cands.append(site.getusersitepackages())
    except Exception:  # noqa: BLE001
        pass
    drive = os.environ.get("SystemDrive") or "C:"
    cands += glob.glob(os.path.join(drive, os.sep, "Users", "*", "AppData", "Roaming",
                                    "Python", "Python3*", "site-packages"))
    cands += glob.glob(os.path.join(drive, os.sep, "Users", "*", "AppData", "Local",
                                    "Packages", "*", "LocalCache", "Roaming", "Python",
                                    "Python3*", "site-packages"))
    added = []
    for c in cands:
        if c and os.path.isdir(c) and c not in sys.path:
            sys.path.append(c)
            added.append(c)
    return added


for _mod in ("numpy", "PIL"):
    try:
        __import__(_mod)
        break
    except ModuleNotFoundError:
        _diag(_mod, _fix_user_site())
else:
    raise

import numpy as np        # noqa: F401, I001  RXH@2026 v22: 拆分后 np 在 petlayout 里用, 此行只保留依赖兜底语义
from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: F401  RXH@2026 v22: ImageFont 随拆分带入住 petlayout

import ccusage
import launcher as L
import win32layer as wl
# RXH@2026 v22: 拆分第一刀 —— 主题色/字体/台词/气泡排版/立绘兜底整带搬进 petlayout.py,
# 这里再导出: pet 模块全局的名字一个不少, Pet 类调用点零改动。
from petlayout import (
    INK, LAV, WHITE, DIM, GOLD, RED,    # noqa: F401  RXH@2026 v23: 上色随 build_base 搬家, 仍是 pet 的模块全局
    FONT_REG, FONT_BOLD, FONT_NUM, _fonts, _MEASURE,    # noqa: F401
    font, split_compact, text_runs,    # noqa: F401  RXH@2026 v23: font/text_runs 随渲染搬家, 名字照旧再导出
    PHRASES_IDLE, PHRASES_HEAVY, PHRASES_EMPTY,
    PHRASES_PET, PHRASES_FEED, PHRASES_GUESS_ASK,    # noqa: F401  RXH@2026 v26: 抚摸/投喂/猜心情
    HOTKEY_CHAT, HOTKEY_DETAIL, HOTKEY_HIDE,   # RXH@2026 v31
    BUBBLE_TEXT_W, BUBBLE_LINE_H, BUBBLE_PAD_X, BUBBLE_PAD_Y, BUBBLE_MAX_LINES,    # noqa: F401
    fit_text, wrap_text, bubble_metrics, draw_bubble,    # noqa: F401  RXH@2026 v23: 排版带随 build_base 搬家
    premult_resize, alpha_rects, _placeholder_char, _load_sprite,    # noqa: F401
)
# RXH@2026 v23: 拆分第二刀 —— 事件处理/渲染大件/右键菜单/IPC 泵的实现搬进 petevents.py,
# Pet 类里保留同名薄委托。搬走的实现要读的 pet 全局(chat/configui/_CHAT_WHY/_V17...)
# 靠下面这行 bind_host 回填, petevents 不重复 import 那些可选模块。
import petevents                          # noqa: E402  RXH@2026 v23: 与 petlayout 同批
import petrender                           # noqa: E402  RXH@2026 v25: 拆分第三刀 —— 窗口几何族
import contextlib

petevents.bind_host(sys.modules[__name__])    # RXH@2026 v23: 回填宿主全局

petrender.bind_host(sys.modules[__name__])     # RXH@2026 v25: 回填宿主全局(第三刀)

# --------------------------------------------------------------- 对话补丁依赖
# 这两个模块缺任何一个, 桌宠都必须照常显示用量, 不能起不来:
#   chat   没了 -> 彻底没有对话功能(菜单里会写明原因)
#   chatui 没了 -> 这台机器的 Python 没带 tkinter, 只能用 --chat 命令行或 IPC 提问
_CHAT_WHY = ""
try:
    import chat                                   # 对话引擎(标准库 urllib)
    import chatlog                                # 对话日志 = 记忆本体(桌宠文件夹里的 TXT)
    import learn                                  # 学习档案 = 她学着看你(又一个 TXT)
except Exception as _exc:                         # noqa: BLE001
    chat = None
    chatlog = None
    learn = None
    _CHAT_WHY = "chat 模块加载失败: %r" % (_exc,)
try:
    import chatui                                 # 悬浮输入条(tkinter)
except Exception as _exc:                         # noqa: BLE001
    chatui = None
    if not _CHAT_WHY:
        _CHAT_WHY = "输入条不可用: %r" % (_exc,)

# 二维配置面板（v15）。
# configui 单独一个 try: 面板没了顶多不能点着设置, 桌宠照样跑、照样聊天。
# 它和输入条一样活在守护线程里 —— 主线程只投队列, 一个 tkinter 对象都不碰。
_CFG_WHY = ""
try:
    import configui                               # 二维配置面板(tkinter)
except Exception as _exc:                         # noqa: BLE001
    configui = None
    _CFG_WHY = "配置面板不可用: %r" % (_exc,)

# ---------------------------------------------------- 主动搭话补丁的三个模块
# 少掉任何一个, 桌宠照样聊天照样显示用量, 只是不会自己开口:
#   senses      没了 -> 感觉不到电脑上的变化(回来/拔电/盘满/换程序)
#   digest      没了 -> 没有见闻可分享(见闻 TXT 也就不会被创建)
#   proactive   没了 -> 没有节流和选题, 不敢让她乱插话
_PRO_WHY = ""
try:
    import senses                                # 本地感知: 一眼就能看完, 不发网络
    import digest                                # 见闻: 联网抓的, 只准工作线程碰
    import proactive as proactive_mod             # 搭话决策: 什么时候说/说什么
except Exception as _exc:                         # noqa: BLE001
    senses = None
    digest = None
    proactive_mod = None
    _PRO_WHY = "主动搭话模块加载失败: %r" % (_exc,)

# --------------------------------------------------------------- 心情引擎
# emotions 单独一个 try: 它坏了不该把感知/搭话一起带走, 顶多让她一直没情绪。
_EMO_WHY = ""
try:
    import emotions as emo_mod                    # 喜怒哀乐: 从哪儿来, 怎么说话
except Exception as _exc:                         # noqa: BLE001
    emo_mod = None
    _EMO_WHY = "心情模块加载失败: %r" % (_exc,)

# ------------------------------------------------- v26: 音效 / 养成 / 陪伴 / 人设包
# 四个都是"活物层"的配角: 少掉任何一个, 桌宠照常跑, 只是不发声/不记账/不陪伴。
_V26_WHY = ""
try:
    import sfx as sfx_mod                          # 纯 stdlib 合成的短音效
    import raising as raising_mod                  # 饱腹/好感/精神三条养成值
    import companion as companion_mod              # 键鼠陪伴: 只数数, 不看内容
    import persona as persona_mod                  # 人设包: 换台词/立绘/系统设定
except Exception as _exc:                          # noqa: BLE001
    sfx_mod = raising_mod = companion_mod = persona_mod = None
    _V26_WHY = "v26 交互模块加载失败: %r" % (_exc,)

# ------------------------------------------------- v27: 提醒 / 小结
# 还是"锦上添花"那一类: 少掉任何一个, 她照常站在桌上, 只是不催水/不报小结。
_V27_WHY = ""
try:
    import reminders as reminders_mod          # 日常关怀: 喝水/久坐/收工
    import recap as recap_mod                  # 今日小结: 记账 + 每晚一句话
except Exception as _exc:                        # noqa: BLE001
    reminders_mod = recap_mod = None
    _V27_WHY = "v27 可选模块加载失败: %r" % (_exc,)

# ------------------------------------------------- v30: 说话预算
# 同一类"锦上添花": 少掉它她照样说话, 只是不再拦着重复唠叨。
_V30_WHY = ""
try:
    import talkbudget as talkbudget_mod      # 主动开口的公共闸门
except Exception as _exc:                     # noqa: BLE001
    talkbudget_mod = None
    _V30_WHY = "v30 说话预算模块加载失败: %r" % (_exc,)

# ------------------------------------------------- v31: 生活层二期
# 依旧是"锦上添花": 少掉任何一个, 她照常站在桌上, 只是不报简报/不听歌/不发成就。
_V31_WHY = ""
try:
    import brief as brief_mod                  # 早安简报: 到点一句话
    import music as music_mod                  # 正在播放: 轮询系统 SMTC
    import feats as feats_mod                  # 成就册 + 纪念日
    import amuse as amuse_mod                  # 猜拳/求签/占卜(纯台词, 不动美术)
except Exception as _exc:                      # noqa: BLE001
    brief_mod = music_mod = feats_mod = amuse_mod = None
    _V31_WHY = "v31 生活层二期模块加载失败: %r" % (_exc,)


def chat_default_system() -> str:
    """千小姐的出厂人设文案(唯一真相在 chat.DEFAULT_SYSTEM, 这里只借不抄)。"""
    try:
        import chat as _chat
        return str(getattr(_chat, "DEFAULT_SYSTEM", "") or "")
    except Exception:                             # noqa: BLE001
        return ""


# 只读眼睛（v14）。
# fileview 单独一个 try: 它坏了不该把心情/搭话一起带走,
# 顶多她看不见他的文件, 照常聊天。这台眼睛只会看不会动:
# 全程只 open(..., "rb") + os.scandir, 没有写、没有删、没有改名。
_FILE_WHY = ""
try:
    import fileview                             # 只读翻 D 盘和桌面, 回答他的提问
except Exception as _exc:                       # noqa: BLE001
    fileview = None
    _FILE_WHY = "只读眼睛模块加载失败: %r" % (_exc,)

# 统一本地学习与路由（v17）。
# 这一整组全是"副业": 哪一个没带上, 桌宠都必须照常聊天、照常画、照常开面板。
# 所以一个模块一个坑, 谁坏了只在自己的菜单项里写明原因:
#   router      没了 -> 闸门当"没有闸门"(照发), 只看不见路由读数
#   memorydb    没了 -> 只有 v1 那份 TXT 长期记忆, 行为退回 v16
#   quota       没了 -> 不报空间水位, 也不压缩(照样写文件, 只是没人盯着)
#   compliance  没了 -> 公用那条路直接拒绝(tempai 自己判), 宁可不发
#   review      没了 -> 审核水位不动, 对话日志一句都不删
#   reviewui    没了 -> 审核只能走 IPC / 命令行, 不弹第三块窗
#   study       没了 -> 学习/打包整块不可用, 提示照实说
#   tempai      没了 -> 临时公用 AI 处理不可用(默认本来就是关的)
#   pokeai      没了 -> 戳她还是那句本地台词, 只是不再照着真实环境现编
_V17 = {}


def _v17_import(name, cn):
    """带回一个 v17 模块; 带不回来只记一句原因, 不许把桌宠一起带走。"""
    try:
        return __import__(name)
    except Exception as exc:  # noqa: BLE001
        _V17[name] = "%s模块加载失败: %r" % (cn, exc)
        return None


router = _v17_import("router", "路由")              # CC Switch 路由: 只读地看清连着谁
memorydb = _v17_import("memorydb", "记忆库")         # SQLite: 记住/遗忘/成长阶段
quota = _v17_import("quota", "空间配额")             # 300MB 三池 + 适当压缩
compliance = _v17_import("compliance", "合规")       # 脱敏/抽象化/匿名化校验
review = _v17_import("review", "对话审核")           # 人工审核: 保留的才进学习包
reviewui = _v17_import("reviewui", "审核窗")         # 审核窗(第三个 tkinter 线程)
study = _v17_import("study", "统一学习")             # 只读扫描 -> 数据集 -> 打包 -> 导入
tempai = _v17_import("tempai", "临时处理")           # 用户点名才借一次公用 AI
pokeai = _v17_import("pokeai", "戳一戳")             # 戳一下: 照此刻真实环境现编一句(v18)

# --------------------------------------------------------------------------- 主题


# ========================================================================= 主类
class Pet:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.cfg = L.load_settings()
        self.routine = life.daily.Day(self.cfg,L.APP_DIR)
        self.work38 = life.work.Work(L.APP_DIR)
        self.home40 = life.home.Home(L.APP_DIR)
        self._cfg_stamp = self._stamp()
        self.scale = wl.set_dpi_aware()
        self.src = _load_sprite(L.ASSET_DIR, self.cfg)          # RXH@2026: 缺图不再崩

        self.report: ccusage.UsageReport | None = None
        self.prev_total = None
        self.floats = []            # [(text, 生成时间)]
        self.phrase = ""
        self.phrase_until = 0.0
        self.next_phrase_at = time.time() + 12
        self.last_codex_check = 0.0
        self.codex_up = True
        self.manual_hidden = False
        self.base = None            # 缓存的静态画面
        self.base_mask = None
        self.layout = None
        self.char_anchor = None           # 立绘脚底中点的屏幕坐标, 见 _apply_anchor
        self.quiet_home = None            # 安静版画布的原点, 存 settings 用
        self.quiet_off = (0, 0)           # 当前画布原点 -> 安静版原点 的差
        anch = self.cfg.get("anchor")
        if anch and len(anch) >= 2:
            self.char_anchor = (int(anch[0]), int(anch[1]))
        self.dirty = True
        self.stop_evt = threading.Event()
        self.refresh_evt = threading.Event()
        self.t0 = time.time()

        self._resize_char()
        ax, ay, ar, ab = wl.work_area()
        self.area = (ax, ay, ar, ab)
        pos = self.cfg.get("pos")
        if not pos:
            pos = [ar - 420, ab - 560]
        self.home = [int(pos[0]), int(pos[1])]
        self.bob = 0
        self.win = wl.LayeredWindow(self.home[0], self.home[1], 10, 10)
        self.win.create("Codex 桌宠")
        self.win.on_tick = self.on_tick
        self.win.on_rclick = self.on_rclick
        self.win.on_dblclick = lambda x, y: self.toggle("show_detail")
        self.win.on_click = self.on_click
        self.win.on_dragged = self.on_dragged
        self.win.on_dragstart = self.on_drag_start
        self.win.on_dragmove = self.on_drag_move
        self.dragging = False
        self.win.on_closed = self.quit
        self._frame = 0

        # ---------------------------------------------------------- 对话补丁
        self.chat = None
        if chat is not None:
            try:
                self.chat = chat.Chat(
                    self.cfg,
                    history_path=L.APP_DIR / "chat_history.json",
                    log_path=self.log_path(),
                    profile_path=self.learn_path())   # 学习本体: 她写的档案 TXT
            except Exception as exc:  # noqa: BLE001
                L.log("对话引擎初始化失败: %r" % (exc,))
        # ------------------------------------------------------ 主动搭话补丁
        self.pro = None
        if proactive_mod is not None:
            try:
                self.pro = proactive_mod.Proactor(self.cfg)
            except Exception as exc:  # noqa: BLE001
                L.log("搭话决策初始化失败: %r" % (exc,))
        # ------------------------------------------------------ 心情引擎
        # 喜怒哀乐不是贴纸: 她此刻什么心情, 决定她开口勤不勤、挑哪件事说、
        # 以及那句话到底怎么说。心情存在桌宠文件夹里的一个 JSON, 可删。
        self.mood = None
        if emo_mod is not None:
            try:
                self.mood = emo_mod.Mood(self.cfg, path=self.mood_path())
                self.mood.load()                  # 接上上次的心气
            except Exception as exc:  # noqa: BLE001
                self.mood = None
                L.log("心情引擎初始化失败: %r" % (exc,))
        if self.chat is not None and self.mood is not None:
            self.chat.mood_provider = self.tone_layers       # 聊天底色: 心情 + 养成
        # ------------------------------------------------------ v26 活物层
        # 音效/养成/陪伴/人设包 + 落地弹跳这些动画状态, 全在这一次初始化里补齐。
        self._init_v26()
        # ------------------------------------------------------ v27 生活层
        self._init_v27()
        # 只读眼睛（v14）。
        # 她只在他开口问文件的时候去看: 主动搭话那条路永远不走文件上下文。
        if self.chat is not None and fileview is not None:
            self.chat.file_provider = self.file_probe
        if fileview is None:
            L.log("只读眼睛: %s" % _FILE_WHY)
        else:
            try:
                L.log("只读眼睛: %s" % fileview.status_line(self.cfg, L.APP_DIR))
            except Exception as exc:  # noqa: BLE001
                L.log("只读眼睛状态失败: %r" % (exc,))
        # 副业状态（v17）。
        # 路由 / 记忆库 / 空间配额 / 人工审核 / 统一学习 / 临时借一次公用 AI。
        # 六件事的现场只放在下面这些字段里; 碰磁盘的统计和碰网络的探活都丢给
        # 后台线去跑, 主线程只吃缓存好的一行字 —— 副业再慢也不许卡住动画和
        # 对话(需求书 §8: 与原有功能冲突时一律以原功能为准)。
        self._v17_state()             # 十四个字段一次补齐; 清单见下面的 _v17_state
        if self.chat is not None:
            # 三个钩子全可选; 不注入这三行, chat 的行为和 v16 一模一样。
            self.chat.route_gate = self.route_allows_send           # 学习期间锁住公网
            self.chat.memory_provider = self.recall_from_db         # SQLite 召回塞进 system
            self.chat.provenance_hook = self.note_chat_provenance   # 每句标好是谁给的
        L.log("副业模块: %s" % (self.v17_why() or "九个全在"))
        self._pro_await = 0.0          # 她刚搭完一句, 正在等他接话(0=没在等)
        self._mood_boot = time.time()  # 从没说过话时, 冷落从开机那一刻算起
        self._hour_stamp = time.localtime(self._mood_boot).tm_hour
        self._day_stamp = time.localtime(self._mood_boot).tm_mday
        if self.mood is not None:
            try:
                self.mood.push("boot_with_him", now=self._mood_boot)
                if 5 <= self._hour_stamp < 11:
                    self.mood.push("morning_new", now=self._mood_boot)
                elif self._hour_stamp >= 22 or self._hour_stamp < 5:
                    self.mood.push("night_deep", now=self._mood_boot)
                    if self._hour_stamp < 5:
                        self.mood.push("him_staying_up", now=self._mood_boot,
                                       detail="凌晨 %d 点" % self._hour_stamp)
                L.log("心情: %s" % self.mood.status_line())
            except Exception as exc:  # noqa: BLE001
                L.log("开机心情失败: %r" % (exc,))
        # RXH@2026 v26: 开机照一声 - 只这儿一次, sfx_on 关着就完全安静
        try:
            self.sound("hello")
        except Exception as exc:  # noqa: BLE001
            L.log("开机音效失败: %r" % (exc,))
        self._sense_prev = None                   # 上一轮感知, 用来比"变了什么"
        self._sense_events = collections.deque(maxlen=12)   # 攒着的变化
        self._pro_topic = None                    # 已经交给她组织语言的那件事
        self._pro_snap = None                     # 搭话引擎最近一次快照(现编那句也从这儿收)
        self._pro_rev = 0
        self._pro_init = False                    # 头一轮只记版本, 不重播上次那句
        self._pro_beats = 0
        self._menu_open = False                   # 右键菜单开着就别搭话
        self.digest_evt = threading.Event()       # 喊她重新抓一轮见闻
        self._digest_seen = (0, 0)                # 见闻 TXT 的 (大小, 改过时间)
        self.bar = None                 # 输入条按需创建, 不聊天就不起 tkinter
        self.panel = None               # 配置面板同样按需创建, 不打开就不起第二个 tkinter
        self._panel_sig = ""            # 上次推给面板的快照指纹, 变了才回灌
        self.chat_open = False          # 输入条当前是否可见
        self.snap = None                # 最近一次对话快照, 渲染只读它
        self._snap_rev = -1
        self._learn_rev = 0             # 学习状态版本号, 变了才播报一次
        self._learn_init = False        # 头一轮只记版本, 不把上次的状态当新鲜事重播
        self._learn_kick = False        # 开机只补学一次(档案空着才真的会跑)
        self._last_reply_ts = 0.0
        self._chat_at = 0.0             # 最后一次对话时间, 决定卡片挂多久
        self._chat_rescale_at = 0.0       # RXH@2026 v25: "对话窗口改大小后重新开窗"的时刻, 0=没排上
        self.hotkey = ""                # 实际绑上的热键(可能和配置不同)
        self.detail_hotkey = ""         # 实际绑上的明细开关键(同样可能退到候选键)
        self.card_pinned = None         # 开关键的锁: None=跟着设置, True=强制摊开, False=强制收起
        self.win.on_hotkey = self.on_hotkey
        self._bind_hotkey()
        self._prime_from_memory()
        self._show_conflict()

    # ---------------------------------------------------------------- 尺寸/布局
    def _resize_char(self):
        s = self.scale
        self.char_h = max(140, int(self.cfg.get("pet_height", 340) * s))
        self.char_w = max(1, int(round(self.char_h * self.src.width / self.src.height)))
        self.char_img = premult_resize(self.src, (self.char_w, self.char_h))
        self.assets35 = L.ASSET_DIR
        try:
            self.face35 = life.Portrait(self)
        except Exception as exc:
            self.face35 = None
            L.log("表情图层未加载，使用原画 %r" % exc)

    # ---------------------------------------------------------------- v26 活物层
    # 音效 / 养成值 / 键鼠陪伴 / 人设包 / 落地弹跳的状态都在这一次补齐。
    # 四个模块全是可选配角: 少掉任何一个, 桌宠照常跑, 只是没那个功能。
    def raise_path(self):
        """养成存档的路径, 和「千小姐心情.json」同一层、同一套可删逻辑。"""
        try:
            if raising_mod is not None and hasattr(raising_mod, "path_for"):
                return raising_mod.path_for(L.APP_DIR, self.cfg)
        except Exception:                         # noqa: BLE001
            pass
        return L.APP_DIR / "千小姐养成.json"

    def _init_v26(self):
        cfg = self.cfg
        self.sfx = None
        self.raiser = None
        self.comp = None
        self.personas = None
        self._persona = None                      # 当前人设包名(空 = 千小姐本人)
        if sfx_mod is not None:
            try:
                self.sfx = sfx_mod.Sfx(cfg, L.ASSET_DIR)
            except Exception as exc:              # noqa: BLE001
                self.sfx = None
                L.log("音效层初始化失败: %r" % (exc,))
        if raising_mod is not None:
            try:
                self.raiser = raising_mod.Raiser(cfg, self.raise_path())
                self.raiser.load()
                self.raiser.tick()                # 跨天了先把"饿/新的一天"算出来
            except Exception as exc:              # noqa: BLE001
                self.raiser = None
                L.log("养成层初始化失败: %r" % (exc,))
        if companion_mod is not None:
            try:
                self.comp = companion_mod.Companion(cfg)
            except Exception as exc:              # noqa: BLE001
                self.comp = None
                L.log("陪伴层初始化失败: %r" % (exc,))
        if persona_mod is not None:
            try:
                self.personas = persona_mod.Personas(L.APP_DIR, cfg)
                self._persona = str(cfg.get("persona", "") or "").strip()
                if self._persona and self.personas.get(self._persona) is None:
                    self._persona = ""            # 包被删了 -> 回到千小姐本人
            except Exception as exc:              # noqa: BLE001
                self.personas = None
                self._persona = ""
                L.log("人设包初始化失败: %r" % (exc,))
        # 动画/互动状态（渲染只读这些字段, 不在渲染里算时间）。
        self._bounce = 0.0                        # 当前弹跳位移(px), on_tick 里衰减
        self._bounce_v = 0.0                      # 弹跳速度
        self._drag_pts = []                       # 最近几个 (t, x, y), 用来算落地速度
        self._pet_stage = 0                       # 第几段抚摸台词
        self._pet_until = 0.0                     # 这段抚摸还算"连着摸"的截止时刻
        self._click_hist = []                     # 最近几次短按的时刻, 连点也升级成抚摸
        self._guess = None                        # 猜心情局: {"answer":..., "at":...}
        self._guess_at = 0.0
        self._comp_last = ""                      # 陪伴状态机上一次的状态(换档才动心情)
        self._comp_tick = 0.0                     # 上一次读陪伴快照的时刻(0.5 秒一档)
        self._comp_said = 0.0                     # 上一次为陪伴开口说话的时刻(内部另有 900s 防抖)
        self._persona_prev_asset = None           # 人设立绘记账: None=没改过, 换回本人时交还
        self._persona_prev_system = None          # 人设提示的同一笔账(空串=用 chat 内置人设)
        if self._persona:                         # settings.json 里存着人设 -> 开机就换上
            try:
                self._persona_sprite(self._persona)
                self._apply_persona_system()
            except Exception as exc:              # noqa: BLE001
                L.log("人设包开机接线失败: %r" % (exc,))
        if _V26_WHY:
            L.log(_V26_WHY)

    # ---------------------------------------------------------------- v27 生活层
    # 提醒/小结: 两个模块全可选, 少任何一个只是"这一项没有", 绝不带崩主程序。
# RXH@2026 v27 收尾: 微动作层(motion)已下线, 不再参与装载。
    def v27_path(self, name: str):
        """v27 存档路径: 一律给绝对路径, 且必须落在桌宠目录里。

        reminders 拿到路径就直接用(它自己不做绝对性校验), 所以这道闸放在调用方守:
        万一哪天工作目录变了, 记账本也不会被写到别处去。
        """
        try:
            p = (L.APP_DIR / str(name or "")).resolve()
            return p if p.is_absolute() else None
        except Exception:                         # noqa: BLE001
            return None

    def _init_v27(self):
        cfg = self.cfg
        self.reminders = None
        self.recap = None
        self.talk = None
        self.brief = None                     # RXH@2026 v31
        self.music = None                     # RXH@2026 v31
        self.feats = None                     # RXH@2026 v31
        self._pass_until = 0.0                # RXH@2026 v31: 商店"随便说"的放行到期点
        self._brief_w_at = 0.0                # RXH@2026 v31: 简报取天气的节流戳
        self._brief_w = ""                    # RXH@2026 v31: 缓存的"外面天气"
        self._feats_at = 0.0                  # RXH@2026 v31: 成就检查的节流戳
        self._recap_lines = 0
        self._recap_busy = 0.0
        if reminders_mod is not None:
            try:
                self.reminders = reminders_mod.Reminders(
                    cfg, state_path=self.v27_path(reminders_mod.STATE_NAME),
                    idle_fn=self.remind_idle_min)
                self.reminders.load()
            except Exception as exc:              # noqa: BLE001
                self.reminders = None
                L.log("日常提醒初始化失败: %r" % (exc,))
        if recap_mod is not None:
            try:
                self.recap = recap_mod.Recap(
                    cfg, state_path=self.v27_path(recap_mod.STATE_NAME),
                    providers=self.recap_providers(), log=L.log)
                self.recap.load()
            except Exception as exc:              # noqa: BLE001
                self.recap = None
                L.log("小结层初始化失败: %r" % (exc,))
        # RXH@2026 v27: persona_sample 开时, 开机补一份人设样本(只在缺文件时写, 幂等)
        if persona_mod is not None and bool(cfg.get("persona_sample", False)):
            try:
                got, why = persona_mod.ensure_sample(L.APP_DIR, overwrite=False)
                if got is None:
                    L.log("人设样本未就绪: %s" % (why or ""))
            except Exception as exc:              # noqa: BLE001
                L.log("人设样本补写失败: %r" % (exc,))
        # RXH@2026 v30: 说话预算闸门(纯内存, 不碰盘不联网)
        if talkbudget_mod is not None:
            try:
                self.talk = talkbudget_mod.TalkBudget(cfg, log=L.log)
            except Exception as exc:           # noqa: BLE001
                self.talk = None
                L.log("说话预算初始化失败: %r" % (exc,))
        # ---- RXH@2026 v31: 简报 / 正在播放 / 成就册(全部可选, 炸了不影响人设) ----
        if brief_mod is not None:
            try:
                self.brief = brief_mod.MorningBrief(cfg, log=L.log)
            except Exception as exc:          # noqa: BLE001
                self.brief = None
                L.log("简报层初始化失败: %r" % (exc,))
        if music_mod is not None:
            try:
                self.music = music_mod.MusicWatch(cfg, log=L.log)
                if self.music.enabled():
                    self.music.start()
            except Exception as exc:          # noqa: BLE001
                self.music = None
                L.log("音乐感知初始化失败: %r" % (exc,))
        if feats_mod is not None:
            try:
                self.feats = feats_mod.Feats(cfg, app_dir=str(L.APP_DIR), log=L.log)
                self.feats.load()
            except Exception as exc:          # noqa: BLE001
                self.feats = None
                L.log("成就册初始化失败: %r" % (exc,))
        if _V31_WHY:
            L.log(_V31_WHY)
        if _V27_WHY:
            L.log(_V27_WHY)

    def remind_idle_min(self) -> float:
        """reminders 的空闲探针(RXH@2026 v27): 你离开电脑多久了(分钟)。

        只读感知层每轮留下的那一个数, 不自己开钩子也不发网络请求。
        探不到就报 0.0 —— 宁可当"人在椅子上", 也别因为读不到就催他起来。
        """
        try:
            return max(0.0, float((self._sense_prev or {}).get("idle_min") or 0.0))
        except Exception:                         # noqa: BLE001
            return 0.0

    def recap_note(self, field: str, n: float = 1.0):
        """给小结记一笔(RXH@2026 v27): 说了一句/一条见闻/一次提醒/被戳一下。

        异常全吃: 账记不上顶多小结少一行, 不能影响她正常说话。
        """
        rc = getattr(self, "recap", None)
        if rc is None:
            return
        try:
            rc.add(field, n)
        except Exception as exc:
            L.report_fault("pet.recap_note", exc)

    def recap_providers(self) -> dict:
        """小结取数的手(RXH@2026 v27): 只给能立刻算完的, 一律不碰盘不碰网不起线程。

        注意 recap 对累加字段取的是"读数上限", 所以这里只提供**本身就是当日累计**
        的量(互动数来自 raising.inter_today, 陪伴分钟来自 companion);
        说几句/见闻几条这种"要一次一次加"的走 recap_note。
        """
        return {
            "inter": self._recap_inter,
            "busy_min": self._recap_busy_min,
            "tokens": self._recap_tokens,
            "feed": lambda: self._recap_bar("feed"),
            "spirit": lambda: self._recap_bar("spirit"),
            "affinity": lambda: self._recap_bar("affinity"),
            "streak": lambda: self._recap_bar("streak"),
        }

    def _recap_inter(self) -> float:
        r = getattr(self, "raiser", None)
        if r is None:
            return 0.0
        try:
            return float(getattr(r, "inter_today", 0) or 0)
        except Exception:                         # noqa: BLE001
            return 0.0

    def _recap_busy_min(self) -> float:
        """陪你敲键盘的分钟数: companion 开着就用它的当日账, 关了就用主线程记的这份。"""
        c = getattr(self, "comp", None)
        if c is not None:
            try:
                return float(c.busy_minutes_today or 0.0)
            except Exception:                     # noqa: BLE001
                pass
        return float(getattr(self, "_recap_busy", 0.0) or 0.0)

    def _recap_tokens(self) -> float:
        rep = getattr(self, "report", None)
        if rep is None:
            return 0.0
        try:
            return float(getattr(rep, "total_tokens", 0) or 0)
        except Exception:                         # noqa: BLE001
            return 0.0

    def _recap_bar(self, key: str) -> float:
        r = getattr(self, "raiser", None)
        if r is None:
            return 0.0
        try:
            return float((r.bars() or {}).get(key) or 0.0)
        except Exception:                         # noqa: BLE001
            return 0.0

    def sound(self, event: str):
        """响一声。没带音效层/没开就是哑的, 绝不因此抛异常。"""
        try:
            if self.sfx is not None:
                self.sfx.play(event)
        except Exception:                         # noqa: BLE001
            pass

    # RXH@2026 v26: 人设包只接管这三类搭话台词; 摸头/投喂/猜心情的池子在代码里,
    # 不去问包(问了 persona 会把"未知台词类型"记进坏包台账, 白脏一笔)。
    _PERSONA_KINDS = ("idle", "heavy", "empty")

    def _pool(self, kind: str, fallback):
        """台词取用统一走这里: 装了人设包就用包里的, 否则用代码里那三组。"""
        try:
            if (kind in self._PERSONA_KINDS and getattr(self, "personas", None) is not None
                    and self._persona):
                got = self.personas.phrases(self._persona, kind)
                if got:
                    return list(got)
        except Exception:                         # noqa: BLE001
            pass
        return fallback


    def feed_snack(self) -> str:
        """右键投喂: 养成值 + 心情 + 一声 + 一句嘴硬。"""
        line = ""
        if self.raiser is not None:
            line = self.raiser.feed_snack()
        if not line:
            line = random.choice(self._pool("feed", PHRASES_FEED))
        self.sound("feed")
        life.stage.react(self,"tea",4.5)
        try:
            if self.mood is not None:
                self.mood.push("fed")
        except Exception:                         # noqa: BLE001
            pass
        return line or "嗯。"

    def guess_start(self) -> str:
        """出一题让他猜心情: 三个选项, 下一句聊天内容就当答案接掉。"""
        if self.mood is None:
            return "我现在没心情可言, 猜不了。"
        try:
            st = self.mood.state() or {}
        except Exception as exc:                  # noqa: BLE001
            return "猜心情的题出不来: %r" % (exc,)
        key = str(st.get("mood", ""))
        cn = str(st.get("cn", ""))
        if not key or not cn:
            return "这题出不出来, 算了。"
        try:
            import emotions as _E
            others = [v["cn"] for k, v in _E.MOODS.items() if k != key]
        except Exception:                         # noqa: BLE001
            others = ["平静", "欢喜", "犯困", "闹小脾气"]
        random.shuffle(others)
        opts = [cn] + others[:2]
        random.shuffle(opts)
        self._guess = {"answer": cn, "at": time.time()}
        self._guess_at = time.time()
        q = random.choice(self._pool("guess", PHRASES_GUESS_ASK))
        self.say(q + " 是「" + "」「".join(opts) + "」里的哪一个?", 12.0)
        self.dirty = True
        return "出题了: " + " / ".join(opts)

    def judge_guess(self, text: str) -> bool:
        """他答了这一句: 猜中加好感, 猜错小别扭。返回 True = 这句已被消费。"""
        g = getattr(self, "_guess", None)
        if not g:
            return False
        if time.time() - float(g.get("at", 0)) > 90:
            self._guess = None                    # 过期, 这题作废, 话照常去问 AI
            return False
        self._guess = None
        ans = str(g.get("answer", ""))
        t = (text or "").strip().lower()
        a = ans.strip().lower()
        hit = bool(a) and (a in t or (len(a) >= 2 and t in a) or a[:2] in t)
        if hit:
            self.sound("guess_ok")
            try:
                if self.mood is not None:
                    self.mood.push("guess_ok")
            except Exception:                     # noqa: BLE001
                pass
            if self.raiser is not None:
                try:
                    self.raiser.pet()             # 被懂了 = 涨好感, 用同一条封顶逻辑
                except Exception as exc:
                    L.report_fault("pet.judge_guess", exc)
            self.say("……猜中了。行, 你确实认识我。", 6)
        else:
            self.sound("guess_no")
            try:
                if self.mood is not None:
                    self.mood.push("guess_no")
            except Exception:                     # noqa: BLE001
                pass
            self.say("不对。是「%s」。" % (ans or "不告诉你"), 6)
        self.dirty = True
        return True

    # ---------------------------------------------------- 人设包的两条接缝
    # 都是"薄"的: 立绘只改 cfg["asset"], 人设只改 cfg["chat_system"] 一处,
    # 剩下的仍走 launcher.save_settings / chat.configure 原来的路, 不另开管道。
    _DEFAULT_ASSET = "pet.png"                    # RXH@2026 v26: 出厂立绘的文件名

    def default_asset(self) -> str:
        """出厂立绘名: 取 launcher.DEFAULTS, 取不到就用类上那个常量。"""
        try:
            return str(L.DEFAULTS.get("asset", self._DEFAULT_ASSET) or self._DEFAULT_ASSET)
        except Exception:                         # noqa: BLE001
            return self._DEFAULT_ASSET

    def _persona_sprite(self, name: str) -> bool:
        """把人设包的立绘落到 cfg["asset"]; 切回本人时退回被换掉之前的那一份。

        写的是包内立绘的绝对路径: pet.py 里三处 _load_sprite 都拿 L.ASSET_DIR 拼,
        pathlib 见到带盘符的右操作数会整段取代, 所以重载/换尺寸后仍是同一张图。
        记账只在第一次换包时发生, 用户自己在面板里选的别张皮不会被覆盖。
        """
        cur = str(self.cfg.get("asset", "") or "")
        if self._persona_prev_asset is None:
            self._persona_prev_asset = cur or self.default_asset()
        if name:
            asset = None
            try:
                asset = self.personas.asset_path(name)
            except Exception:                     # noqa: BLE001
                asset = None
            if asset is None:                     # 包里没图 -> 沿用现在这张, 只换嘴
                return False
            want = str(asset)
            if cur == want:
                return False
            self.cfg["asset"] = want
            return self._reload_sprite()
        prev = str(self._persona_prev_asset or "")
        self._persona_prev_asset = None
        if not prev or cur == prev:
            return False
        self.cfg["asset"] = prev
        return self._reload_sprite()

    def _reload_sprite(self) -> bool:
        """立绘换了就重算一遍(缩放尺寸/水印位置跟着新图走)。"""
        try:
            self.src = _load_sprite(L.ASSET_DIR, self.cfg)
            self._resize_char()
            self.dirty = True
            return True
        except Exception as exc:                  # noqa: BLE001
            L.log("换立绘失败(沿用原来那张): %r" % (exc,))
            return False

    def _apply_persona_system(self) -> bool:
        """人设包写了人设提示就顶掉现在那份, 切回本人就交还原来的值。

        记账(和立绘同一套刀法)只在第一次换包时发生: 用户在面板里自己写的
        chat_system 不会被覆盖掉。launcher.DEFAULTS 的口径是空串 = 用 chat.py
        里的内置千小姐人设, 所以交还时宁可写回空串, 也不把内置文案抄进 settings.json。
        """
        txt = ""
        try:
            if getattr(self, "personas", None) is not None and self._persona:
                txt = str(self.personas.system(self._persona) or "").strip()
        except Exception:                         # noqa: BLE001
            txt = ""
        cur = str(self.cfg.get("chat_system") or "")
        if self._persona:
            if self._persona_prev_system is None:
                self._persona_prev_system = cur
            want = txt or str(self._persona_prev_system or "")
        else:
            want = str(self._persona_prev_system or "")
            self._persona_prev_system = None
        if cur == want:
            return False
        self.cfg["chat_system"] = want
        if self.chat is not None:
            try:
                self.chat.configure(self.cfg)
            except Exception as exc:              # noqa: BLE001
                L.log("人设提示应用失败: %r" % (exc,))
        return True

    def persona_label(self, name: str) -> str:
        """包名 -> 面板/菜单上的显示名; 包没了就用目录名。"""
        if not name or getattr(self, "personas", None) is None:
            return name or ""
        try:
            info = self.personas.get(name) or {}
            return str(info.get("label") or "").strip() or name
        except Exception:                         # noqa: BLE001
            return name

    def persona_cycle(self) -> str:
        """换下一个人设包; 走完一圈退回千小姐本人。顺手换立绘/人设/开场白。"""
        if self.personas is None:
            return "人设包模块没带上, 换不了。"
        try:
            names = [str(x or "").strip() for x in (self.personas.names() or [])]
        except Exception as exc:                  # noqa: BLE001
            return "扫描人设包失败: %r" % (exc,)
        cur = str(self._persona or "").strip()
        if not names and not cur:
            return ("还没有人设包: 在桌宠文件夹建 personas 子目录, "
                    "里面放 persona.json 和立绘就能换。")
        ring = names + [""]              # 走完一圈退回千小姐本人
        name = (ring[(ring.index(cur) + 1) % len(ring)]
                if cur in ring else ring[0])
        self._persona = name
        self.cfg["persona"] = name
        self._persona_sprite(name)
        self._apply_persona_system()
        try:
            self.personas.reset()                 # 改完包内文件想立刻见效, 靠这一句丢缓存
        except Exception as exc:
            L.report_fault("pet.persona_cycle", exc)
        L.save_settings(self.cfg)
        self.dirty = True
        if not name:
            return "换回千小姐本人了。"
        hello = ""
        try:
            hello = str(self.personas.greeting(name) or "")
        except Exception:                         # noqa: BLE001
            hello = ""
        if hello:
            self.say(hello, 8.0)
        return "现在我是「%s」。" % (self.persona_label(name),)


    def reminders_toggle(self, kind: str) -> str:
        """菜单/IPC 用(RXH@2026 v27): 开关某一类日常提醒, 顺带落盘。"""
        rm = getattr(self, "reminders", None)
        if rm is None:
            return "提醒层没起来: %s" % (_V27_WHY or "原因不明")
        try:
            line = str(rm.toggle(kind) or "")
        except Exception as exc:                  # noqa: BLE001
            return "这条提醒没开关成: %r" % (exc,)
        try:
            rm.save()
            L.save_settings(self.cfg)             # 开关写回同一个 cfg, 得存住
        except Exception:                         # noqa: BLE001
            pass
        return line or "提醒状态没变。"

    def reminders_snooze(self, kind: str, minutes: float = 15.0) -> str:
        """这一类提醒往后推几分钟再催(RXH@2026 v27)。"""
        rm = getattr(self, "reminders", None)
        if rm is None:
            return "提醒层没起来: %s" % (_V27_WHY or "原因不明")
        try:
            return str(rm.snooze(kind, minutes) or "")
        except Exception as exc:                  # noqa: BLE001
            return "这条提醒没推迟成: %r" % (exc,)

    def recap_now_line(self) -> str:
        """现在就把今天的小结说一遍(RXH@2026 v27), 不管到没到点。"""
        rc = getattr(self, "recap", None)
        if rc is None:
            return "小结层没起来: %s" % (_V27_WHY or "原因不明")
        try:
            rc.sample()
            txt = str(rc.say() or "")
        except Exception as exc:                  # noqa: BLE001
            return "小结没算出来: %r" % (exc,)
        return txt or "今天还没攒出什么可说的。"

    def sfx_toggle(self) -> str:
        on = not bool(self.cfg.get("sfx_on", True))
        self.cfg["sfx_on"] = on
        L.save_settings(self.cfg)
        if on:
            self.sound("hello")
        return "音效已开。" if on else "音效已关, 安静了。"

    def companion_note(self):
        """陪伴层的一拍轮询: 只数动静不碰按键内容, 换档才动心情。"""
        if getattr(self, "comp", None) is None:
            return
        try:
            if not bool(self.cfg.get("companion_mode", False)):
                return
            now = time.time()
            if now - float(getattr(self, "_comp_tick", 0.0) or 0.0) < 0.4:
                return                            # on_tick 是 10 帧一档, 这里再钳一次
            self._comp_tick = now
            snap = self.comp.poll()               # 关着/读不到 -> None
            if not isinstance(snap, dict):
                return
            st = str(snap.get("state") or "")
            if not st or st == getattr(self, "_comp_last", ""):
                return                            # 没换档就别烦她
            self._comp_last = st
            try:
                evs = self.comp.get_events()      # 取走即空, 和 senses.diff 同构
            except Exception:                     # noqa: BLE001
                evs = []
            for ev in (evs or [])[:3]:
                if not isinstance(ev, dict):
                    continue
                if not self.talk_allow("companion"):
                    break
                self.talk_note()
                self.sound("pet")
                self.say(str(ev.get("label") or ""), 5.0)
                self._comp_said = now
                self.dirty = True
                break
            if st == "busy" and int(snap.get("busy_minutes") or 0) >= 20 \
                    and now - float(getattr(self, "_comp_said", 0.0) or 0.0) > 3600.0:
                busy = int(snap.get("busy_minutes") or 0)
                if self.mood is not None:
                    # emotions 里 companion 的缘由是"陪他敲了 {detail} 键盘"
                    self.mood.push("companion", detail="%d 分钟" % busy, now=now)
                self._comp_said = now
        except Exception as exc:                  # noqa: BLE001
            L.log("陪伴读数失败: %r" % (exc,))

    def v27_note(self):
        """on_tick 每 10 帧调一次(RXH@2026 v27): 提醒 / 小结 / 连击里程碑。

        三段各自 try: 提醒炸了不影响小结, 小结炸了不影响里程碑。
        这一段只在主线程跑, 碰的又全是模块内存, 不需要 _v17_lock。
        """
        now = time.time()
        rm = getattr(self, "reminders", None)
        if rm is not None:
            try:
                for ev in life.merge(rm.tick(now) or []):
                    if not isinstance(ev, dict):
                        continue
                    kind = str(ev.get("kind") or "")     # RXH@2026 v30
                    if not self.talk_allow("remind:" + kind):
                        try:                             # 被咽回: 推后一点, 别吞掉提醒
                            if not life.quiet(self):
                                for part in ev["kinds"]:
                                    rm.snooze(part, 2, now=now)
                        except Exception:                # noqa: BLE001
                            pass
                        continue
                    txt = str(ev.get("text") or "").strip()
                    if txt:
                        self.say(txt, 8.0)
                        self.sound(str(ev.get("sound") or "pet"))
                        self.recap_note("reminds", len(ev["kinds"]))
                        if "focus" in ev["kinds"]:              # RXH@2026 v30: 番茄钟计入小结
                            self.recap_note("focus_rounds", 1)
                            rs = getattr(self, "raiser", None)   # RXH@2026 v31: 一轮专注给乖点
                            if rs is not None:
                                try:
                                    rs.note_focus(now)
                                except Exception as exc:
                                    L.report_fault("pet.v27_note", exc)
                        self.talk_note()
                        self.dirty = True
            except Exception as exc:              # noqa: BLE001
                L.log("提醒没走成: %r" % (exc,))
        rc = getattr(self, "recap", None)
        if rc is not None:
            try:
                rc.sample(now)                    # 走 provider(sample 取当日最大), 别再 add 重复累加(RXH@2026 v27)
                # RXH@2026 v30: 闸门过了才真调用 —— 提前调用会把当天 done_today 废掉
                if self.talk_allow("recap"):
                    txt = str(rc.say(now) or "").strip()
                    if txt:
                        self.talk_note()
                else:
                    txt = ""
                if txt:
                    self.say(txt, 12.0)
                    self.sound("pet")
                    self.dirty = True
            except Exception as exc:              # noqa: BLE001
                L.log("小结没走成: %r" % (exc,))
        r = getattr(self, "raiser", None)
        if r is not None:
            try:
                ms = r.milestone(now)
            except Exception:                     # noqa: BLE001
                ms = None
            # RXH@2026 v30: 里程碑也要过预算闸门, 但里程碑由 raiser 自己记日, 不重复刷
            if isinstance(ms, dict) and str(ms.get("text") or "").strip() \
                    and self.talk_allow("milestone"):
                self.say(str(ms["text"]).strip(), 9.0)
                self.sound(str(ms.get("sound") or "pet"))
                self.talk_note()
                self.dirty = True

        # ---- RXH@2026 v31: 早安简报(一天一次, 天气走缓存, 不每帧读盘) ----
        bf = getattr(self, "brief", None)
        if bf is not None:
            try:
                wline = ""
                if bf.enabled():
                    if now - self._brief_w_at > 1800.0:
                        self._brief_w_at = now
                        self._brief_w = self._pokeai_weather()
                    wline = self._brief_w
                txt = str(bf.tick(now, weather_line=wline,
                                   focus_target=int(self._v31_focus_today())) or "").strip()
                if txt and self.talk_allow("brief"):
                    self.say(txt, 10.0)
                    self.sound("hello")
                    self.talk_note()
                    self.dirty = True
            except Exception as exc:              # noqa: BLE001
                L.log("简报没走成: %r" % (exc,))
        # ---- RXH@2026 v31: 正在播放(事件由后台线程积压, 这里只取走) ----
        mu = getattr(self, "music", None)
        if mu is not None:
            try:
                for ev in (mu.drain() or []):
                    kind = str(ev.get("kind") or "")
                    who = "%s - %s" % (ev.get("artist") or "?", ev.get("title") or "?")
                    if kind == "stopped":
                        line = "歌停了, %s 就放到这儿。" % who
                    elif kind == "same":
                        continue
                    else:
                        line = "你在放 %s。" % who
                    if self.talk_allow("music:" + kind):
                        self.say(line, 7.0)
                        self.talk_note()
                        self.dirty = True
            except Exception as exc:              # noqa: BLE001
                L.log("音乐感知没走成: %r" % (exc,))
        # ---- RXH@2026 v31: 成就册 + 纪念日(六十秒查一次, 命中才说) ----
        ft = getattr(self, "feats", None)
        if ft is not None and now - self._feats_at >= 60.0:
            self._feats_at = now
            try:
                hits = ft.check(self._v31_reads()) or []
                for line in hits:
                    line = str(line or "").strip()
                    if line and self.talk_allow("feats"):
                        self.say(line, 9.0)
                        self.sound("pet")
                        self.talk_note()
                        self.dirty = True
            except Exception as exc:              # noqa: BLE001
                L.log("成就册没走成: %r" % (exc,))

    def reminder_ipc(self, body: str) -> str:
        """IPC REMIND 的门面(RXH@2026 v27): 实现住在 petevents.reminder_ipc。"""
        return petevents.reminder_ipc(self, body)

    def recap_ipc(self, body: str) -> str:
        """IPC RECAP 的门面(RXH@2026 v27)。"""
        return petevents.recap_ipc(self, body)

    # -------------------------------------------------- RXH@2026 v30: 门面
    def talk_allow(self, kind: str = "") -> bool:
        """问一句"这句话现在适合说吗"。闸门没起来就一律放行, 绝不因噎废食。"""
        if life.blocked(self, kind):
            return False
        if time.time() < getattr(self, "_pass_until", 0.0):
            return True                 # RXH@2026 v31: 商店买了"随便说", 预算暂时让路
        tb = getattr(self, "talk", None)
        if tb is None:
            return True
        try:
            return bool(tb.allow(kind))
        except Exception:                          # noqa: BLE001
            return True

    def talk_note(self):
        """真的说出口了才记账; 没说就不占额度。"""
        tb = getattr(self, "talk", None)
        if tb is None:
            return
        try:
            tb.note()
        except Exception as exc:
            L.report_fault("pet.talk_note", exc)

    def tone_layers(self) -> str:
        """喂给聊天的语气底色: 心情在前, 养成在后(raising 只说语气, 一个数字都不报)。"""
        bits = []
        cue=life.stage.tone(self)
        if cue:
            bits.append(cue)
        for fn in (getattr(self.mood, "tone_block", None) if self.mood else None,
                   getattr(self.raiser, "tone_block", None) if getattr(self, "raiser", None) else None):
            if fn is None:
                continue
            try:
                txt = str(fn() or "").strip()
            except Exception:                     # noqa: BLE001
                txt = ""
            if txt:
                bits.append(txt)
        return "\n\n".join(bits)

    def configure_v26(self):
        """把当前 cfg 分发给 v26 活物层: adopt_cfg / 热加载都收口到这儿。"""
        r = getattr(self, "raiser", None)
        if r is not None:
            try:
                r.configure(self.cfg)             # raising 自己存副本, 这里交一份新的
            except Exception as exc:              # noqa: BLE001
                L.log("养成配置应用失败: %r" % (exc,))
        c = getattr(self, "comp", None)
        if c is not None:
            try:                                  # 运行时开关: 重新打开今天的账从头
                c.set_enabled(bool(self.cfg.get("companion_mode", False)))
                self._comp_last = ""
            except Exception as exc:              # noqa: BLE001
                L.log("陪伴开关应用失败: %r" % (exc,))
        p = getattr(self, "personas", None)
        if p is not None:
            try:
                p.set_cfg(self.cfg)               # personas 存引用; 换了目录要重认
            except Exception as exc:              # noqa: BLE001
                L.log("人设包配置应用失败: %r" % (exc,))
            want = str(self.cfg.get("persona", "") or "").strip()
            if self._persona != want:             # settings.json 被手改 / 面板回填
                self._persona = want
                self._apply_persona_system()
        s = getattr(self, "sfx", None)
        if s is not None:
            try:
                s.cfg = self.cfg                  # 音效层吃的是引用; 整份换新时补一刀
            except Exception as exc:
                L.report_fault("pet.configure_v26", exc)
        self._refresh_chat_tone()
        self.configure_v27()

    def configure_v27(self):
        """把当前 cfg 分发给 v27 三个模块(RXH@2026 v27): 面板改完立刻生效。"""
        rm = getattr(self, "reminders", None)
        if rm is not None:
            try:
                rm.configure(self.cfg)
            except Exception as exc:              # noqa: BLE001
                L.log("提醒配置应用失败: %r" % (exc,))
        rc = getattr(self, "recap", None)
        if rc is not None:
            try:
                rc.configure(self.cfg)
                rc.set_providers(self.recap_providers())
            except Exception as exc:              # noqa: BLE001
                L.log("小结配置应用失败: %r" % (exc,))
        tb = getattr(self, "talk", None)      # RXH@2026 v30
        if tb is not None:
            try:
                tb.configure(self.cfg)
            except Exception as exc:           # noqa: BLE001
                L.log("说话预算配置应用失败: %r" % (exc,))
        # ---- RXH@2026 v31: 三个新层同样吃热改 ----
        for attr, why in (("brief", "简报"), ("music", "音乐感知"), ("feats", "成就册")):
            obj = getattr(self, attr, None)
            if obj is None:
                continue
            try:
                obj.configure(self.cfg)
            except Exception as exc:           # noqa: BLE001
                L.log("%s配置应用失败: %r" % (why, exc))
        mu = getattr(self, "music", None)      # 面板刚打开"正在播放": 顺手起线程
        if mu is not None:
            try:
                if mu.enabled():
                    mu.start()
            except Exception:                  # noqa: BLE001
                pass

    def mood_name(self) -> str:
        """当前心情键(calm/blithe/...), 给心情闸门用; 拿不到就算平静。"""
        m = getattr(self, "mood", None)
        if m is None:
            return "calm"
        try:
            return str((m.state() or {}).get("mood") or "calm")
        except Exception:                         # noqa: BLE001
            return "calm"

    def _refresh_chat_tone(self):
        """底色/人设换了不必等下次开窗: 当场把 provider 与 system 重新挂一遍。"""
        if self.chat is None:
            return
        try:
            self.chat.configure(self.cfg)
            self._apply_persona_system()
            self.chat.mood_provider = self.tone_layers
        except Exception as exc:                  # noqa: BLE001
            L.log("对话接线刷新失败: %r" % (exc,))

    # ------------------------------------------------------- settings.json 热加载
    @staticmethod
    def _stamp() -> float:
        try:
            return L.SETTINGS_PATH.stat().st_mtime_ns
        except OSError:
            return 0.0

    def adopt_cfg(self, new, old=None):
        """把一份配置分发给所有人: 尺寸/皮肤变了重算立绘, 搭话/对话/心情当场生效。

        外部改 settings.json(热加载)和面板里改一项设置都收口到这里,
        免得各处各写一遍、写漏一项就得重启才生效。
        """
        old = self.cfg if old is None else old
        resized = (int(new.get("pet_height", 340)) != int(old.get("pet_height", 340))
                   or str(new.get("asset", "pet.png")) != str(old.get("asset", "pet.png")))
        # RXH@2026 v25: 对话窗口大小热生效 —— 前后乘数不一样才排重开,
        # 面板拖别的滑杆(每帧都在 adopt_cfg)完全不会去动输入条。
        try:
            if self._chat_scale_f(old) != self._chat_scale_f(new):
                self._chat_rescale_at = time.time() + 0.5
        except Exception as exc:  # noqa: BLE001
            L.log("对话缩放比对失败: %r" % (exc,))
        self.cfg = new
        life.daily.tick(self)
        life.work.tick(self)
        if resized:
            self.src = _load_sprite(L.ASSET_DIR, new)            # RXH@2026: 换肤缺图自动兜底
            self._resize_char()
        if self.pro is not None:                # 搭话的节流/开关当场生效, 不用重启
            try:
                self.pro.configure(self.cfg)
            except Exception as exc:  # noqa: BLE001
                L.log("搭话配置应用失败: %r" % (exc,))
        if self.chat is not None:               # 学习/记忆/接口配置不等下条消息
            try:
                self.chat.configure(self.cfg)
            except Exception as exc:  # noqa: BLE001
                L.log("对话配置应用失败: %r" % (exc,))
        if self.mood is not None:               # 敏感度/喜怒哀乐开关当场生效
            try:
                was = bool(self.mood.enabled)
                self.mood.configure(self.cfg)
                if not was and self.mood.enabled:
                    self.mood.load()            # 刚打开 -> 把存着的心气接回来
            except Exception as exc:  # noqa: BLE001
                L.log("心情配置应用失败: %r" % (exc,))
        # RXH@2026 v26: 音效/养成/陪伴/人设包跟着这份新配置走
        try:
            self.configure_v26()
        except Exception as exc:  # noqa: BLE001
            L.log("v26 配置应用失败: %r" % (exc,))
        self.dirty = True

    def commit_cfg(self, changes):
        """改设置的唯一出口: 写进 cfg -> 落盘 settings.json -> 各引擎生效。

        值没变就一个字都不动(不写盘、也不惊动她), 面板拖滑块时尤其要紧。
        """
        touched = dict((k, v) for k, v in dict(changes).items() if self.cfg.get(k) != v)
        if not touched:
            return False
        old = dict(self.cfg)
        candidate=dict(old,**touched)
        if L.save_settings(candidate) is False:
            self._panel_sig=""
            self.say("设置未保存，已保留原值。请检查目录权限和可用空间。",6)
            return False
        self.cfg.update(touched)
        self._cfg_stamp = self._stamp()         # 自己刚写的, 别再让热加载跑一遍
        self.adopt_cfg(self.cfg, old)
        return True

    def maybe_reload_cfg(self):
        """外部改过 settings.json 就自动吸收, 不用重启桌宠。"""
        stamp = self._stamp()
        if stamp == self._cfg_stamp:
            return
        self._cfg_stamp = stamp
        try:
            new = L.load_settings()
        except Exception as exc:  # noqa: BLE001
            L.log("热加载设置失败: %r" % (exc,))
            return
        if isinstance(new, dict):
            self.adopt_cfg(new)

    # --------------------------------------------------------------- 数据轮询
    def start_worker(self):
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while not self.stop_evt.is_set():
            try:
                rep = ccusage.read_usage(
                    self.cfg.get("db_path") or ccusage.DEFAULT_DB_PATH,
                    hours=24, app_type=self.cfg.get("app_type", "all"))
                self.on_report(rep)
            except Exception as exc:  # noqa: BLE001
                L.log("轮询失败: %r" % (exc,))
            # 见闻在网络线程里抓: 主线程(画面对话)一次都不许碰网络
            if digest is not None and bool(self.cfg.get("digest_enabled", True)):
                try:
                    dp = self.digest_path()
                    if self.digest_evt.is_set() or (time.monotonic() >= getattr(self,"_news_after",0)
                                                     and digest.needs_refresh(dp,self.cfg)):
                        force = self.digest_evt.is_set()
                        self.digest_evt.clear()
                        wrote, n_un, meta = digest.refresh(dp, self.cfg, force=force)
                        life.next_retry(self, wrote)
                        self._digest_seen = digest.stat(dp)
                        L.log("抓见闻: 写入=%s 未讲%d %s" % (wrote, n_un, meta or ""))
                except Exception as exc:  # noqa: BLE001
                    self.digest_evt.clear()
                    life.next_retry(self, False)
                    L.log("抓见闻失败: %r" % (exc,))
            interval = max(5, int(self.cfg.get("refresh_seconds", 20)))
            self.refresh_evt.wait(interval)
            self.refresh_evt.clear()

    def on_report(self, rep):
        if rep.ok:
            total = rep.total_tokens
            if self.prev_total is not None and total > self.prev_total:
                delta = total - self.prev_total
                if delta >= 100:
                    n, u = split_compact(delta)
                    self.floats.append(("+%s%s" % (n, u), time.time()))
                    self.floats = self.floats[-3:]
            self.prev_total = total
        self.report = rep
        self.dirty = True

    # ------------------------------------------------------------------ 台词
    def say(self, text: str, dur: float = 5.0):
        self.phrase = text
        self.phrase_until = time.time() + dur
        self.next_phrase_at = time.time() + random.uniform(28, 55)
        self.dirty = True

    def maybe_chatter(self):
        now = time.time()
        if now < self.next_phrase_at:
            return
        # 为生活提醒留出额度，且不在每次刷新时反复询问限额。
        self.next_phrase_at = now + 45
        if not self.cfg.get("phrases",True) or now < self.phrase_until or not self.talk_allow("idle"):
            return
        # 正在对话时别插科打诨, 不然随机台词会把千小姐的回复顶掉
        if self.chat_open or (self.chat is not None and self.chat.is_busy()):
            return
        rep = self.report
        if rep is None:
            self.say("正在读取用量…", 4)
            return
        if not rep.ok or rep.total_tokens == 0:
            pool = self._pool("empty", PHRASES_EMPTY)      # RXH@2026 v26: 人设包可覆盖
        else:
            recent = sum(rep.hourly[-3:]) if len(rep.hourly) >= 3 else 0
            pool = self._pool("heavy", PHRASES_HEAVY) if recent > 3_000_000 \
                else self._pool("idle", PHRASES_IDLE)
        line = life.daily.line(self) or random.choice(pool)
        try:                                  # 随口那句也带她此刻的腔调
            if self.mood is not None:
                line = self.mood.flavor(line)
        except Exception:  # noqa: BLE001
            pass
        self.say(line)
        self.talk_note()
        self.next_phrase_at = now + random.uniform(*((240,420) if life.mode(self)=="play" else (1200,1800)))

    def _show_conflict(self):
        conflicts = []
        for label, attr, key in (("对话","hotkey","chat_hotkey"),("明细","detail_hotkey","detail_hotkey"),
                                 ("隐身","hide_hotkey","hide_hotkey")):
            got = getattr(self,attr,"").upper()
            want = str(self.cfg.get(key,"")).upper()
            if want and got!=want:
                conflicts.append(label+"改用 "+got if got else label+"热键不可用")
        if conflicts and self.chat and not life.blocked(self,"hotkeys"):
            self.say("原热键不可用，"+"，".join(conflicts),8)
            return True
        return False

    # ------------------------------------------------------------- 对话补丁
    def _bind_hotkey(self):
        """绑两组全局热键: 对话输入条 + 对话明细开关。返回对话热键有没有绑上。"""
        if self.chat is None:
            return False
        self.hotkey = self._bind_keys(
            [self.cfg.get("chat_hotkey")]
            + list(self.cfg.get("chat_hotkey_fallbacks") or []),
            HOTKEY_CHAT, "对话热键",
            "只能用右键菜单或 千小姐桌宠.exe --chat 唤起对话")
        self.detail_hotkey = self._bind_keys(
            [self.cfg.get("detail_hotkey")]
            + list(self.cfg.get("detail_hotkey_fallbacks") or []),
            HOTKEY_DETAIL, "明细热键", "只能用右键菜单开关对话明细")
        # RXH@2026 v31: 第三路热键 —— 一键隐身/现身
        self.hide_hotkey = self._bind_keys(
            [self.cfg.get("hide_hotkey")]
            + list(self.cfg.get("hide_hotkey_fallbacks") or []),
            HOTKEY_HIDE, "隐身热键", "只能用右键菜单隐藏")
        return bool(self.hotkey)

    def _bind_keys(self, specs, hot_id: int, label: str, last_resort: str) -> str:
        """依次试一组候选热键, 返回真正绑上的那个(空串 = 一个都没绑上)。

        重绑之前一定要先把手里那份注销掉: RegisterHotKey 对同一个 hwnd + 同一个 id
        再注册是直接失败的, 少了这一步, 面板里改过热键就再也绑不上(只会一路退到候选键
        全失败)。配置里那个被别的程序占了就依次试候选, 并在日志里说清。
        """
        cands = []
        for spec in specs:
            s = str(spec or "").strip()
            if s and s not in cands:
                cands.append(s)
        self.win.unregister_hotkey(hot_id)
        for spec in cands:
            if self.win.register_hotkey(spec, hot_id):
                if spec != cands[0]:
                    L.log("%s %s 被占用, 已改用 %s" % (label, cands[0], spec))
                else:
                    L.log("%s -> %s" % (label, spec))
                return spec
            L.log("热键 %s 注册失败(多半被别的程序占了), 试下一个" % spec)
        if cands:
            L.log("没有可用的%s: %s" % (label, last_resort))
        return ""

    def _chat_scale_f(self, cfg=None):
        """chat_ui_scale 乘数(未乘 DPI): 钳 0.5~1.5, 坏值当默认档, 永不抛。

        RXH@2026 v25: 从 _chat_scale 里拆出来的纯函数 —— adopt_cfg 拿它
        比对改前/改后两个字典, 乘数真变了才排重开, 免得每帧白折腾窗口。
        """
        cfg = self.cfg if cfg is None else cfg
        # RXH@2026 v27 收尾: 兜底值以前硬写 1.0, 而 DEFAULTS 早就降到 0.8 —— 一旦
        # 配置缺键就会退回"大对话框"。现在兜底跟着 DEFAULTS 走, 单一真源, 不再漂移。
        try:
            dflt = float(getattr(L, "DEFAULTS", {}).get("chat_ui_scale") or 0.8)
        except Exception:                         # noqa: BLE001
            dflt = 0.8
        try:
            f = float(cfg.get("chat_ui_scale", dflt))
        except (TypeError, ValueError):
            f = dflt
        if not (0.5 <= f <= 1.5):
            f = min(1.5, max(0.5, f))
        return f

    def _chat_scale(self):
        """输入条/对话挂件的实际缩放 = 系统 DPI 缩放 x chat_ui_scale。

        RXH@2026 v24: 给对话框装上瘦身旋钮, 钳制在 0.5~1.5,
        坏值一律当默认档(DEFAULTS.chat_ui_scale)处理, 绝不让配置把界面带崩。
        RXH@2026 v25: 乘数改完当场生效 —— pump_chat 里 pump_chat_ui 到点重开。
        """
        return self.scale * self._chat_scale_f()

    def _ensure_bar(self):
        """输入条第一次用到才起 tkinter, 不聊天就不多占一个线程。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._ensure_bar, 这里只留薄委托。
        return petrender._ensure_bar(self)

    def _bar_visibility(self, flag):
        """Tk 线程的回调: 只置标志位, 重画交给 on_tick。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._bar_visibility, 这里只留薄委托。
        return petrender._bar_visibility(self, flag)

    def _bar_anchor(self):
        """输入条贴在立绘脚下, 按立绘中线居中; 气泡把画布撑宽时条子也不跟着跑。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._bar_anchor, 这里只留薄委托。
        return petrender._bar_anchor(self)

    def _chat_hint(self):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._chat_hint, 这里只留薄委托。
        return petrender._chat_hint(self)

    def pump_chat_ui(self):
        """RXH@2026 v25: chat_ui_scale 改了就把输入条/复盘窗按新缩放重开一次。

        adopt_cfg 只负责"排班"(_chat_rescale_at = now+0.5s 防抖), 这里到点执行:
        记着输入条开没开 -> 两个 Tk 窗都 close 置 None -> 原来开着就重走
        _ensure_bar+show 落回贴脚锚点。一次排班只折腾一遍, 绝不每帧拖窗。
        气泡和设置面板不吃这个缩放(前者贴立绘, 后者 v25 拍板维持 DPI)。
        """
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.pump_chat_ui, 这里只留薄委托。
        return petrender.pump_chat_ui(self)

    # ------------------------------------------------------------ 对话日志/记忆
    def log_path(self):
        """桌宠本体所在文件夹里的对话日志 TXT(她的记忆本体)。"""
        if chatlog is None:
            return L.APP_DIR / "千小姐对话日志.txt"
        return chatlog.path_for(L.APP_DIR, self.cfg)

    def _prime_from_memory(self):
        """启动时把记忆里最后那句当作"已经说过了", 免得旧回复又冒一次气泡。"""
        if self.chat is None:
            return
        try:
            rows = (self.chat.snapshot().get("rows") or [])
        except Exception:  # noqa: BLE001
            return
        if rows:
            self._chat_at = float(rows[-1][2] or 0.0)
            if rows[-1][0] == "assistant":
                self._last_reply_ts = float(rows[-1][2] or 0.0)

    def poll_log(self):
        """用户用记事本直接改了 TXT(删几句 = 忘掉, 加几句 = 记住) -> 热同步记忆。"""
        if self.chat is None:
            return
        try:
            if not self.chat.maybe_reload_log():
                return
        except Exception as exc:  # noqa: BLE001
            L.log("对话日志热加载失败: %r" % (exc,))
            return
        n = self.chat.memory_count()
        L.log("对话记忆已同步: %d 条 (%s)" % (n, self.log_path().name))
        if not life.blocked(self,"memory"):
            self.say("记忆同步好了: %d 句对话" % n if n else "记忆清空了", 4.0)
        self.dirty = True

    def open_chat_log(self):
        """右键菜单: 用默认编辑器打开那个 TXT, 让用户能直接看到/删掉她的记忆。"""
        p = self.log_path()
        try:
            if chatlog is not None:
                chatlog.ensure(p, self.cfg.get("name", "千小姐"))
            import os
            os.startfile(str(p))
            L.log("打开对话日志: %s" % p)
        except Exception as exc:  # noqa: BLE001
            L.log("打开对话日志失败: %r" % (exc,))
            self.say("打不开对话日志: %r" % (exc,), 6)

    # ------------------------------------------------------------ 学习档案
    def learn_path(self):
        """桌宠本体所在文件夹里的学习档案 TXT(她学着看你的那本笔记)。"""
        if learn is None:
            return L.APP_DIR / "千小姐学习档案.txt"
        return learn.path_for(L.APP_DIR, self.cfg)

    def poll_learn(self):
        """约 1 秒一轮: 档案被手改/被她学完 -> 同步 + 播报一句。"""
        if self.chat is None or learn is None:
            return
        if not self._learn_kick:
            self._learn_kick = True
            try:                        # 档案是空的 -> 先把日志里攒的话学一遍
                if self.chat.maybe_auto_learn():
                    L.log("开机补学: 档案还空着, 先认识一下你")
            except Exception as exc:  # noqa: BLE001
                L.log("开机补学失败: %r" % (exc,))
        try:
            touched = self.chat.profile_refresh()
            snap = self.chat.learn_snapshot()
        except Exception as exc:  # noqa: BLE001
            L.log("学习状态轮询失败: %r" % (exc,))
            return
        if touched:
            L.log("学习档案被手改过, 已重新认识你: %s" % self.learn_path().name)
            if not life.blocked(self,"memory"):
                self.say("我照你改的档案重新认识你了", 4.0)
            self.dirty = True
        rev = int(snap.get("rev") or 0)
        if not self._learn_init:
            self._learn_init = True
            self._learn_rev = rev
            return
        if rev == self._learn_rev:
            return
        self._learn_rev = rev
        state = snap.get("state")
        pending = int(snap.get("pending") or 0)
        if state == chat.STATE_THINKING:
            _rt = " (实时)" if bool(self.cfg.get("learn_realtime_enabled", True)) else ""
            L.log("开始学习%s: 手上攒了 %d 句新对话" % (_rt, pending))   # RXH@2026: 实时学习状态行/播报
            return
        busy = self.chat.state == chat.STATE_THINKING or life.blocked(self,"learning")
        if state == chat.STATE_ERROR:
            L.log("学习失败: %s" % snap.get("error"))
            if not busy:
                self.say("没学成: %s" % str(snap.get("error") or "")[:40], 7.0)
            return
        head = ""
        try:
            head = learn.preview(self.learn_path(), 1)
        except Exception:  # noqa: BLE001
            head = ""
        L.log("学习完成: 档案 %d 字 (这一轮攒了 %d 句)"
              % (len(snap.get("machine") or ""), pending))
        if not busy:
            self.say(("摸清你了: " + head) if head else "又摸清了你一点", 8.0)
        self.dirty = True

    # 主动搭话（她自己开口）。
    def digest_path(self):
        """桌宠本体文件夹里的见闻 TXT(她抓到但还没讲出口的那些事)。"""
        if digest is None:
            return L.APP_DIR / "千小姐见闻.txt"
        return digest.path_for(L.APP_DIR, self.cfg)

    def digest_read(self) -> dict:
        if digest is None:
            return {"machine": [], "user": []}
        try:
            return digest.read_items(self.digest_path())
        except Exception as exc:  # noqa: BLE001
            L.log("读见闻失败: %r" % (exc,))
            return {"machine": [], "user": []}

    def mood_path(self):
        """桌宠本体文件夹里的心情存档(第四个文件, 删掉 = 重新做个人)。"""
        if emo_mod is None:
            return L.APP_DIR / "千小姐心情.json"
        return emo_mod.path_for(L.APP_DIR, self.cfg)

    # ---------------------------------------------------------- 心情补丁
    # 下面每一个都必须在"心情没装好/被关掉"时安静地退化成 v12 的行为。
    def mood_guide_tail(self) -> str:
        """挂在搭话内心提示后面的心情段(只进提示, 绝不写进对话日志)。"""
        if self.mood is None:
            return ""
        try:
            return self.mood.guide_block()
        except Exception as exc:  # noqa: BLE001
            L.log("读心情失败: %r" % (exc,))
            return ""

    def mood_sense(self, ev: dict) -> None:
        """她感觉到的动静同时是心情的来源: 拔电/盘满/他回来了…"""
        if self.mood is None or emo_mod is None:
            return
        kind = str(ev.get("kind") or "")
        if kind not in emo_mod.SENSE_KEYS:
            return
        try:
            self.mood.push(kind, detail=str(ev.get("detail") or "")[:40])
        except Exception as exc:  # noqa: BLE001
            L.log("心情事件失败(%s): %r" % (kind, exc))

    def mood_news(self, topic: dict) -> None:
        """见闻里那条事本身是好是沉, 也先搅她一下, 再影响要出口的这句。"""
        if self.mood is None or not topic:
            return
        try:
            self.mood.news_flavor(str(topic.get("title") or ""))
        except Exception as exc:
            L.report_fault("pet.mood_news", exc)

    def mood_user_spoke(self, text: str = "") -> None:
        """他开口了: 可能是接她刚才那句, 也可能本身就是她心情的来源。"""
        if self.mood is None or emo_mod is None:
            return
        now = time.time()
        try:
            if self._pro_await and now - self._pro_await < 900.0:
                self.mood.push("reply_to_me", now=now)   # 他接她了 -> 高兴
            else:
                self.mood.push("user_ask", now=now)
            self._pro_await = 0.0
            for kind, detail in emo_mod.sentiment(text or ""):
                self.mood.push(kind, detail=detail, now=now)
        except Exception as exc:  # noqa: BLE001
            L.log("语气判定失败: %r" % (exc,))

    def mood_scale(self) -> float:
        """这股心情下的下一句间隔倍率。"""
        if self.mood is None:
            return 1.0
        try:
            return self.mood.gap_scale()
        except Exception:  # noqa: BLE001
            return 1.0

    def mood_bias(self) -> dict:
        """这股心情对选题的偏好(喂给 proactive 的候选加分)。"""
        if self.mood is None:
            return {}
        try:
            return self.mood.topic_bias()
        except Exception:  # noqa: BLE001
            return {}

    def mood_check_in(self) -> dict | None:
        """手上没事可说, 可这会儿她特别想理他(委屈/心疼/欢喜) -> 随口搭一句。"""
        if self.mood is None:
            return None
        bias = self.mood_bias()
        try:
            want = float(bias.get("check_in") or 0.0)
        except (TypeError, ValueError):
            return None
        if want < 4.0:
            return None
        return {"kind": "check_in", "source": "senses", "label": "随口一句",
                "material": "手上没什么新鲜事, 可你这会儿就是想凑过去跟他搭一句",
                "fallback": "在忙吗? 我在这儿陪你", "weight": 3,
                "key": "", "title": ""}

    def mood_reason_line(self) -> str:
        """菜单点"心情"时念的一句: 现在什么心情 + 为什么(状态行太长装不下)。"""
        if self.mood is None:
            return _EMO_WHY or "心情模块没起来"
        try:
            st = self.mood.state()
            why = " · ".join(st["causes"][-2:]) or "没什么来由"
            return "%s — %s" % (st["label"], why)
        except Exception as exc:  # noqa: BLE001
            return "心情读不出来: %r" % (exc,)

    def mood_tick(self, now: float) -> None:
        """每秒: 心情自己往前流; 每 10 秒再看时段/冷落这些"没事件也在动"的心气。"""
        if self.mood is None:
            return
        try:
            self.mood.tick(now)
        except Exception as exc:  # noqa: BLE001
            L.log("心情心跳失败: %r" % (exc,))
            return
        # 她搭完那句没人接 -> 十分钟开始憋委屈(冷落是委屈最主要的来源)
        if self._pro_await and now - self._pro_await > 600.0:
            self._pro_await = 0.0
            try:
                self.mood.push("ignored", now=now)
            except Exception as exc:  # noqa: BLE001
                L.log("冷落记账失败: %r" % (exc,))
        if self._pro_beats % 10 != 0:
            return
        try:
            lt = time.localtime(now)
            if lt.tm_hour != self._hour_stamp:
                self._hour_stamp = lt.tm_hour
                if 5 <= lt.tm_hour < 11:
                    self.mood.push("morning_new", now=now)
                elif lt.tm_hour >= 22 or lt.tm_hour < 5:
                    self.mood.push("night_deep", now=now)
                if lt.tm_hour < 5:
                    self.mood.push("him_staying_up", now=now,
                                   detail="凌晨 %d 点" % lt.tm_hour)
            if lt.tm_mday != self._day_stamp:
                self._day_stamp = lt.tm_mday
                self.mood.push("new_day", now=now)
            base = float(getattr(self.mood, "last_user_at", 0.0) or 0.0)
            if not base:
                base = self._mood_boot
            sil = now - base
            st = self.mood.state(now)
            if sil >= 5400.0 and st["mood"] not in ("grievance", "melancholy",
                                                   "sulky", "uneasy"):
                # 已经憋出情绪了就别再添一把, 委屈该由时间慢慢退
                self.mood.push("long_silence", now=now,
                               detail=emo_mod._fmt_min(sil))
        except Exception as exc:  # noqa: BLE001
            L.log("时段心情失败: %r" % (exc,))

    def _pro_ctx(self, snap: dict, now: float) -> dict:
        """闸门要看的现场: 她正忙着没、他全屏没、是不是刚聊完。"""
        snap = snap or {}
        return {"now": now,
                "chat_open": self.chat_open,
                "busy": (self.chat is not None and self.chat.is_busy())
                        or bool(snap.get("active")),
                "dragging": self.dragging,
                "menu": self._menu_open,
                "visible": bool(self.win.visible) and not self.manual_hidden,
                "fullscreen": bool((self._sense_prev or {}).get("fullscreen")),
                "last_reply_at": self._last_reply_ts,
                "last_user_at": self._chat_at,
                "mood_bias": self.mood_bias()}

    def _pro_plan(self, events):
        """把"感觉到的变化"和"见闻"放一起, 挑一件此刻最值得说的。"""
        data = self.digest_read()
        news = []
        if bool(self.cfg.get("digest_enabled", True)):
            news = [it for it in (data.get("machine") or []) if not it.get("spoken")]
        return self.pro.plan(list(events), news, data.get("user") or [],
                             self._pro_ctx({}, time.time()))

    def pump_proactive_reply(self) -> bool:
        """收上一句搭话的结果: rev 变了才处理一次, 处理完只认下一次。

        每帧都试(on_tick 里挂在 pump_v17 之后), 所以她那句现编的话一落地就进气泡,
        不用再等搭话节拍的那一秒。"戳一戳"和"她自己看到点事想搭一句"用的是同一张嘴
        (chat.proactive), 收货口自然也只有这一个。返回 True = 这轮刚收了货,
        poll_proactive 就别再往下挑话题了。
        """
        if self.chat is None:
            return False
        try:
            snap = self.chat.proactive_snapshot()
        except Exception as exc:  # noqa: BLE001
            L.log("搭话状态轮询失败: %r" % (exc,))
            return True
        self._pro_snap = snap
        rev = int(snap.get("rev") or 0)
        if not self._pro_init:
            self._pro_init = True
            self._pro_rev = rev
            return False
        if rev == self._pro_rev:
            return False
        self._pro_rev = rev
        if snap.get("active") or snap.get("state") == chat.STATE_THINKING:
            return False        # 这次 rev 动只是"她开始想了", 别急着当结果收
        self._pro_land(snap)
        return True

    def poll_proactive(self):
        """约 1 秒一轮: 感觉周围 -> 收上一句 -> 到点了挑一件事开口。"""
        if self.chat is None or self.pro is None or senses is None:
            return
        now = time.time()
        self._pro_beats += 1
        self.mood_tick(now)                       # 心情每秒自己往前流
        # 1) 每 4 秒感觉一次, 和上次比出"变了什么"(纯本地调用, 不发网络)
        if self._pro_beats % 4 == 0 or self._sense_prev is None:
            try:
                cur = senses.sample(codex_up=self.codex_up)
            except Exception as exc:  # noqa: BLE001
                L.log("感知失败: %r" % (exc,))
                cur = None
            if cur is not None:
                prev, self._sense_prev = self._sense_prev, cur
                if prev is not None:
                    try:
                        for ev in (senses.diff(prev, cur, self.cfg) or []):
                            self._sense_events.append(ev)
                            self.mood_sense(ev)   # 感觉到的事同时是心情来源
                            L.log("感觉到: %s %s" % (ev.get("kind"),
                                                     str(ev.get("detail") or "")[:40]))
                    except Exception as exc:  # noqa: BLE001
                        L.log("变化判定失败: %r" % (exc,))
        while self._sense_events and \
                now - float(self._sense_events[0].get("at") or 0.0) > 1500:
            self._sense_events.popleft()          # 半小时前的动静, 现在提就假了
        # 2) 见闻 TXT 被手改过 -> 默默换缓存: 改文件不算新闻, 不播报
        if digest is not None:
            try:
                st = digest.stat(self.digest_path())
            except Exception:  # noqa: BLE001
                st = None
            if st is not None and st != self._digest_seen:
                if self._digest_seen != (0, 0):
                    L.log("见闻已更新: %s" % digest.summary(self.digest_path()))
                self._digest_seen = st
        # 3) 上一句搭话有结果了(收货口只有一个, on_tick 每帧都在试)
        if self.pump_proactive_reply():
            return
        snap = getattr(self, "_pro_snap", None) or {}   # 替身对象也能走得下去
        # 4) 闸门没过就不必读文件选题(这一轮询每秒都跑, 得省着)
        if life.blocked(self, "pro"):
            return
        ok, why = self.pro.gates(self._pro_ctx(snap, now))
        if not ok:
            self.pro.note = why
            return
        topic = self._pro_plan(list(self._sense_events))
        if topic is None:
            topic = self.mood_check_in()      # 没事可说, 可她这会儿就是想理他
        if topic is None:
            self.pro.note_skipped("这会儿没攒到可说的事")
            return
        self.mood_news(topic)                 # 那条见闻本身也会搅她一下
        topic["guide"] = self.pro.guide(topic) + self.mood_guide_tail()
        if not self._speak_now(topic):
            return
        for ev in list(self._sense_events):
            if ev.get("kind") == topic.get("kind"):
                self._sense_events.remove(ev)      # 挑走的事别再排队
        L.log("想去搭话[%s]: %s" % (topic.get("kind"),
                                    str(topic.get("material") or "")[:60]))

    def _pro_land(self, snap: dict):
        """搭话落地: 模型给了话就念她的, 没给就用本地兜底句, 账都得记。"""
        topic, self._pro_topic = self._pro_topic, None
        if topic is not None and str(topic.get("sink") or "") == "pokeai":
            # 戳一戳那句不归搭话那套账（不进对话日志/成长/节拍）, 交回台词本自己记。
            self._pokeai_land(topic, snap)
            return
        text = str(snap.get("text") or "").strip()
        model_gave = bool(text)
        if not text:
            L.log("主动搭话没成: %s" % (snap.get("error") or "模型没给话"))
            text = str((topic or {}).get("fallback") or "").strip()
        if topic is None or not text:
            return
        if life.blocked(self, "pro"):
            self.pro.note_skipped("场景静默")
            return
        if digest is not None and topic.get("source") == "digest" and topic.get("key"):
            try:
                digest.mark_spoken(self.digest_path(), topic["key"])
                self._digest_seen = digest.stat(self.digest_path())
            except Exception as exc:  # noqa: BLE001
                L.log("见闻盖戳失败: %r" % (exc,))
        try:
            if self.mood is not None:
                self.mood.note_spoken()     # 她记着"我刚刚主动找过他了"
        except Exception:  # noqa: BLE001
            pass
        # 这股心情决定她下一句想等多久: 委屈/欢喜时勤一点, 犯困/闹脾气时疏一点
        self.pro.note_spoken(topic, gap_scale=self.mood_scale())
        if not (self.chat_open or self.chat.is_busy()):
            # RXH@2026 v30: 搭话也走同一道预算闸门, 被拦时 pro 的记账保留
            if not self.talk_allow("pro"):
                self.dirty = True
                L.log("主动搭话被预算咽回: %s" % (text[:40],))
                return
            if not model_gave and self.mood is not None:
                try:                        # 模型没给话: 兜底句也带她的腔调
                    text = self.mood.flavor(text)
                except Exception as exc:
                    L.report_fault("pet._pro_land", exc)
            self.say(text, max(6.0, min(14.0, 3.2 + 0.28 * len(text))))
            self._pro_await = time.time()   # 说出口了 -> 开始等他接不接这句
            self.talk_note()                  # RXH@2026 v30: 记一笔账
        self.dirty = True
        L.log("主动搭话[%s]: %s" % (topic.get("kind"), text[:70]))

    def _speak_now(self, topic: dict, busy: str = "", waiting: str = "") -> bool:
        """把她想说的这件事交给搭话引擎 —— 全项目只有这一处会开口问她。

        topic 是一张"条子"(见 chat.proactive 的四个开关): 平时由 proactive.py 备好,
        戳一戳那种由 pokeai.poke_topic 备好。busy/waiting 是两种口径的人话 ——
        节拍那一路闷声把这句还回去(别为一时腾不出嘴就吵他), 菜单和命令行那一路
        要说清"这会儿腾不出嘴"和"等等, 我想一句"。
        """
        if self.chat is None or not topic:
            return False
        if not self.chat.proactive(topic):
            if busy:
                self.say(busy, 5.0)
            if self.pro is not None:
                self.pro.note = "她正忙着, 这句先还回去"
            return False
        self._pro_topic = topic
        if waiting:
            self.say(waiting, 3.0)
        return True

    def pro_force(self) -> bool:
        """菜单/命令行: 不等随机时间了, 现在就想一句。返回有没有真发出去。"""
        if self.chat is None or self.pro is None or senses is None:
            self.say(_PRO_WHY or "主动搭话没装好", 6)
            return False
        try:
            evts = list(self._sense_events)
            try:                                # 现场再感觉一次, 免得手里是空事件
                cur = senses.sample(codex_up=self.codex_up)
                prev = self._sense_prev
                self._sense_prev = cur
                if prev is not None:
                    evts = (senses.diff(prev, cur, self.cfg) or []) + evts
            except Exception:  # noqa: BLE001
                pass
            topic = self._pro_plan(evts)
            if topic is None:                   # 没事也没见闻 -> 就随口关心他一句
                topic = {"kind": "check_in", "source": "senses", "label": "随口一句",
                         "material": "此刻没什么特别的事, 就随口和他搭一句"
                                     "(问候/关心/接住上次聊过的话题都行)",
                         "fallback": "在忙吗? 我在这儿陪你", "weight": 3,
                         "key": "", "title": ""}
            self.mood_news(topic)
            topic["guide"] = self.pro.guide(topic) + self.mood_guide_tail()
            if not self._speak_now(topic, busy="这会儿我腾不出嘴(在聊天 / 在想事)",
                                   waiting="等等, 我想一句…"):
                return False
            L.log("手动搭话[%s]: %s" % (topic.get("kind"),
                                        str(topic.get("material") or "")[:60]))
            return True
        except Exception as exc:  # noqa: BLE001
            L.log("手动搭话失败: %r" % (exc,))
            self.say("搭话失败: %r" % (exc,), 6)
            return False

    def open_digest(self):
        """右键菜单: 打开见闻 TXT, 用户可以自己加话题、删戳、整本删掉。"""
        p = self.digest_path()
        try:
            if digest is not None:
                digest.ensure(p)
            import os
            os.startfile(str(p))
            L.log("打开见闻: %s" % p)
        except Exception as exc:  # noqa: BLE001
            L.log("打开见闻失败: %r" % (exc,))
            self.say("打不开见闻: %r" % (exc,), 6)

    def reset_digest_spoken(self):
        """擦掉所有「讲过」戳: 她会把见闻当成没讲过, 重新挑着讲。"""
        if digest is None:
            self.say("见闻模块没装好", 5)
            return
        try:
            n = digest.clear_marks(self.digest_path())
            self._digest_seen = digest.stat(self.digest_path())
            self.say("见闻重新讲: 擦了 %d 个戳" % n, 5.0)
            L.log("见闻重讲: 擦掉 %d 个戳" % n)
        except Exception as exc:  # noqa: BLE001
            self.say("擦戳失败: %r" % (exc,), 6)

    def pro_status_line(self) -> str:
        """给 IPC 客户端读的搭话体检: 节流状态 + 引擎状态 + 见闻库存。"""
        if self.pro is None:
            return "NOPRO %s" % (_PRO_WHY or "proactive 模块没起来")
        parts = [self.pro.status_line()]
        parts.append(self.chat.proactive_status_line() if self.chat else "NOCHAT")
        parts.append(digest.summary(self.digest_path()) if digest else "NO_DIGEST")
        parts.append("感知=%s" % (senses.humanize(self._sense_prev) if self._sense_prev else "-"))
        parts.append("心情=%s" % (self.mood.label() if self.mood else "不可用"))
        return " | ".join(parts)

    # ---------------------------------------------------- 心情: 给菜单/命令行
    def mood_ipc_status(self) -> str:
        """IPC MOOD: 三个连续量 + 当前情绪 + 来由, 全一行。"""
        if self.mood is None:
            return "NOEMO %s" % (_EMO_WHY or "")
        return self.mood.status_line()

    def mood_ipc_set(self, body: str) -> str:
        """IPC SETMOOD <mood> [强度] [钉住秒数]: 把她钉成一种心情(验收用)。"""
        if self.mood is None:
            return "NOEMO %s" % (_EMO_WHY or "")
        bits = str(body or "").split()
        key = (bits[0] if bits else "").strip().lower()
        intensity = None
        if len(bits) > 1:
            try:
                intensity = float(bits[1])
            except ValueError:
                intensity = None
        pin = 1800.0
        if len(bits) > 2:
            try:
                pin = float(bits[2])
            except ValueError:
                pin = 1800.0
        if not self.mood.set_mood(key, intensity, pin=pin):
            return "ERR 不认识的心情: %s | 可选: %s" % (
                key or "(空)", ",".join(emo_mod.MOOD_ORDER if emo_mod else []))
        L.log("手动钉心情: %s" % key)
        return "OK %s(%s)" % (key, self.mood.label())

    def mood_ipc_push(self, body: str) -> str:
        """IPC PUSH <事件> [detail]: 假装她碰到了一件事, 看心情怎么转。"""
        if self.mood is None or emo_mod is None:
            return "NOEMO %s" % (_EMO_WHY or "")
        head, _, rest = str(body or "").partition(" ")
        key = head.strip().lower()
        if key not in emo_mod.EVENTS:
            return "ERR 不认识的事件: %s | 可选: %s" % (
                key or "(空)", ",".join(sorted(emo_mod.EVENTS)))
        before = self.mood.state()["mood"]
        fired = self.mood.push(key, detail=rest.strip()[:60], force=True)
        st = self.mood.state()
        L.log("手动推事件: %s -> %s" % (key, st["mood"]))
        return "%s %s %s->%s(%s) v=%+.2f a=%.2f c=%.2f" % (
            "OK" if fired else "DEBOUNCED", key, before, st["mood"],
            st["label"], st["v"], st["a"], st["c"])

    def learn_now(self):
        """右键菜单 / 命令行: 别等攒够了, 现在就把他琢磨一遍。"""
        if self.chat is None or learn is None:
            self.say(_CHAT_WHY or "学习功能没装好", 7)
            return
        if self.cfg.get("confirm_textbook",True) and not life.dialog(self,27):
            return
        if self.chat.learn_now(force=True):
            L.log("手动触发学习")
            self.say("好, 我来琢磨琢磨你…", 4.0)
        else:
            self.say("正在学呢, 或者没什么可学的", 5.0)

    def open_learn_profile(self):
        """右键菜单: 打开她写的笔记, 用户能直接改, 也能整份删掉。"""
        p = self.learn_path()
        try:
            if learn is not None:
                learn.ensure(p)
            import os
            os.startfile(str(p))
            L.log("打开学习档案: %s" % p)
        except Exception as exc:  # noqa: BLE001
            L.log("打开学习档案失败: %r" % (exc,))
            self.say("打不开学习档案: %r" % (exc,), 6)

    def open_learn_inbox(self):
        """\u53f3\u952e\u83dc\u5355\uff1a\u6253\u5f00\u300c\u5b66\u4e60\u6587\u4ef6\u300d\u5939\uff0c\u4e22 Word/\u6587\u672c\u6559\u6750\u8fdb\u53bb\u3002"""
        try:
            import os
            if learn is not None:
                root = learn.inbox_ensure(str(L.APP_DIR), self.cfg)
            else:
                root = L.APP_DIR / str(self.cfg.get("learn_inbox_dir") or "\u5b66\u4e60\u6587\u4ef6")
            os.startfile(str(root))
            L.log("\u6253\u5f00\u5b66\u4e60\u6587\u4ef6\u5939: %s" % root)
        except Exception as exc:  # noqa: BLE001
            L.log("\u6253\u5f00\u5b66\u4e60\u6587\u4ef6\u5939\u5931\u8d25: %r" % (exc,))
            self.say("\u6253\u4e0d\u5f00\u5b66\u4e60\u6587\u4ef6\u5939: %r" % (exc,), 6)

    def learn_word_line(self) -> str:
        """\u7ffb Word \u6559\u6750\u5f00\u5173\uff0c\u987a\u5e26\u62a5\u5939\u91cc\u6709\u51e0\u4efd .docx\u3002"""
        line = self.flag_toggle("learn_word_enabled", "Word \u6559\u6750")
        n = 0
        try:
            import os as _os
            if learn is not None:
                root = learn.inbox_path(str(L.APP_DIR), self.cfg)
                if root.is_dir():
                    n = sum(1 for _b, _d, names in _os.walk(str(root))
                            for nm in (names or []) if nm.lower().endswith(".docx"))
        except Exception:  # noqa: BLE001
            pass
        return "%s \u00b7 \u5939\u91cc %d \u4efd .docx" % (line, n)

    def study_pending_count(self) -> int:
        """学习文件夹里还没啃完的教材份数(菜单标题用; 出毛病就当没有)。"""
        if learn is None:
            return 0
        try:
            return len(learn.pending_docs(str(L.APP_DIR), self.cfg))
        except Exception:  # noqa: BLE001 - 菜单每帧都画, 绝不能在这里抛
            return 0

    def open_study_note(self):
        """右键菜单 v34: 打开她一段段啃教材写下来的《研读笔记》, 能改能删。"""
        if learn is None:
            self.say("研读功能没装好", 6)
            return
        try:
            import os
            p = learn.ensure_note(str(L.APP_DIR), self.cfg)
            os.startfile(str(p))
            L.log("打开研读笔记: %s" % p)
        except Exception as exc:  # noqa: BLE001
            L.log("打开研读笔记失败: %r" % (exc,))
            self.say("打不开研读笔记: %r" % (exc,), 6)

    def docstudy_now(self):
        """右键菜单 v34: 坐下来啃教材 —— 逐段消化学习文件夹里的整本, 断点续读。"""
        if learn is None:
            self.say("研读功能没装好", 6)
            return
        if not bool(self.cfg.get("study_doc_enabled", True)):
            self.say("研读教材的开关是关着的, 面板里打开它", 7)
            return
        if self.chat is None:
            self.say(_CHAT_WHY or "聊天模块没装好", 7)
            return
        try:
            left = len(learn.pending_docs(str(L.APP_DIR), self.cfg))
        except Exception:  # noqa: BLE001
            left = 0
        if not left:
            self.say("教材都读完了, 没有待读的", 6)
            return
        if self.cfg.get("confirm_textbook",True) and not life.dialog(self,78):
            return
        if self.chat.study_doc_now():
            L.log("手动触发全文研读: 待读 %d 份" % left)
            self.say("好, 我坐下来啃教材, 一次读几段…", 4.5)
        else:
            self.say("正在读呢, 或者没得读", 5.0)

    def study_menu_line(self) -> str:
        """菜单 80 号项的短进度行(petevents 拼菜单时调): 短, 且绝不抛。"""
        try:
            if learn is None:
                return "未装好"
            dp = learn.doc_progress(str(L.APP_DIR), self.cfg)
            if not dp.get("total"):
                return "没有教材"
            if dp.get("finished"):
                return "已读完 %d 段" % dp.get("done")
            return "%d/%d 段, 剩 %d 份" % (dp.get("done") or 0, dp.get("total") or 0,
                                                dp.get("pending_docs") or 0)
        except Exception:  # noqa: BLE001 - 菜单每次右键都要画, 这里坏了也得给个占位
            return "?"

    def docstudy_status_line(self) -> str:
        """给 IPC / 命令行读研读进度(活体验证用)。"""
        if learn is None or self.chat is None:
            return "NOCHAT %s" % (_CHAT_WHY or "")
        return self.chat.study_status_line()
    def learn_status_line(self) -> str:
        """给 IPC 客户端读学习状态(命令行 / 脚本验证用)。"""
        if self.chat is None or learn is None:
            return "NOCHAT %s" % (_CHAT_WHY or "")
        s2 = self.chat.learn_snapshot()
        # RXH@2026: 实时学习状态行/播报 -- 状态行末尾挂上实时开关与范围闸门
        rt = bool(self.cfg.get("learn_realtime_enabled", True))
        try:
            gap = int(self.cfg.get("learn_realtime_gap_seconds", 120))
        except (TypeError, ValueError):
            gap = 120
        gate = bool(self.cfg.get("learn_scope_limited", True))
        extra = " 实时=%s(间隔%ds) 范围闸门=%s" % (
            "开" if rt else "关", gap, "开" if gate else "关")
        try:
            # learn.inbox_pending(str(APP_DIR), cfg) -> (目录, 待学文件列表); 另一位同事并行添加
            # RXH@2026 v33: 教材仅手动 -> 这里按手动腿数, 报的是下次「立刻学习」会吃到的份数
            extra += " 待学文件%d个" % len(
                learn.inbox_pending(str(L.APP_DIR), self.cfg, manual=True)[1])
        except Exception as exc:
            L.report_fault("pet.learn_status_line", exc)
        if s2.get("state") == chat.STATE_THINKING:
            return "THINKING pending=%d" % int(s2.get("pending") or 0) + extra
        if s2.get("state") == chat.STATE_ERROR:
            return "ERR %s" % (s2.get("error") or "") + extra
        return "OK rev=%d pending=%d 档案%d字 at=%s" % (
            int(s2.get("rev") or 0), int(s2.get("pending") or 0),
            len(s2.get("machine") or ""),
            time.strftime("%H:%M:%S", time.localtime(s2.get("at") or 0.0))) + extra

    def toggle_chat(self):
        if self.chat is None:
            self.say(_CHAT_WHY or "对话没装好", 7)
            return
        if not self.chat.enabled:
            self.say("对话已关闭 (chat_enabled=false)", 6)
            return
        bar = self._ensure_bar()
        if bar is None:
            self.say("输入条起不来, 可以用命令行问: --chat 你好", 8)
            return
        if bar.is_open():
            bar.hide()
        else:
            x, y, w = self._bar_anchor()
            bar.show(x, y, w, self._chat_hint())
            self._chat_at = time.time()

    def toggle_detail_card(self) -> bool:
        """对话明细开关键: 以此刻看到的为准翻一次。

        只改运行态(self.card_pinned), 一个字节都不写 settings.json —— 这是「开关」,
        不是「设置」; 面板里那两项(常驻/停留秒数)仍然是事实源, 改它们就把手动锁放开。
        """
        if self.chat is None:
            self.say(_CHAT_WHY or "对话没装好, 明细也没得看", 6)
            return False
        self.card_pinned = not self.chat_card_shown()
        open_it = bool(self.card_pinned)
        if not ((self.snap or {}).get("rows") or []):
            # 一句都没说过, 摊开也还是白的 —— 别把话说满
            text = ("明细这本上是空的, 先跟我说一句再来翻。" if open_it else
                    "明细本来就是空的, 收着摊着一个样。")
        else:
            text = ("明细摊开了, 这就是我俩刚说过的话。" if open_it else
                    "明细收起来了, 想再看就再按一次。")
        try:
            if self.mood is not None:      # 同样一句话, 她此刻的腔调不一样
                text = self.mood.flavor(text)
        except Exception:  # noqa: BLE001
            pass
        self.say(text, 5.0)
        self.dirty = True
        L.log("明细开关键(%s): %s" % (self.detail_hotkey or "-", "摊开" if open_it else "收起"))
        return open_it

    def file_probe(self, question: str) -> str:
        """把"她刚翻到的东西"备成一段 system 上下文。

        只在 chat 的提问路径上被回调;
        模块没加载 / 开关被关 / 翻出异常都返回空串 —— 不许影响他的提问。
        """
        if fileview is None:
            return ""
        try:
            return fileview.probe(question, self.cfg,
                                  app_dir=str(L.APP_DIR), log=L.log)
        except Exception as exc:  # noqa: BLE001
            L.log("翻文件失败: %r" % (exc,))
            return ""

    def file_status_line(self) -> str:
        """IPC FILEVIEW: 开关 / 范围 / 预算 / 上一次翻了什么, 全一行。"""
        if fileview is None:
            return "? 只读眼睛没加载: %s" % (_FILE_WHY or "")
        try:
            return fileview.status_line(self.cfg, L.APP_DIR)
        except Exception as exc:  # noqa: BLE001
            return "? %r" % (exc,)

    def fileview_ipc(self, which: str, body: str) -> str:
        """IPC 的调试口: 只读; 越界照实回 DENIED, 不装也不绕。"""
        if fileview is None:
            return "? 只读眼睛没加载: %s" % (_FILE_WHY or "")
        fn = getattr(fileview, "ipc_" + which, None)
        if fn is None:
            return "? 没有 ipc_" + which
        try:
            return fn(body.strip(), self.cfg, str(L.APP_DIR))
        except Exception as exc:  # noqa: BLE001
            L.log("IPC FILE%s 失败: %r" % (which.upper(), exc))
            return ("? %r" % (exc,))[:120]

    def chat_send(self, text: str) -> bool:
        # RXH@2026 v26: 她刚出了"猜心情"的题, 这一句先当答案判掉, 不去烦 AI。
        try:
            if getattr(self, "_guess", None) and self.judge_guess(text):
                return True
        except Exception as exc:                    # noqa: BLE001
            L.log("猜心情判定失败: %r" % (exc,))
            self._guess = None
        if self.chat is None:
            return False
        self.chat.configure(self.cfg)          # settings.json 可以边改边用
        self._chat_at = time.time()
        stage=life.stage.stage_of(self)
        if stage:
            stage.stop()
        self.mood_user_spoke(text)             # 他开口这件事本身也动她的心情
        # RXH@2026 v26: 聊一句也涨一点好感 —— 防刷和封顶都在 raising 自己手里
        try:
            if getattr(self, "raiser", None) is not None:
                self.raiser.chat()
        except Exception as exc:  # noqa: BLE001
            L.log("养成记对话失败: %r" % (exc,))
        if not self.chat.enabled:
            return False
        if not self.chat.ask(text):
            self.say("上一条还在想呢…", 3.5)
            return False
        # RXH@2026 v27: 这句真的问出口了才记账, 小结的"说几句"从此不再空
        self.recap_note("chat_lines", 1)
        self.dirty = True
        return True

    def clear_chat(self):
        if self.chat is None:
            return
        try:
            backup = self.chat.clear(archive=True)
        except Exception as exc:  # noqa: BLE001
            self.say("清空失败: %r" % (exc,), 6)
            return
        self.snap = None
        self._snap_rev = -1
        self._last_reply_ts = 0.0
        self._chat_at = 0.0
        self.dirty = True
        if backup:
            L.log("对话已清空, 旧日志备份为 %s" % backup)
            self.say("对话清空了(旧日志备份成 %s)" % backup, 6.0)
        else:
            self.say("对话清空了", 4.0)

    def pick_next_model(self):
        """右键菜单点一下换一个对话模型, 并把选择写回 settings.json。"""
        if self.chat is None:
            return
        try:
            m = self.chat.cycle_model()
        except Exception as exc:  # noqa: BLE001
            self.say("拿不到模型列表: %r" % (exc,), 6)
            return
        self.cfg["chat_model"] = m
        L.save_settings(self.cfg)
        self.dirty = True
        self.say("下次问话用 %s" % m, 5.0)

    def chat_card_shown(self) -> bool:
        """这一帧要不要把对话卡片画出来。"""
        if self.chat is None:
            return False
        rows = (self.snap or {}).get("rows") or []
        if not rows:
            return False
        if self.card_pinned is not None:
            return bool(self.card_pinned)   # 开关键说了算: 摊开或收起, 这一轮不再看设置
        if self.chat_open:
            return True
        if self.cfg.get("chat_show", True):
            return True          # 「对话记录常驻」: 有记忆就挂着, 不用等下一次聊天
        try:
            linger = max(0, int(self.cfg.get("chat_linger", 90) or 0))
        except (TypeError, ValueError):
            linger = 90
        return bool((time.time() - self._chat_at) < linger)

    def pump_chat(self):
        """每帧收输入条的待发文本、同步对话状态。全程不阻塞。"""
        self.pump_chat_ui()               # RXH@2026 v25: 对话窗口缩放改了就趁这一帧重排, 不阻塞
        bar = self.bar
        if bar is not None and bar.is_alive():
            for _ in range(3):
                text = bar.pop_message()
                if not text:
                    break
                self.chat_send(text)
        if self.chat is None:
            return
        snap = self.chat.snapshot()
        if snap["rev"] == self._snap_rev:
            return
        self._snap_rev = snap["rev"]
        self.snap = snap
        self.dirty = True
        if bar is not None and bar.is_alive():
            bar.set_status("千小姐正在看星盘…"
                           if snap["state"] == chat.STATE_THINKING else self._chat_hint())
        rows = snap["rows"]
        if snap["state"] == chat.STATE_ERROR:
            self.say(snap["error"][:60] or "没接上话", 9.0)
            return
        if rows and rows[-1][0] == "assistant" and rows[-1][2] > self._last_reply_ts:
            self._last_reply_ts = rows[-1][2]
            life.home.plus.reply(self,rows[-1][1])
            if not self.chat_card_shown():
                reply = rows[-1][1]
                self.say(reply if len(reply) <= 42 else reply[:42] + "…", 10.0)
            total = int((snap.get("usage") or {}).get("total_tokens") or 0)
            if total >= 100:                       # 这次问答烧了多少 token, 顺手飘个字
                n, u = split_compact(total)
                self.floats.append(("+%s%s" % (n, u), time.time()))
                self.floats = self.floats[-3:]
            self.memory_now()             # 新落地的一句过一遍 SQLite 记忆库(v17, 走后台)

    # ------------------------------------------------ 路由切换感知(RXH@2026 v21)
    def pump_route_watch(self):
        """每帧调用, 内部按 route_watch_sec 限频: 连着的模型换人了就轻声提一句。

        只读地比 router 给的指纹, 不改配置、不切路由、不联网; 首轮只播种不开口。
        感知失败不影响她活着 —— 整段兜住, 主循环绝不因为这行卡住。
        """
        try:
            now = time.time()
            if not self.cfg.get("route_watch_enabled", True):
                return
            if now < getattr(self, "_route_next", 0.0):
                return
            try:
                gap = int(self.cfg.get("route_watch_sec", 60) or 60)
            except (TypeError, ValueError):
                gap = 60
            gap = max(15, min(600, gap))        # 15 秒到 10 分钟之间, 别刷太凶
            self._route_next = now + gap
            if router is None:                  # 路由模块没带上: 这块感知直接没有
                return
            prev = getattr(self, "_route_prev", None)
            cur = router.active_stamp(self.cfg, self.cfg.get("route_mode", "daily"))
            if not cur:
                return                          # 读不到就空这一轮, 别冲掉手里的旧指纹
            self._route_prev = cur
            if prev is None:
                return                          # 首轮只播种, 不吭声
            msg = router.watch_diff(prev, cur)
            if not msg:
                return
            busy = (self.chat is not None and chat is not None
                    and self.chat.state == chat.STATE_THINKING)   # 同 poll_learn 的判法
            if busy:
                return                          # 别抢对话回复的气泡
            L.log("路由换了(RXH@2026 v21): %s" % (msg,))
            if not life.blocked(self,"route"):
                self.say(str(msg), 5.0)
        except Exception:                       # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 渲染
    def build_base(self):
        # RXH@2026 v23: 拆分第二刀 —— 渲染大件整段搬进 petevents.build_base —— 连 v21 那条联网来源渲染带
        # (web_show_sources)一起住那儿了; 画布尺寸/立绘钉死/气泡的算法一字未动, 这里只留薄委托。
        return petevents.build_base(self)

    def _clamp(self, w, h):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._clamp, 这里只留薄委托。
        return petrender._clamp(self, w, h)

    def _pin_x(self, w, q, qx, dy):
        """把立绘横向钉死: 返回(她在画布里的 x, 窗口原点 x)。

        画布被台词气泡/对话卡/HUD 撑宽之后, 窗口原点常常夹不进屏幕(她就贴在屏幕
        边上)。以前 _clamp 会把整幅画布连她一块儿推回来 —— 于是"一开口她就横滑"。
        现在反过来: 原点夹在屏幕内, 夹掉的那截从她在画布里的偏移量补回来, 也就是
        让面板在她身边平移, 她自己在屏幕上的位置一步都不挪。

        q  = 这帧画布想让立绘待的 x(面板居中的版本)
        qx = 安静版画布里立绘的 x —— 开机时 settings 的 pos 就是按它存的, 要先还原
        dy = 这帧比安静版往下垫了多少像素(对话卡高度), 竖直方向同样要还原
        """
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._pin_x, 这里只留薄委托。
        return petrender._pin_x(self, w, q, qx, dy)


    def _apply_anchor(self, w, h):
        """把立绘钉死在屏幕上。

        画布会因为台词气泡、对话卡片、HUD 开关而变宽变高, 以前立绘是在画布里
        居中的, 画布一变她就跟着滑; 现在记住"她脚底中点"的屏幕坐标, 每次渲染用
        锚点反推窗口原点, 画布往哪边长都跟她没关系。
        """
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._apply_anchor, 这里只留薄委托。
        return petrender._apply_anchor(self, w, h)


    def render(self):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.render, 这里只留薄委托。
        return petevents.render(self)

    # ------------------------------------------------------------------ 事件
    def on_tick(self):
        # RXH@2026 v23: 拆分第二刀 —— 每帧驱动整段搬进 petevents.on_tick(那串 pump_*/poll_* 的调用顺序一字未动), 这里只留薄委托。
        return petevents.on_tick(self)

    def on_click(self, x, y, held=0.0):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.on_click, 这里只留薄委托。
        # RXH@2026 v26: 多带一个 held(按住几秒), 长按算抚摸, 短按仍是戳。
        return petevents.on_click(self, x, y, held)

    def _poke_local_line(self) -> str:
        """v13~v17 那句本地台词, 一个字都没改, 只是从"当场说出口"变成"先备好".

        先备好是因为: 现编那句要问 AI, 得由 pokeai_ask 决定这句话还说不说、
        是先应一声还是被换掉。pokeai 没带上/没开/闸门不通时, 这句照旧原样说出口。
        """
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents._poke_local_line, 这里只留薄委托。
        return petevents._poke_local_line(self)

    def on_drag_start(self):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.on_drag_start, 这里只留薄委托。
        return petevents.on_drag_start(self)

    def on_drag_move(self, nx, ny):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.on_drag_move, 这里只留薄委托。
        return petevents.on_drag_move(self, nx, ny)

    def on_dragged(self, nx, ny):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.on_dragged, 这里只留薄委托。
        return petevents.on_dragged(self, nx, ny)

    def on_rclick(self, x, y):
        # RXH@2026 v23: 拆分第二刀 —— 右键弹菜单的实现搬进 petevents.on_rclick, 这里只留薄委托。
        return petevents.on_rclick(self, x, y)

    def on_hotkey(self, hot_id):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents.on_hotkey, 这里只留薄委托。
        return petevents.on_hotkey(self, hot_id)

    # ------------------------------------------------------ 菜单动作的落地方法
    def toggle(self, key):
        """翻一个布尔开关(双击立绘那条), 落盘和生效统一交给 commit_cfg。"""
        return self.commit_cfg({key: not bool(self.cfg.get(key))})

    def set_height(self, v):
        """右键菜单里"小一点/大一点": 一步 40 像素, 当场重算立绘。"""
        self.commit_cfg({"pet_height": int(v)})

    def set_opacity(self, delta):
        """右键菜单里"更透明/更实一些": 一步 0.1, 夹在 0.3~1.0。"""
        v = max(0.3, min(1.0, round(float(self.cfg.get("opacity", 1.0)) + delta, 2)))
        self.commit_cfg({"opacity": v})

    # ============================================================== 副业区(v17)
    # 路由 / 记忆库 / 空间配额 / 人工审核 / 统一学习 / 临时借一次公用 AI / 戳一戳。
    # 三条铁律, 这一段每一个方法都守着:
    #   1 只读: 他盘上的文件只有 study 和 fileview 拿着 open(..., "rb") 在看,
    #     桌宠自己写的一切都落在桌宠文件夹的下级子文件夹里, 原始文件一个都不改;
    #   2 路由由人手点: CC Switch 那个库永远只读打开, 这里只负责"看清现在连着谁",
    #     要换供应商只能他自己去 CC Switch 里点, 桌宠一个字节都不替人改路由;
    #   3 副业不许带走正业: 这一段哪一步炸了都只记一行日志, 对话/动画/面板照常。
    # 磁盘统计和网络探活一律丢给 _v17_worker 那根后台线, 主线程只吃缓存好的一行字
    # —— 免得她因为"正在数自己占了地方"而卡住半帧动画(需求书 §8: 原功能优先)。
    V17_READS = ("route", "memory", "quota", "review", "study", "temp", "pokeai",
                 "raising", "companion", "persona", "growth")   # RXH@2026 v26/v30
    V17_STALE = 120.0          # 一个后台读数最多挂两分钟, 超了当它已经死了, 允许重发
    V17_INTERVAL = 30.0        # 这些读数多久各刷一遍(墙上时间, 不是帧数)
    V17_CACHE = {"route": "@route_status", "memory": "@memory_status",
                 "quota": "@quota_status", "review": "@review_status",
                 "study": "@study_status", "temp": "@temp_status",
                 "pokeai": "@pokeai_status",
                 "raising": "@raising_status", "companion": "@companion_status",
                 "persona": "@persona_status", "growth": "@growth_card"}

    def _v17_state(self):
        """副业现场只在这儿定义一份。

        为什么要有这个方法: 主循环/面板/IPC 都要读这些字段, 而测试里的替身对象
        是不跑 __init__ 的 —— 少一个字段就抛 AttributeError, 正业(配置面板)跟着遭殃。
        需求书 §8 说得很清楚: 副业不许削弱原功能, 所以这儿按需补齐, 补过就不再动。
        """
        if "_v17_q" in self.__dict__:
            return
        state = {
            "review_panel": None,         # 人工审核窗(活在守护线程里, 主线程不碰 tkinter)
            "_review_sig": "",            # 上次推给审核窗的清单指纹(没变别重画, 重画会清勾选)
            "_review_snap": None,         # 上次那份快照, 窗口刚起来时补发一次
            "_v17_q": queue.Queue(),      # 主线程 -> 后台线: "该去读什么了"
            "_v17_done": queue.Queue(),   # 后台线 -> 主线程: "读好了"
            "_v17_live": {},              # 还在路上的读数, 防同一件事投递两次
            "_v17_thread": None,          # 那根后台线, 懒启动
            "_v17_cache": {},             # 读数文本缓存, 免得每帧去碰磁盘
            "_v17_next": 0.0,               # 下一轮刷读数的时间点(0 = 马上刷, 开机即暖场)
            "_v17_stage": "",             # 成长阶段: 变了才说一句"我长大了"
            "_v17_pending": 0,            # 还有几句对话没经他人审
            "_v17_study_running": False,  # 这一轮统一学习是否在跑(看心跳, 不靠猜)
            "_v17_study_phase": "",       # 学到哪一步了
            "_temp_arm": None,            # 临时公用 AI: 第一下看摘要, 第二下才真发
            # ---- 戳一戳现编一句(v18): 本子只在后台线里读盘, 主线程只吃下面这几样 ----
            "_pokeai_cache": [],          # 台词本读回来的条目(面板/IPC/没网顶一句都看它)
            "_pokeai_size": 0.0,          # 本子此刻多少 KB(后台线算好带回来, 主线程不 stat)
            "_pokeai_next_ask": 0.0,      # 下一次允许现编的时间点(两戳之间的冷却)
            "_pokeai_hour_stamp": 0,      # 按墙上小时记账: 这一小时是哪一个钟点
            "_pokeai_hour_count": 0,      # 这一小时已经现编过几句(超了就改用旧句顶)
            "_pokeai_next_sweep": 0.0,    # 下一轮遗忘清扫的时间点(0 = 开机先把本子读进来)
            "_pokeai_last_err": "",       # 最近一次没现编成/忘了一条的那句话(读数里的"最近:")
        }
        for _k, _v in state.items():
            if _k not in self.__dict__:      # 只补少的: 已经填过的不许抹
                self.__dict__[_k] = _v

    def v17_why(self) -> str:
        """九个副业模块哪个没带上, 一句话说清; 全在就回空串。"""
        return "; ".join("%s %s" % (k, _V17[k]) for k in sorted(_V17))

    def v17_ready(self, *names) -> bool:
        """点名要用的副业模块在不在。不在就别去调, 免得报错冒到主线程来。"""
        return not [n for n in names if n in _V17]

    def v17_read(self, what: str) -> str:
        """面板/IPC 要读数时只看缓存, 绝不为一个读数去碰磁盘或网络。"""
        self._v17_state()
        return self._v17_cache.get(self.V17_CACHE.get(what, what)) or "还没看过"

    def _v17_cfg(self) -> dict:
        """交给后台线的配置副本: 主线程随时可能整份换掉 self.cfg。"""
        return dict(self.cfg)

    def _ensure_v17_worker(self) -> bool:
        """后台线按需起一次; 起过又死了就不重试(线死了读数自然停在缓存里)。"""
        if self._v17_thread is not None:
            return self._v17_thread.is_alive()
        self._v17_thread = threading.Thread(target=self._v17_worker,
                                           name="qian-v17", daemon=True)
        self._v17_thread.start()
        return True

    def v17_post(self, key: str, fn, cache: str = "") -> bool:
        """把一件要花时间的事扔给后台线。同一件还挂在手上就跳过, 不排队堆死。"""
        self._v17_state()
        if fn is None:
            return False
        now = time.time()
        for k in [k for k, until in self._v17_live.items() if until < now]:
            self._v17_live.pop(k, None)
        if key in self._v17_live or not self._ensure_v17_worker():
            return False
        self._v17_live[key] = now + self.V17_STALE
        self._v17_q.put((key, cache, fn))
        return True

    def _v17_worker(self):
        """后台线: 一根队列一根线, 里面一个 tkinter 对象都不许碰。"""
        while not self.stop_evt.is_set():
            try:
                key, cache, fn = self._v17_q.get(timeout=0.4)
            except queue.Empty:
                continue
            act = {"key": key, "cache": cache, "data": None, "error": ""}
            try:
                act["data"] = fn(self._v17_cfg())
            except Exception as exc:  # noqa: BLE001
                act["error"] = repr(exc)
                L.log("副业动作失败(%s): %r" % (key, exc))
            self._v17_done.put(act)

    def pump_v17(self):
        """每帧收后台结果: 只写缓存、只说一句话、只推一次心情, 全程不阻塞。"""
        self._v17_state()
        for _ in range(4):
            try:
                act = self._v17_done.get_nowait()
            except queue.Empty:
                break
            self._v17_live.pop(str(act.get("key") or ""), None)
            try:
                self._v17_apply(act)
            except Exception as exc:  # noqa: BLE001
                L.log("副业结果处理失败: %r %r" % (act, exc))

    def _v17_apply(self, act: dict):
        """后台结果落地的唯一出口: text 进缓存, say 进气泡, mood 进心情。

        几个特殊字段由读数自己带回来, 主线程只管照单执行 —— 免得这里再按
        十几个 key 展开一串 if, 加一个读数就得改两处。
        """
        data = act.get("data")
        if not isinstance(data, dict):
            data = {"text": "" if data is None else str(data)}
        err = str(act.get("error") or "")
        if err and not data.get("text"):
            data = dict(data, text="这一步没做成: %s" % err[:56])
        cache = str(act.get("cache") or "")
        if cache:
            self._v17_cache[cache] = str(data.get("text") or "看不清")
        if data.get("say"):
            self.v17_voice(str(data["say"]), float(data.get("dur") or 9.0))
        mood = data.get("mood")
        if isinstance(mood, (list, tuple)) and mood:
            self.v17_feel(str(mood[0]), str(mood[1] if len(mood) > 1 else ""),
                          mood[2] if len(mood) > 2 else None)
        if "running" in data:
            self._v17_study_running = bool(data["running"])
        if data.get("phase") is not None:
            self._v17_on_phase(str(data.get("phase") or ""),
                                 str(data.get("detail") or ""))
        if isinstance(data.get("rows"), list):
            self._review_got(data)
        if data.get("pending") is not None:
            self._v17_pending = max(0, int(data.get("pending") or 0))
        # ---- 戳一戳(v18): 本子条目/体积/最近一句话都由后台线带回来, 主线程只照单收 ----
        if isinstance(data.get("lines"), list):
            self._pokeai_cache = list(data["lines"])
        if data.get("size") is not None:
            with contextlib.suppress(TypeError, ValueError):
                self._pokeai_size = max(0.0, float(data.get("size") or 0.0))
        if data.get("note") is not None:
            self._pokeai_last_err = str(data.get("note") or "")
        # ---- v18b: 探完"此刻"只是备好素材, 现编那句要交给搭话引擎那张嘴 ----
        scene = data.get("scene")
        if isinstance(scene, dict):
            if not self._pokeai_speak(str(scene.get("env") or ""),
                                      str(scene.get("tail") or ""),
                                      str(scene.get("local") or ""),
                                      float(scene.get("at") or 0.0)):
                self.pokeai_offer(self.cfg, time.time())   # 腾不出嘴就用本子顶一句

    def v17_feel(self, event: str, detail: str = "", n=None):
        """副业的事也进心情: EVENTS 表里没这个键时 emotions 自己什么都不动。"""
        if self.mood is None or not event:
            return
        try:
            self.mood.push(event, detail=str(detail or "")[:40], n=n)
        except Exception as exc:  # noqa: BLE001
            L.log("副业心情失败(%s): %r" % (event, exc))

    def v17_voice(self, text: str, dur: float = 9.0):
        """副业开口都走这条: 掐成一句气泡装得下的长度, 再按她此刻的心情改腔调。

        长内容进日志, 别拿一整段读数去撑气泡 —— 气泡一长画布就跟着长, 她会挪位。
        """
        text = " ".join(str(text or "").split())
        if not text:
            return
        if len(text) > 64:
            text = text[:64] + "…"
        if self.mood is not None:
            try:
                text = self.mood.flavor(text)
            except Exception as exc:
                L.report_fault("pet.v17_voice", exc)
        self.say(text, dur)

    def _v17_on_phase(self, phase: str, detail: str = ""):
        """学习换阶段才吭一声;

        名字前面不叫 _v17_study_phase: 那个名字是 _v17_state 里的**字段**,
        方法要是跟它同名, 实例字段会把方法遮蔽掉, 调起来就成了"字符串当函数调"。
        这条以前真栽过(打包版日志: TypeError("'str' object is not callable"))。
        阶段没变一个字都不说(30 秒一轮的读数不能变成复读机)。"""
        if not phase or phase == self._v17_stage:
            return
        prev, self._v17_stage = self._v17_stage, phase
        cn = study.PHASE_CN.get(phase, phase) if study is not None else phase
        if prev in ("scan", "dataset", "pack") and phase in ("await_train", "done", "import"):
            self.v17_feel("study_done", detail or cn, None)
            self.v17_voice("这一轮要学的东西我备好了(%s)" % cn, 12)
        elif phase == "error":
            self.v17_voice("学习这一步卡住了: %s" % (detail or cn), 12)
        elif prev and phase in ("preflight", "scan", "dataset", "pack", "import"):
            self.v17_voice("学习里: %s" % (cn + (" " + detail[:20] if detail else "")), 8)

    def _persona_status_work(self, _cfg=None) -> str:
        """人设包那一行读数: 要扫目录, 所以只能在后台线里跑(RXH@2026 v26)。"""
        p = getattr(self, "personas", None)
        if p is None:
            return "人设包没带上: %s" % (_V26_WHY or "原因不明")
        try:
            return str(p.status_line() or "")
        except Exception as exc:  # noqa: BLE001
            return "人设包读数算不出来: %r" % (exc,)

    # ------------------------------------------------ RXH@2026 v30: 成长卡
    def _reraiser_bar(self, key: str) -> str:
        """成长卡里的养成值: 0~100 的整数, 拿不到就写\"?\", 不许炸。"""
        r = getattr(self, "raiser", None)
        if r is None:
            return "?"
        try:
            return "%d" % round(float(getattr(r, key, 0) or 0))
        except Exception:                         # noqa: BLE001
            return "?"

    def _growth_status_work(self, _cfg=None) -> str:
        """成长卡读数(后台线跑): 阶段 + 养成五值 + 今天专注轮数。"""
        bits = []
        try:
            st = memorydb.stage_of(str(L.APP_DIR), self.cfg)
            bits.append("阶段%s(%d条)" % (st.get("stage") or "?",
                                        int(st.get("count") or 0)))
            bits.append("下一步%s" % (st.get("next") or "?"))
        except Exception as exc:                  # noqa: BLE001
            bits.append("阶段读不出: %r" % (exc,))
        bits.append("饱腹%s 精神%s 好感%s" % (self._reraiser_bar("feed"),
                                              self._reraiser_bar("spirit"),
                                              self._reraiser_bar("affinity")))
        r = getattr(self, "raiser", None)
        try:
            bits.append("连着%d天(最长%d)" % (int(getattr(r, "streak_days", 0) or 0),
                                             int(getattr(r, "best_streak", 0) or 0)))
            bits.append("今天互动%d轮" % int(getattr(r, "inter_today", 0) or 0))
        except Exception:                         # noqa: BLE001
            bits.append("养成读数不全")
        try:
            rc = getattr(self, "recap", None)
            if rc is not None:
                bits.append("专注%d轮" % int(rc.today_fields().get("focus_rounds") or 0))
        except Exception:                         # noqa: BLE001
            pass
        return "成长卡: " + " · ".join(bits)

    def growth_card_line(self) -> str:
        """给右键菜单/IPC 用的一行成长卡(先取后台缓存, 没有就现算一次)。"""
        self._v17_state()
        got = str(self._v17_cache.get("@growth_card") or "")
        if got:
            return got
        self.v17_post("growth", self._growth_status_work, "@growth_card")
        try:
            return self._growth_status_work()
        except Exception as exc:                  # noqa: BLE001
            return "成长卡没算出来: %r" % (exc,)


    # ------------------------------------------------- RXH@2026 v31: 成就读数与乖点商店
    def _v31_focus_today(self) -> int:
        """今天跑完的番茄钟轮数: 成就册和早安简报都用它, 拿不到就 0。"""
        rc = getattr(self, "recap", None)
        if rc is None:
            return 0
        try:
            return int(rc.today_fields().get("focus_rounds") or 0)
        except Exception:                         # noqa: BLE001
            return 0

    def _v31_reads(self) -> dict:
        """喂给成就册的读数表(RXH@2026 v31): 全部取内存, 一次都不碰磁盘。"""
        rd = {}
        r = getattr(self, "raiser", None)
        if r is not None:
            try:
                rd["streak_days"] = float(getattr(r, "streak_days", 0) or 0)
                rd["best_streak"] = float(getattr(r, "best_streak", 0) or 0)
                rd["inter_today"] = float(getattr(r, "inter_today", 0) or 0)
                rd["coins"] = float(getattr(r, "coins", 0) or 0)
            except Exception:                     # noqa: BLE001
                pass
        try:
            rd["focus_today"] = float(self._v31_focus_today())
        except Exception:                         # noqa: BLE001
            rd.setdefault("focus_today", 0.0)
        return rd

    def flag_toggle(self, key: str, label: str) -> str:
        """面板键的通用开关(RXH@2026 v31): 翻 cfg -> 落盘 -> 立刻下发给各层。"""
        want = not bool(self.cfg.get(key, False))
        self.cfg[key] = want
        try:
            L.save_settings(self.cfg)
        except Exception as exc:                  # noqa: BLE001
            L.log("%s开关没存住: %r" % (label, exc))
        self.configure_v27()
        self.dirty = True
        return "%s: %s" % (label, "开" if want else "关")

    def export_line(self) -> str:
        """把桌宠文件夹里的 TXT/JSON 打一个包(RXH@2026 v31), 密钥类一律跳过。"""
        try:
            import autobackup as _ab
        except Exception as exc:                  # noqa: BLE001
            return "导出模块没带上: %r" % (exc,)
        try:
            return str(_ab.export_pack(str(L.APP_DIR)) or "导出没回话")[:220]
        except Exception as exc:                  # noqa: BLE001
            return "导出失败: %r" % (exc,)

    def brief_now_line(self) -> str:
        """点名要一句早安简报(RXH@2026 v31): 不受"一天一次"和"到点"限制。"""
        bf = getattr(self, "brief", None)
        if bf is None:
            return "简报层没起来: %s" % (_V31_WHY or "原因不明")
        try:
            txt = str(bf.tick(weather_line=self._pokeai_weather(),
                              focus_target=int(self._v31_focus_today()), force=True) or "").strip()
        except Exception as exc:                  # noqa: BLE001
            return "简报没说出来: %r" % (exc,)
        if not txt:
            return "简报开关是关的(右键菜单或面板里打开)。"
        return txt

    def feats_lines(self) -> str:
        """成就册现状(RXH@2026 v31): 一行状态 + 已拿到的徽章。"""
        ft = getattr(self, "feats", None)
        if ft is None:
            return "成就册没起来: %s" % (_V31_WHY or "原因不明")
        try:
            got = [x for x in (ft.list_lines() or []) if str(x or "").strip()]
            return ft.status_line() + " | " + (" ".join(got) if got else "还没拿到过成就")
        except Exception as exc:                  # noqa: BLE001
            return "成就册读不出来: %r" % (exc,)

    def music_line(self) -> str:
        """正在播放那行的读数(RXH@2026 v31)。"""
        mu = getattr(self, "music", None)
        if mu is None:
            return "音乐感知没起来: %s" % (_V31_WHY or "原因不明")
        try:
            return mu.status_line()
        except Exception as exc:                  # noqa: BLE001
            return "音乐读数算不出来: %r" % (exc,)

    def coin_line(self) -> str:
        """乖点余额 + 商店开关 + 能换什么(右键菜单/面板共用)。"""
        r = getattr(self, "raiser", None)
        if r is None:
            return "养成层没带上: %s" % (_V26_WHY or "原因不明")
        try:
            got = int(getattr(r, "coins", 0) or 0)
        except Exception as exc:                  # noqa: BLE001
            return "乖点读不出来: %r" % (exc,)
        if not bool(self.cfg.get("coin_shop_on", True)):
            return "乖点%d · 商店没开(面板里打开才能兑换)" % got
        return "乖点%d · 勿扰免费 · 30点换两小时随便说" % got

    def coin_buy(self, kind: str) -> str:
        """勿扰始终免费，商店只管理付费道具。"""
        if kind == "quiet":
            return life.rest(self)
        r = getattr(self, "raiser", None)
        if r is None:
            return "养成层没起来, 乖点没地方扣。"
        if not bool(self.cfg.get("coin_shop_on", True)):
            return "商店现在是关的, 面板里打开「好乖点商店」才能兑换。"
        now = time.time()
        if kind == "talk":
            if life.quiet(self) or life.mode(self) == "desk":
                return "先退出工作或勿扰模式吧，没有扣乖点。"
            cost, span = 30, 7200.0
            tb = getattr(self, "talk", None)
            if tb is None:
                return "说话预算没开启, 我本来就随便说, 这30点不扣你。"
            if int(getattr(r, "coins", 0) or 0) < cost:
                return "乖点不够, 换两小时随便说要%d点, 你现在%d点。" % (
                    cost, int(getattr(r, "coins", 0) or 0))
            if not r.spend(cost):
                return "扣点没成, 这单先不记。"
            self._pass_until = now + span
            return "成交。两小时之内想说什么我就说什么。"
        return "商店只认 quiet(安静券) 和 talk(随便说)。"

    def _v17_refresh_all(self):
        """十个读数各刷一遍 —— 定时轮和 IPC 的 V17 都调这一个, 不抄第二遍。"""
        self.route_now()
        self.memory_now()
        self.quota_now()
        self.review_now()
        self.study_now()
        self.temp_now()
        self.pokeai_now()
        # ---- RXH@2026 v26: 活物层三行读数 ----
        # 养成/陪伴的数都在自己内存里, 取一行不碰磁盘, 主线程直接算;
        # 人设包要扫 personas/, 照 v17 的老规矩扔后台线。
        r = getattr(self, "raiser", None)
        if r is None:
            self._v17_cache["@raising_status"] = (
                "养成层没带上: %s" % (_V26_WHY or "原因不明"))
        else:
            try:
                self._v17_cache["@raising_status"] = str(r.status_line() or "")
            except Exception as exc:  # noqa: BLE001
                self._v17_cache["@raising_status"] = "养成读数算不出来: %r" % (exc,)
        c = getattr(self, "comp", None)
        if c is None:
            self._v17_cache["@companion_status"] = (
                "陪伴层没带上: %s" % (_V26_WHY or "原因不明"))
        else:
            try:
                self._v17_cache["@companion_status"] = str(c.status_line() or "")
            except Exception as exc:  # noqa: BLE001
                self._v17_cache["@companion_status"] = "陪伴读数算不出来: %r" % (exc,)
        p = getattr(self, "personas", None)
        if p is None:
            self._v17_cache["@persona_status"] = (
                "人设包没带上: %s" % (_V26_WHY or "原因不明"))
        else:
            self.v17_post("persona", self._persona_status_work, "@persona_status")
        # RXH@2026 v30: 成长卡要读记忆库(碰盘), 同样丢给后台线
        self.v17_post("growth", self._growth_status_work, "@growth_card")
        # ---- RXH@2026 v27: 提醒/小结两行读数(全在内存里, 主线程直接取) ----
        # RXH@2026 v27 收尾: 微动作层已下线(动一动与拖动打架), 这里少一行。
        for attr, key, why in (("reminders", "@remind_status", "提醒"),
        # RXH@2026 v30: 说话预算那行读数也照这个样式挂上面板
                               ("recap", "@recap_status", "小结"),
                               ("talk", "@talkbudget_status", "说话预算")):
            obj = getattr(self, attr, None)
            if obj is None:
                self._v17_cache[key] = "%s层没起来: %s" % (why, _V27_WHY or "原因不明")
                continue
            try:
                self._v17_cache[key] = str(obj.status_line() or "")
            except Exception as exc:  # noqa: BLE001
                self._v17_cache[key] = "%s读数算不出来: %r" % (why, exc)
        rc = getattr(self, "recap", None)
        if rc is not None:
            try:
                rc.sample()                       # 顺带采一次当天的账, 纯内存不碰盘
            except Exception as exc:  # noqa: BLE001
                L.log("小结采样没成: %r" % (exc,))

    def poll_v17(self):
        """约 30 秒一轮把十个读数各刷一遍(on_tick 每 10 帧调它一次)。

        全走 v17_post: 主线程一次磁盘都不碰, 网络探活也在后台线里, 缓存先顶着旧值。
        节流按**墙上时间**算 —— 以前拿帧计数当秒用(每 10 帧才调一次, 375 次其实是
        五分钟), 开机头几分钟六个读数全是"还没看过", 他头一回问学习状态就只能
        当场探活, 主线程被那 2 秒磨住。_v17_next 初值 0 = 第一帧就暖场。
        """
        self._v17_state()
        now = time.time()
        if now < self._v17_next:
            return
        self._v17_next = now + self.V17_INTERVAL
        self._v17_refresh_all()
        self.poll_pokeai()        # 台词本按自己的分钟数清扫(内部自己节流, 同样只扔后台线)
    # --------------------------------------------------------------- 对话的三个钩子
    # 这三个回调由 chat.py 在它自己的后台线里调, 所以可以碰磁盘, 但一样不许抛:
    # 抛上去就把他这一次问答整个带崩了。全部 try 住, 看不清就当没这回事。
    def recall_from_db(self, question: str) -> str:
        """chat.memory_provider: 他这句对得上库里哪几条, 拼成一段塞进 system。"""
        if memorydb is None or not bool(self.cfg.get("memory_db_enabled", True)):
            return ""
        try:
            return memorydb.block(str(L.APP_DIR), self._v17_cfg(), question)
        except Exception as exc:  # noqa: BLE001
            L.log("记忆库召回失败: %r" % (exc,))
            return ""

    def route_allows_send(self):
        """chat.route_gate: 这一趟能不能往外发。返回 (能不能, 为什么)。

        闸门自己看不清就放行 —— 日常对话是正业, 不能因为一个副业读数缺失就哑掉。
        """
        if router is None:
            return True, ""
        cfg = self._v17_cfg()
        try:
            ok, why = router.gate(cfg, self.route_mode_now(cfg))
        except Exception as exc:  # noqa: BLE001
            L.log("路由闸门读数失败: %r" % (exc,))
            return True, ""
        if not ok:
            # 被拦下了: 刷新一次缓存读数, 并且让他知道她心里堵了一下
            self.v17_post("route", self._read_route(), cache="@route_status")
            self.v17_post("blocked",
                          lambda c, w=why: {"mood": ("study_blocked", w[:36], None)})
        return ok, why

    def note_chat_provenance(self, role: str, content: str):
        """chat.provenance_hook: 每落地一句就记一句"这句是谁给的"。

        学习期间(路由指着U盘本地模型)记 local, 平时记 public —— 二次学习拿来防遗忘
        回放的样本只认 public 那些干净句子, 本地模型自己的输出一个字都不许混进去。
        """
        if review is None:
            return
        try:
            mode = self.route_mode_now()
        except Exception:  # noqa: BLE001
            mode = router.MODE_DAILY if router is not None else "daily"
        try:
            review.log_provenance(str(L.APP_DIR), role, content,
                                  "local" if mode == "study" else "public")
        except Exception as exc:  # noqa: BLE001
            L.log("来源标记失败: %r" % (exc,))

    # ------------------------------------------------------------------- 记忆库
    def dialog_messages(self, cfg=None) -> list:
        """对话日志 TXT 此刻留着哪几句(人工审核删掉的就不在里面了)。"""
        if chatlog is None:
            return []
        c = cfg or self.cfg
        try:
            return chatlog.parse(chatlog.path_for(str(L.APP_DIR), c), c.get("name", "千小姐"))
        except Exception:  # noqa: BLE001
            return []

    def _read_memory(self, mode: str = "sync", speak: bool = False):
        def work(cfg):
            app = str(L.APP_DIR)
            before = {}
            if mode == "rebuild":
                try:
                    before = memorydb.stage_of(app, cfg)
                except Exception:  # noqa: BLE001
                    before = {}
                r = memorydb.rebuild(app, cfg, self.dialog_messages(cfg))
            elif mode == "decay":
                r = memorydb.sync(app, cfg, self.dialog_messages(cfg))
                r = memorydb.decay(app, cfg) if r.get("ok") or r.get("enabled") is False else r
            else:
                r = memorydb.sync(app, cfg, self.dialog_messages(cfg))
                if r.get("ok"):
                    d = memorydb.decay(app, cfg)
                    r["ticked"] = int(d.get("ticked") or 0)
            if not r.get("ok") and r.get("enabled") is not False:
                return {"text": "记忆库没打开: %s" % (r.get("error") or "关着"),
                        "say": "记忆库这一轮没动: %s" % (r.get("error") or "关着") if speak else ""}
            st = memorydb.stats(app, cfg)
            line = "记忆=%s 事实%d 事件%d 沉睡%d 召回%d 阶段%s(%d条)" % (
                "开" if bool(cfg.get("memory_db_enabled", True)) else "关",
                int(st.get("fact") or 0), int(st.get("event") or 0),
                int(st.get("dormant") or 0), int(st.get("recalled") or 0),
                st.get("stage") or "?", int(st.get("count") or 0))
            out = {"text": line,
                   "say": (line + " | 下次%s" % (st.get("next") or "")) if speak else "",
                   "dur": 14.0}
            if int(r.get("added") or 0) > 0:
                out["mood"] = ("memory_grew", "新记住 %d 条" % r["added"], None)
            if before and st.get("stage") and before.get("stage") != st.get("stage"):
                out["mood"] = ("grew_up", "%s -> %s" % (before.get("stage"), st.get("stage")), None)
            return out
        return work

    def memory_now(self, speak=False, mode="sync"):
        """刷一次记忆库读数(sync=对齐TXT / decay=只衰减 / rebuild=整份重建)。"""
        if not self.v17_ready("memorydb", "chatlog"):
            if speak:
                self.v17_voice("记忆库模块没带上: %s" % (self.v17_why() or "chatlog"), 8)
            return False
        return self.v17_post({"sync": "memory", "decay": "memory_decay",
                              "rebuild": "memory_rebuild"}[mode],
                             self._read_memory(mode, speak), cache="@memory_status")
    # ---------------------------------------------------------------------- 路由
    def route_mode_now(self, cfg=None) -> str:
        """她此刻算自己该在哪个模式: 学习在跑就是学习模式, 否则照面板里选的。

        注意这只用来"读路由", 不做任何切换 —— 切换路由只能用户自己在 CC Switch 里点。
        """
        if router is None:
            return ""
        c = cfg or self.cfg
        run = False
        if study is not None:
            try:
                run = bool(study.running(str(L.APP_DIR)))
            except Exception:  # noqa: BLE001
                run = False
        if run:
            return router.MODE_STUDY
        want = str(c.get("route_mode", router.MODE_DAILY) or router.MODE_DAILY)
        return want if want in router.MODE_CN else router.MODE_DAILY

    def _read_route(self, speak: bool = False, force: bool = False):
        def work(cfg):
            mode = self.route_mode_now(cfg)
            try:
                if force:
                    router.status(cfg, mode, force=True)   # 探活是网络, 只在这根后台线里做
                line = router.line(cfg, mode) or "路由读数空着"
                why = "" if not _V17.get("router") else _V17["router"]
            except Exception as exc:  # noqa: BLE001
                return {"text": "路由看不清: %r" % (exc,)}
            out = {"text": line, "say": line if speak else "", "dur": 16.0}
            if why:
                out["text"] = line + " | " + why
            return out
        return work

    def route_now(self, speak=False, force=False):
        """报一次路由(缓存先顶着, 真读数在后台线里算)。force=重新探活。"""
        if not self.v17_ready("router"):
            if speak:
                self.v17_voice("路由模块没带上: %s" % _V17.get("router", ""), 8)
            return False
        return self.v17_post("route_recheck" if force else "route",
                            self._read_route(speak, force), cache="@route_status")

    # ------------------------------------------------------------------ 空间配额
    def _read_quota(self, speak: bool = False, force_compress: bool = False):
        def work(cfg):
            app = str(L.APP_DIR)
            quota.ensure(app, cfg)                       # 三个池子的目录, 只建在桌宠文件夹下
            u = quota.usage(app, cfg)
            line = quota.line_from_usage(u)
            rep = None
            trig = self._v17_int(cfg, "compress_trigger_percent", 90)
            if (force_compress or u["total_percent"] >= trig) and \
                    bool(cfg.get("compress_enabled", True)):
                rep = quota.compress_run(app, cfg, force=force_compress)
                if rep.get("done") or rep.get("failed"):
                    u = quota.usage(app, cfg)            # 压完重算一遍, 报的是腾出来的数
                    line = quota.line_from_usage(u)
            out = {"text": line, "say": "", "dur": 16.0}
            if speak or rep:
                say = line
                if rep:
                    say += " | 压了%d个 省%s 失败%d个" % (
                        len(rep["done"]), quota.human(rep["saved"] or 0), len(rep["failed"]))
                    if rep.get("skipped_reason"):
                        say += " | " + rep["skipped_reason"]
                out["say"] = say
            if rep and rep.get("done"):
                out["mood"] = ("space_freed", "腾出 %s" % quota.human(rep["saved"] or 0), None)
            elif u["total_percent"] >= self._v17_int(cfg, "space_alarm_percent", 85):
                out["mood"] = ("quota_alarm", "已经用到 %.0f%%" % u["total_percent"], None)
            return out
        return work

    def quota_now(self, speak=False, compress=False):
        """报一次 300MB 三池水位; compress=True 就顺手按清单压一轮。"""
        if not self.v17_ready("quota"):
            if speak:
                self.v17_voice("空间配额模块没带上: %s" % _V17.get("quota", ""), 8)
            return False
        return self.v17_post("compress_run" if compress else "quota",
                            self._read_quota(speak, compress), cache="@quota_status")

    # ------------------------------------------------------------------ 统一学习
    def _read_study(self, speak: bool = False):
        def work(cfg):
            st = study.stat(str(L.APP_DIR), cfg)
            state = study.read_state(str(L.APP_DIR))
            return {"text": st, "running": bool(study.running(str(L.APP_DIR))),
                    "phase": state.get("phase") or "idle",
                    "detail": str(state.get("detail") or ""),
                    "say": st if speak else "", "dur": 16.0}
        return work

    def study_now(self, speak=False):
        """刷一行学习读数(在不在跑 / 到哪一步 / 索引多少条 / 下次打包什么口径)。"""
        if not self.v17_ready("study"):
            if speak:
                self.v17_voice("统一学习模块没带上: %s" % _V17.get("study", ""), 8)
            return False
        return self.v17_post("study", self._read_study(speak), cache="@study_status")

    def _study_action(self, verb: str, arg: str = ""):
        """启动 / 取消 / 收下结果: 三件事都在后台线里做, 主线程只等一句话。"""
        def work(cfg):
            if not bool(cfg.get("study_enabled", True)) and verb == "start":
                return {"text": "面板里「统一学习」是关着的", "say": "统一学习在面板里是关着的"}
            if verb == "start":
                if router is not None:
                    ok, why = router.gate(cfg, router.MODE_STUDY, force=True)
                    if not ok:
                        return {"text": "启动被拒: %s" % why, "running": False,
                                "say": why, "dur": 16.0,
                                "mood": ("study_blocked", why[:36], None)}
                r = study.start(str(L.APP_DIR), cfg, scan=True)
                if r.get("ok"):
                    return {"text": "已开始学习 job=%s" % r.get("job"),
                            "running": True, "say": "好, 我开始这一轮学习(%s)" % r.get("job")}
                return {"text": "启动失败: %s" % r.get("error"), "running": False,
                        "say": "学习开不起来: %s" % (r.get("error") or "?")}
            if verb == "cancel":
                r = study.cancel(str(L.APP_DIR))
                return {"text": "已喊停" if r.get("asked") else "手上没有在学习的活",
                        "say": ("停下来了, 剩下的下次接着弄" if r.get("asked")
                                else "手上没有在学习的活")}
            r = study.finish_import(str(L.APP_DIR), cfg, arg)
            if r.get("ok"):
                note = str(r.get("note") or r.get("adapter_dir") or "")
                return {"text": "收下学习结果: %s" % note, "say": note, "dur": 16.0,
                        "mood": ("study_imported", note[:36], None)}
            return {"text": "收下失败: %s" % r.get("error"), "say": "没收到东西: %s" % r.get("error")}
        return work

    def study_start_now(self):
        """手动启动一次统一学习: 先过路由闸门, 本地供应商不通就照实提示(§5 启动条件)。"""
        return self.v17_post("study_start", self._study_action("start"), cache="@study_status")

    def study_cancel_now(self):
        return self.v17_post("study_cancel", self._study_action("cancel"), cache="@study_status")

    def study_import_now(self, job=""):
        return self.v17_post("study_import", self._study_action("import", job),
                            cache="@study_status")
    # 人工审核（保留/删）。
    def _read_review(self, speak: bool = False, rows: bool = False):
        """读审核水位与待审清单。rows=True 时把清单一起带回来给审核窗。"""
        def work(cfg):
            app = str(L.APP_DIR)
            msgs = self.dialog_messages(cfg)
            pend = review.pending(app, cfg, msgs)
            until = review.watermark(app)
            batch = self._v17_int(cfg, "review_batch_size", 60)
            line = review.stat(app, cfg)
            out = {"text": line, "pending": len(pend),
                   "say": line if speak else "", "dur": 14.0}
            if rows:
                out["rows"] = [{k: it[k] for k in ("tag", "ts", "role", "label", "content")}
                               for it in pend[:batch]]
                out["watermark"] = until
                out["sig"] = "%d|%d" % (len(out["rows"]), int(until))
            return out
        return work

    def review_now(self, speak=False):
        if not self.v17_ready("review", "chatlog"):
            if speak:
                self.v17_voice("对话审核模块没带上: %s" % _V17.get("review", ""), 8)
            return False
        return self.v17_post("review", self._read_review(speak), cache="@review_status")

    def review_rows_now(self):
        """把待审清单推给审核窗(清单在后台线里读, 主线程只负责塞进队列)。"""
        if not self.v17_ready("review", "chatlog"):
            return False
        return self.v17_post("review_rows", self._read_review(rows=True),
                            cache="@review_status")

    def review_apply_now(self, drop, until):
        """应用审核结果: 没被留下的句子从对话日志里删掉, 派生索引一起忘掉, 水位推到此刻。

        这就是"人工审核后选择性保留, 未保留的即删去"那一条的落点: 删的是桌宠自己
        写的对话 TXT 和它自己建的 SQLite 索引, 用户盘上的原始文件一个字都不碰。
        """
        if not self.v17_ready("review", "chatlog"):
            self.v17_voice("对话审核模块没带上: %s" % _V17.get("review", ""), 8)
            return False

        def work(cfg):
            app = str(L.APP_DIR)
            r = review.apply(app, cfg, list(drop or []), float(until or time.time()))
            if not r.get("ok"):
                return {"text": "审核没落下去: %s" % (r.get("error") or "?"),
                        "say": "审核结果没落下去: %s" % (r.get("error") or "?")}
            line = review.stat(app, cfg)
            gone, kept = int(r.get("dropped") or 0), int(r.get("kept") or 0)
            pend = review.pending(app, cfg, self.dialog_messages(cfg))
            batch = self._v17_int(cfg, "review_batch_size", 60)
            out = {"text": line, "pending": len(pend),
                   "rows": [{k: it[k] for k in ("tag", "ts", "role", "label", "content")}
                            for it in pend[:batch]],
                   "watermark": review.watermark(app),
                   "say": "留下了 %d 句, 删掉 %d 句, 这之前的都算审过了" % (kept, gone)}
            out["sig"] = "%d|%d" % (len(out["rows"]), int(out["watermark"]))
            out["mood"] = (("review_dropped", "删掉 %d 句" % gone, gone) if gone
                           else ("review_saved", "留下 %d 句" % kept, kept))
            return out
        return self.v17_post("review_apply", work, cache="@review_status")

    def _ensure_review_panel(self):
        """审核窗按需起(和配置面板一个套路: 不开就不多占一个 tkinter 线程)。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._ensure_review_panel, 这里只留薄委托。
        return petrender._ensure_review_panel(self)

    def review_anchor(self):
        """审核窗贴在她右手边; 右边放不下就翻到左边, 最后夹进工作区。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.review_anchor, 这里只留薄委托。
        return petrender.review_anchor(self)

    def open_review(self):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.open_review, 这里只留薄委托。
        return petrender.open_review(self)

    def show_review(self):
        """菜单里那一项: 没开就开, 摊着就收起, 缩在任务栏里就先还原。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.show_review, 这里只留薄委托。
        return petrender.show_review(self)

    def hide_review(self):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.hide_review, 这里只留薄委托。
        return petrender.hide_review(self)

    def minimize_review(self):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.minimize_review, 这里只留薄委托。
        return petrender.minimize_review(self)

    def _review_got(self, data: dict):
        """后台读回来的待审清单先存着; 窗子开着且指纹变了才真推(推一次重画一次)。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._review_got, 这里只留薄委托。
        return petrender._review_got(self, data)

    def pump_review(self):
        """每帧收审核窗的按钮动作、把新清单推过去。不碰任何 tkinter 对象。"""
        self._v17_state()
        win = self.review_panel
        if win is None or not win.is_alive():
            return
        for act in win.pop_actions():
            try:
                if act[0] == "apply":
                    body = act[1] or {}
                    self.review_apply_now(list(body.get("drop") or []),
                                          float(body.get("until") or time.time()))
                elif act[0] == "error":
                    L.log("审核窗异常: %s" % (act[1],))
            except Exception as exc:  # noqa: BLE001
                L.log("审核窗动作处理失败: %r %r" % (act, exc))
    # ------------------------------------------------------------ 临时借一次公用 AI
    def _v17_int(self, cfg, key: str, default: int) -> int:
        """面板里的整数项取值: 缺失/写坏都退回默认, 别让一个读数把整块副业带崩。"""
        try:
            return int(cfg.get(key, default))
        except (TypeError, ValueError):
            return int(default)

    def temp_now(self, speak=False):
        """报一行"临时公用 AI 处理"此刻的口径(开没开/允许哪几样/要不要确认)。

        tempai.stat 只算配置, 不碰磁盘也不联网, 所以这条在主线程里直接吃。
        """
        self._v17_state()
        if tempai is None:
            self._v17_cache["@temp_status"] = "临时处理模块没带上"
            if speak:
                self.v17_voice(self._v17_cache["@temp_status"], 8)
            return False
        self._v17_cache["@temp_status"] = tempai.stat(self.cfg)
        if speak:
            self.v17_voice(self._v17_cache["@temp_status"], 12)
        return True

    def temp_pick_scope(self, cfg=None) -> str:
        """默认用他在面板里勾的第一样; 一个都没勾就用对话尾部。"""
        c = cfg or self.cfg
        try:
            allow = tempai.allowed_scopes(c)
        except Exception:  # noqa: BLE001
            allow = []
        if not allow:
            return "dialog"
        raw = c.get("temp_public_scopes")
        first = str(raw[0]) if isinstance(raw, (list, tuple)) and raw else ""
        return first if first in allow else allow[0]

    def temp_last_question(self) -> str:
        """从对话快照里往回找最后那句"他说的", 给 question/text 两个范围当料。"""
        rows = (self.snap or {}).get("rows") or []
        for role, txt, _ts in reversed(rows):
            if role == "user" and str(txt or "").strip():
                return str(txt).strip()
        return ""

    def temp_action(self):
        """菜单里那一项: 第一下只给他看"要发出去的是这些", 180 秒内第二下才真发。

        需求书 §6 的发送前确认就落在这儿: 桌宠从不擅自把东西递给公用 AI;
        结果也不自动进学习库、不进记忆抽取、不改成长阶段(三不进)。
        """
        if tempai is None:
            self.v17_voice("临时处理模块没带上: %s" % _V17.get("tempai", ""), 8)
            return False
        cfg = self.cfg
        if not tempai.enabled(cfg):
            self.v17_voice("临时借公用 AI 是关着的: 面板「临时」那一页先打开它", 10)
            return False
        armed = self._temp_arm
        if armed and time.time() - float(armed[0]) < 180.0:
            self._temp_arm = None
            return self.temp_run_now(str(armed[1]), str(armed[2]))
        return self.temp_preview_now()

    def temp_preview_now(self, scope: str = "", text: str = "") -> bool:
        """发之前先给他看一眼要发什么(摘要 + 脱敏结果), 同时把手上这一记标成"预备"。"""
        scope = scope or self.temp_pick_scope()
        text = text or ("" if scope == "dialog" else self.temp_last_question())
        self._temp_arm = (time.time(), scope, text)

        def work(cfg):
            pf = tempai.preflight(str(L.APP_DIR), cfg, scope, text)
            body = tempai.preview_text(pf)
            L.log("临时处理预备(%s):\n%s" % (scope, body))
            head = " ".join(body.split("\n")[0].split()) or "要发的东西准备好了"
            return {"text": "预备: %s" % head[:60],
                    "say": "第一下只是给你看要发什么, 再点一次才算确认 (%s)" % head}
        return self.v17_post("temp_preview", work, cache="@temp_status")

    def temp_run_now(self, scope: str = "", text: str = "") -> bool:
        """确认过的这一次临时处理: 过 temp 闸门, 只发最小的一条, 回完就算完。"""
        armed = self._temp_arm or (0.0, "", "")
        scope = scope or str(armed[1] or self.temp_pick_scope())
        text = text or str(armed[2] or
                           ("" if scope == "dialog" else self.temp_last_question()))
        self._temp_arm = None

        def work(cfg):
            r = tempai.run(str(L.APP_DIR), cfg, scope, text, confirmed=True)
            if r.get("ok"):
                reply = str(r.get("reply") or "").strip()
                L.log("临时处理(%s)回话: %s" % (scope, reply[:400]))
                return {"text": "临时处理完了(%s): %s" % (scope, reply[:60]),
                        "say": reply[:60] or "它没回话", "dur": 14.0,
                        "mood": ("borrowed_out", scope, None)}
            if r.get("confirm_required"):
                return {"text": "还要再确认一次", "say": "这一步还差点确认, 再点一次菜单"}
            return {"text": "临时处理没成[%s]: %s" % (r.get("stage") or "?",
                                                    r.get("error") or "?"),
                    "say": "刚才那次没成: %s" % (r.get("error") or "不知道哪儿断了")}
        return self.v17_post("temp_run", work, cache="@temp_status")

    # ------------------------------------------------------ 戳一戳: 照此刻现编一句(v18)
    def _pokeai_gate(self, cfg, now: float) -> bool:
        """这一戳能不能去现编: 开关开着 / 冷却过了 / 这个钟点还没说满。

        主线程里只算这三个数, 一次磁盘都不碰, 一次网络都不发。
        """
        if pokeai is None or not pokeai.enabled(cfg):
            return False
        if now < self._pokeai_next_ask:
            return False
        hour = int(now // 3600)
        if hour != self._pokeai_hour_stamp:
            self._pokeai_hour_stamp = hour
            self._pokeai_hour_count = 0
        return self._pokeai_hour_count < pokeai.max_per_hour(cfg)

    def pokeai_offer(self, cfg, now: float) -> bool:
        """现编不成时从本子里挑一句旧话顶上来(还记得越牢越容易被再提起)。

        说出口的同时把这句重新记牢 —— 记账仍在那根后台线里做, 不在这一下里数磁盘。
        """
        if pokeai is None or not pokeai.reuse_saved(cfg) or not self._pokeai_cache:
            return False
        try:
            e = pokeai.choose_saved(self._pokeai_cache, cfg, now, random)
            text = str((e or {}).get("text") or "").strip()
        except Exception as exc:  # noqa: BLE001
            L.log("旧话顶上失败: %r" % (exc,))
            return False
        if not text:
            return False
        self.v17_post("pokeai_reinforce", self._pokeai_reinforce_job(text),
                      cache="@pokeai_status")
        self.say(text, pokeai.say_seconds(cfg))
        return True

    def pokeai_ask(self, local: str = "", now=None, force: bool = False) -> bool:
        """他戳一下: 连着 CC Switch 就照此刻的真实环境现编一句, 活儿全交后台线。

        返回 False = 这一下和 v13~v17 完全一样(她应那句本地台词), 一个字都没改;
        返回 True  = 现编已经在路上, 本地句要不要先应一声由这儿顺手办掉。
        """
        self._v17_state()
        cfg = self.cfg
        if pokeai is None or not pokeai.enabled(cfg):
            return False
        if self.chat is None:
            return False          # 那张嘴没带上就照旧: 只应这句本地台词, 不多问
        n = time.time() if now is None else float(now)
        if not force and not self._pokeai_gate(cfg, n):
            return self.pokeai_offer(cfg, n)
        if not self.v17_post("pokeai", self._pokeai_scene_job(local), cache="@pokeai_status"):
            return self.pokeai_offer(cfg, n)
        self._pokeai_next_ask = n + pokeai.cooldown_sec(cfg)
        self._pokeai_hour_count += 1
        if local and not cfg.get("pokeai_replace"):
            self.say(local, 4.0)          # 先应一声, 现编那句一会儿从后台回来
        return True

    def _pokeai_speak(self, env: str, tail: str = "", local: str = "", at=0.0) -> bool:
        """把探到的"此刻"写成条子, 交给那张唯一的嘴现编一句。返回有没有真发出去。

        条子(pokeai.poke_topic)上写着四个开关: allow=不吃那两个总开关, bare=不占
        对话状态机(他戳完立刻提问不会被告知在忙), record=不进对话日志/学习/成长,
        tight=只收成一句(气泡长了会撑大画布, 她就被推得挪位)。
        """
        if pokeai is None or self.chat is None:
            return False
        return self._speak_now(pokeai.poke_topic(self.cfg, env, tail, local, at))

    def _pokeai_land(self, topic: dict, snap: dict):
        """戳一戳那句落地: 有现编就念现编, 没成才按"替换本地句"的口径决定念不念。

        开口在主线程(只是把话送进气泡), 记本子和推遗忘曲线仍在那根后台线里。
        这句不进对话日志、不计入搭话次数、也不改她的搭话节拍(见 _pro_land 的分流)。
        """
        text = str(snap.get("text") or "").strip()
        local = str(topic.get("fallback") or "").strip()
        if text:
            self.v17_voice(text, pokeai.say_seconds(self.cfg))
        elif local and bool(self.cfg.get("pokeai_replace")):
            self.v17_voice(local, 4.0)
        why = "" if text else str(snap.get("error") or "模型没给话")
        self.v17_post("pokeai_note",
                      self._pokeai_note_job(text, str(topic.get("material") or ""),
                                            topic.get("at"), why),
                      cache="@pokeai_status")
        L.log("戳一戳现编: %s" % (text[:60] if text else "没成(%s)" % why[:40]))
        self.dirty = True

    def _pokeai_weather(self) -> str:
        """从见闻那本里捞"外面天气"那一条 —— 只有后台线能调它(它要读一次 TXT)。

        wttr.in 回的是带 HTML 标记的一长串, 洗成能读的短句由 pokeai.clean_weather 做。
        """
        try:
            got = self.digest_read()
            for bucket in ("machine", "user"):
                for it in got.get(bucket) or []:
                    if str(it.get("kind") or "") == "weather":
                        return str(it.get("title") or "")
        except Exception as exc:  # noqa: BLE001
            L.log("戳一戳取天气失败: %r" % (exc,))
        return ""

    def _pokeai_rows(self) -> list:
        """对话快照里的 (角色, 话, 时间) 换成 pokeai 认的形状, 只为"要不要多带一句".

        pokeai_send_recent 关着(默认就是关的)时 recent_tail 直接回空串, 等于一个字不带。
        """
        rows = []
        for it in ((self.snap or {}).get("rows") or []):
            try:
                role, txt, _ts = it
            except (TypeError, ValueError):
                continue
            rows.append({"who": "他" if role == "user" else "她", "text": str(txt or "")})
        return rows

    def _pokeai_scene(self, cfg, now=None) -> str:
        """拼"此刻"这一段要发出去的话: 传感器 + 见闻里的天气 + 她自己的心情。

        只有后台线能调; 里面只有状态, 没有他说过的任何一句话(需求书 §6 最小信息)。
        """
        n = pokeai.now_time() if now is None else float(now)
        try:
            smp = senses.sample(codex_up=self.codex_up, slow=True)
        except Exception as exc:  # noqa: BLE001
            L.log("戳一戳取环境失败: %r" % (exc,))
            smp = {}
        mood_label = ""
        if self.mood is not None:
            try:
                mood_label = self.mood.label(n)
            except Exception:  # noqa: BLE001
                mood_label = ""
        return pokeai.env_text(cfg, smp, self._pokeai_weather(), mood_label,
                               self.codex_up, n)

    def _pokeai_reinforce_job(self, text: str):
        """后台线: 同一句重新讲了一遍 -> 本子里那条的时间戳挪到现在、分量加一点。"""
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            entries = pokeai.read_entries(path, cfg)
            kept, hit = pokeai.reinforce(entries, text, cfg)
            if hit:
                ok, why = pokeai.write_entries(path, kept, cfg)
                note = "这句我重新记牢了" if ok else "记牢没落盘: %s" % (why or "写不动")
            else:
                note = "本子里没有这句, 一个字都没动"
            size = pokeai.size_kb(path)
            return {"text": pokeai.status_line(cfg, path, kept, note, size=size),
                    "size": size, "lines": list(kept), "note": note}
        return work

    def _pokeai_scene_job(self, local: str = ""):
        """后台线: 只探"此刻"再读一遍本子, 一个请求都不发 —— 现编交给那张嘴。

        带回来的 scene 由 _v17_apply 交给 _pokeai_speak 写成条子; 真正说出口的那句
        一会儿从 pump_proactive_reply 收货, 再交 _pokeai_land 记进本子。
        """
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            now = pokeai.now_time()
            env = self._pokeai_scene(cfg, now)
            tail = pokeai.recent_tail(cfg, self._pokeai_rows())
            entries = pokeai.read_entries(path, cfg)
            size = pokeai.size_kb(path)
            note = "照此刻问了一句, 等她自己组织语言"
            return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                    "size": size, "lines": list(entries), "note": note,
                    "scene": {"env": env, "tail": tail, "local": local, "at": now}}
        return work

    def _pokeai_note_job(self, text: str, env: str = "", at=None, why: str = ""):
        """后台线: 把她现编成的那句记进本子, 顺手按遗忘曲线往前推一格。

        text 为空 = 这句没现编成(闸门不通/模型没给话), 只把为什么记一笔;
        面板里"写进台词本"关着时一个字都不落盘 —— 这句只在气泡里说了一遍。
        """
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            now = float(at) if at else pokeai.now_time()
            entries = pokeai.read_entries(path, cfg)
            size = pokeai.size_kb(path)
            if not text:
                note = "没现编成: %s" % str(why or "不知道哪儿断了")[:40]
                return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                        "size": size, "lines": list(entries), "note": note}
            if not pokeai.want_write(cfg):
                note = "本子关着, 这句只在气泡里说了一遍"
                return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                        "size": size, "lines": list(entries), "note": note,
                        "mood": ("borrowed_out", "照着此刻现编的一句", None)}
            dup = pokeai.is_duplicate(entries, text, cfg, now)
            if dup is not None:
                entries, _ = pokeai.reinforce(entries, dup["text"], cfg, now)
                ok, why2 = pokeai.write_entries(path, entries, cfg)
                note = ("这句她本来就记得, 又记牢了一点" if ok
                        else "记牢没落盘: %s" % (why2 or "写不动"))
            else:
                ok, why2, entries = pokeai.append_entry(
                    path, pokeai.make_entry(text, env, now), cfg)
                note = ("记进本子第%d条" % pokeai.count(entries) if ok
                        else "本子没写成: %s" % (why2 or "装不下了"))
            size = pokeai.size_kb(path)
            kept, dropped = pokeai.decay(entries, cfg, now, size)
            if dropped is not None:
                ok2, why3 = pokeai.write_entries(path, kept, cfg)
                if ok2:
                    entries, size = kept, pokeai.size_kb(path)
                    note = "%s 顺手忘掉「%s」" % (
                        note, pokeai.one_line(dropped.get("text"), 14))
                else:
                    note = "%s 想忘一条没写成: %s" % (note, why3 or "写不动")
            return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                    "size": size, "lines": list(entries), "note": note,
                    "mood": ("borrowed_out", "照着此刻现编的一句", None)}
        return work

    def poll_pokeai(self):
        """台词本自己的节拍: 到点把遗忘曲线往前推一格(一格最多只忘一条)。

        挂在 poll_v17 的尾巴上, 和读数同一个节流思路: 没到点直接返回, 到了也只扔后台。
        """
        if pokeai is None:
            return
        self._v17_state()
        now = time.time()
        if now < self._pokeai_next_sweep:
            return
        self._pokeai_next_sweep = now + pokeai.sweep_minutes(self.cfg) * 60.0
        self.v17_post("pokeai_sweep", self._pokeai_sweep_job(), cache="@pokeai_status")

    def _pokeai_sweep_job(self):
        """后台线: 按曲线走一格, 真到遗忘线才动本子, 没到就只把读数刷新一遍。"""
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            entries = pokeai.read_entries(path, cfg)
            size = pokeai.size_kb(path)
            kept, dropped = pokeai.decay(entries, cfg, pokeai.now_time(), size)
            note = "到点把曲线往前推了一格, 还没到遗忘线"
            if dropped is not None:
                ok, why = pokeai.write_entries(path, kept, cfg)
                if ok:
                    entries, size = kept, pokeai.size_kb(path)
                    note = "顺手忘掉「%s」, 本子里还剩 %d 条" % (
                        pokeai.one_line(dropped.get("text"), 14), pokeai.count(kept))
                else:
                    note = "想忘一条没写成: %s" % (why or "写不动")
            return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                    "size": size, "lines": list(entries), "note": note}
        return work

    def _pokeai_forget_job(self):
        """后台线: 手工替她忘掉此刻分数最低的那一句(面板和菜单上那一下)。"""
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            entries = pokeai.read_entries(path, cfg)
            live = [e for e in entries if pokeai.is_text(e)]
            if not live:
                size = pokeai.size_kb(path)
                note = "本子里没有可忘的一句"
                return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                        "size": size, "lines": list(entries), "note": note,
                        "say": "本子里还空着, 没什么可忘的"}
            now = pokeai.now_time()
            worst = min(live, key=lambda e: pokeai.effective(e, cfg, now))
            kept = [e for e in entries if e is not worst]
            ok, why = pokeai.write_entries(path, kept, cfg)
            size = pokeai.size_kb(path)
            rows = kept if ok else entries
            note = ("放下了「%s」" % pokeai.one_line(worst.get("text"), 20) if ok
                    else "这一条我忘不掉: %s" % (why or "写不动"))
            return {"text": pokeai.status_line(cfg, path, rows, note, size=size),
                    "size": size, "lines": list(rows), "note": note,
                    "say": ("这句我先放下了" if ok
                            else "这一条我忘不掉: %s" % (why or "写不动"))}
        return work

    def pokeai_forget_now(self) -> bool:
        """点一下忘掉一句: 真动手在那根后台线里, 这儿只负责把活儿扔出去。"""
        self._v17_state()
        if pokeai is None:
            self.say("戳一戳模块没带上, 忘了什么本子也说不上", 6)
            return False
        return self.v17_post("pokeai_forget", self._pokeai_forget_job(),
                             cache="@pokeai_status")

    def _pokeai_env_job(self):
        """后台线: 把"将要发给 AI 的那段此刻"原样报一行, 让他看清发出去的是什么。"""
        def work(cfg):
            path = pokeai.path_for(str(L.APP_DIR), cfg)
            env = self._pokeai_scene(cfg)
            entries = pokeai.read_entries(path, cfg)
            size = pokeai.size_kb(path)
            note = "要发出去的就是这些: %s" % pokeai.one_line(env, 40)
            return {"text": pokeai.status_line(cfg, path, entries, note, size=size),
                    "size": size, "lines": list(entries), "note": note,
                    "say": "我此刻看到的是: %s" % env[:36]}
        return work

    def pokeai_now(self, speak=False):
        """报一行"台词本此刻"的读数: 只从手里的缓存算, 不为这一行数一次磁盘。"""
        self._v17_state()
        if pokeai is None:
            self._v17_cache["@pokeai_status"] = "戳一戳模块没带上: %s" % (
                _V17.get("pokeai") or "原因不明")
            if speak:
                self.v17_voice(self._v17_cache["@pokeai_status"], 12)
            return False
        try:
            line = pokeai.status_line(self.cfg,
                                      pokeai.path_for(str(L.APP_DIR), self.cfg),
                                      self._pokeai_cache, self._pokeai_last_err,
                                      size=self._pokeai_size)
        except Exception as exc:  # noqa: BLE001
            line = "台词本读数算不出来: %r" % (exc,)
        self._v17_cache["@pokeai_status"] = line
        if speak:
            self.v17_voice(line, 12)
        return True

    def _pokeai_worst_text(self) -> str:
        """面板上"忘掉「…」"那颗按钮的字: 只从缓存里挑分数最低那句, 不碰磁盘。"""
        if pokeai is None or not self._pokeai_cache:
            return ""
        try:
            now = time.time()
            live = [e for e in self._pokeai_cache if pokeai.is_text(e)]
            if not live:
                return ""
            worst = min(live, key=lambda e: pokeai.effective(e, self.cfg, now))
            return pokeai.one_line(worst.get("text"), 14)
        except Exception:  # noqa: BLE001
            return ""

    def pokeai_open_now(self) -> bool:
        """右键菜单/面板: 用默认编辑器打开那本 TXT, 让他直接看到、也能自己动手删。"""
        self._v17_state()
        if pokeai is None:
            self.say("戳一戳模块没带上, 本子还打不开", 6)
            return False
        p = pokeai.path_for(str(L.APP_DIR), self.cfg)
        try:
            pokeai.ensure_file(p, self.cfg)
            import os
            os.startfile(str(p))
            L.log("打开台词本: %s" % p)
            return True
        except Exception as exc:  # noqa: BLE001
            L.log("打开台词本失败: %r" % (exc,))
            self.say("打不开台词本: %r" % (exc,), 6)
            return False

    def pokeai_ipc(self, body: str) -> str:
        """IPC 的 POKEAI 子命令: stat / now / dump N / ask / sweep / forget / open / env。

        除了扔后台的那几个, 全部只吃手里的缓存 —— 数条数、读 TXT 都不在主线程里做。
        """
        if pokeai is None:
            return "NOPART %s" % (_V17.get("pokeai") or "模块没带上")
        verb, _, rest = (body or "").strip().partition(" ")
        verb = verb.strip().casefold()
        cfg = self.cfg
        if verb in ("", "stat", "status"):
            return "OK " + self.v17_read("pokeai")
        if verb == "now":
            self.pokeai_now(speak=True)
            return "OK " + self._v17_cache.get("@pokeai_status", "")
        if verb == "dump":
            try:
                n = max(1, int((rest or "10").strip()))
            except ValueError:
                n = 10
            return "OK " + " || ".join(pokeai.dump_lines(self._pokeai_cache, n, cfg))[:900]
        if verb == "ask":
            return "OK asked=%s" % self.pokeai_ask("", force=True)
        if verb == "sweep":
            self._pokeai_next_sweep = 0.0
            self.poll_pokeai()
            return "OK swept"
        if verb == "forget":
            return "OK forgot=%s" % self.pokeai_forget_now()
        if verb == "open":
            return "OK opened=%s" % self.pokeai_open_now()
        if verb == "env":
            return "OK posted=%s" % self.v17_post("pokeai_env", self._pokeai_env_job(),
                                                 cache="@pokeai_status")
        return "?"
    # ------------------------------------------------------------------ 面板动作
    def v17_panel_action(self, key: str) -> bool:
        """面板上那 12 个"点一下她去动一下"的按钮都从这儿分派(耗时的一律走后台)。"""
        self._v17_state()          # 替身对象也要过得去: 现场按需补齐
        if key == "@route_status":
            self.route_now(speak=True)
        elif key == "@route_recheck":
            self.route_now(speak=True, force=True)
        elif key == "@memory_status":
            self.memory_now(speak=True)
        elif key == "@memory_decay":
            self.memory_now(speak=True, mode="decay")
        elif key == "@memory_rebuild":
            self.memory_now(speak=True, mode="rebuild")
        elif key == "@quota_status":
            self.quota_now(speak=True)
        elif key == "@compress_run":
            self.quota_now(speak=True, compress=True)
        elif key == "@study_status":
            self.study_now(speak=True)
        elif key == "@study_start":
            (self.study_cancel_now() if self._v17_study_running else self.study_start_now())
        elif key == "@study_cancel":
            self.study_cancel_now()
        elif key == "@review_status":
            self.review_now(speak=True)
        elif key == "@review_open":
            self.show_review()
        elif key == "@temp_status":
            self.temp_now(speak=True)
        elif key == "@temp_run":
            self.temp_action()
        elif key == "@pokeai_status":
            self.pokeai_now(speak=True)
        elif key == "@pokeai_ask":
            self.pokeai_ask("", force=True)     # 面板上那一行点一下: 照此刻问一句
        elif key == "@pokeai_forget":
            self.pokeai_forget_now()            # 手工替她忘一条: 只丢分数最低那句
        elif key == "@pokeai_open":
            self.pokeai_open_now()              # 用默认编辑器打开那本 TXT
        else:
            return False
        return True

    # ------------------------------------------------------------ 二维配置面板
    def _ensure_panel(self):
        """面板第一次用到才起 tkinter, 不打开就不多占一个线程(和输入条一个套路)。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender._ensure_panel, 这里只留薄委托。
        return petrender._ensure_panel(self)

    def char_screen(self):
        """立绘此刻在屏幕上的方块 (x, y, w, h)。

        home 是整块画布的左上角: 气泡一宽、一长, 画布就往左往上撑, home 跟着挪,
        而人不动(v16 实测: 画布 159x275@(1761,745) 与 226x322@(1694,698) 两种读数,
        立绘屏幕位置都是 (1781,775))。所以凡是要"贴着她"的东西都得加 layout 的偏移。
        """
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.char_screen, 这里只留薄委托。
        return petrender.char_screen(self)

    def panel_anchor(self):
        """面板贴在立绘左手边; 左边放不下就挪到右边, 最后夹进工作区里。

        用 char_screen() 而不是 home: 拿 home 定位的话, 她气泡一长, 同一个入口
        三次开面板就落三个地方(补丁五实机抓到 723 / 656 / 596 三个读数)。
        """
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.panel_anchor, 这里只留薄委托。
        return petrender.panel_anchor(self)

    def panel_snapshot(self):
        """整份现值(单向): 面板从不回头读 self.cfg, 只看这张快照。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.panel_snapshot, 这里只留薄委托。
        return petrender.panel_snapshot(self)

    def push_panel_snapshot(self, panel):
        """快照和上次不一样才回灌, 别每帧往面板里塞一遍。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.push_panel_snapshot, 这里只留薄委托。
        return petrender.push_panel_snapshot(self, panel)

    def open_panel(self):
        """打开面板(已经开着就重新贴一次位置), 起不来只说一句, 绝不崩。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.open_panel, 这里只留薄委托。
        return petrender.open_panel(self)

    def show_panel(self):
        """菜单里那一项: 没开就开, 摊着就收起, 缩在任务栏里就先还原。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.show_panel, 这里只留薄委托。
        return petrender.show_panel(self)

    def minimize_panel(self):
        """缩进任务栏(补丁五)。面板逻辑上仍开着, 现值继续对表, 所以指纹不清。"""
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.minimize_panel, 这里只留薄委托。
        return petrender.minimize_panel(self)

    def hide_panel(self):
        # RXH@2026 v25: 拆分第三刀 —— 实现搬进 petrender.hide_panel, 这里只留薄委托。
        return petrender.hide_panel(self)

    def cfg_voice(self, key, value):
        """她对自己刚被改掉的设置哼一句: 开关看方向, 密文不念出来, 别写成日志腔。"""
        name = configui.NAME_OF.get(key, key)
        kind = configui.KIND_OF.get(key, "")
        if kind == "secret":
            return "密钥我收好了, 不会念出来的。"
        if isinstance(value, bool):
            return ("「%s」开上了, 我记着。" % name) if value else ("「%s」先收着吧。" % name)
        if isinstance(value, (int, float)):
            return "「%s」调到 %s, 这样舒服些。" % (name, configui.brief(value))
        text = str(value).strip()
        if not text:
            return "「%s」清空了, 剩下的我自己看着办。" % name
        return "「%s」改成 %s 啦。" % (name, text if len(text) <= 16 else text[:16] + "…")

    def apply_setting(self, key, value):
        """面板改了一项设置: 认得的键落盘 + 当场生效 + 她哼一句。"""
        if configui is None or key.startswith("@") or key not in configui.NAME_OF:
            L.log("面板传来不认识的设置项, 已忽略: %s" % key)
            return
        if not self.commit_cfg({key: value}):
            return
        if key in ("chat_hotkey", "chat_hotkey_fallbacks",
                   "detail_hotkey", "detail_hotkey_fallbacks", "hide_hotkey", "hide_hotkey_fallbacks"):
            self._bind_hotkey()
            if self._show_conflict():
                return                       # 热键当场重绑, 不用重启
        elif key == "life_mode":
            self._rest_until = 0
            self._pass_until = 0
        elif key == "chat_show":
            self.card_pinned = None                   # 面板是事实源: 改了常驻就松开手动锁
        elif key == "only_when_codex_running":
            self.codex_up = True
            self.win.set_visible(not self.manual_hidden)
        elif key in ("db_path", "app_type", "refresh_seconds"):
            self.refresh_evt.set()                    # 用量的口径变了, 立刻重算
        elif key.startswith("digest_"):
            self.digest_evt.set()                     # 话题源/城市变了, 重新抓一轮
        elif key == "pokeai_file_name":               # 换了本子: 手里的旧条目立刻作废
            self._pokeai_cache = []
            self._pokeai_size = 0.0
            self._pokeai_next_sweep = 0.0             # 下一轮(马上)就照新本子重读一遍
        if key.startswith('daily_'):
            self.say(self.routine.status() if key!='daily_interest' else self.routine.interest(),5.0)
            return
        self.say(self.cfg_voice(key, value), 4.0)

    def run_panel_action(self, key):
        """面板上「她替你去动系统」的那几行: 开机自启 / 换对话模型。"""
        if configui is None:
            return
        if key == configui.KEY_AUTOSTART:
            want = not L.autostart_enabled()
            L.set_autostart(want)
            L.log("开机自启 -> %s" % ("开" if want else "关"))
            self.say(("以后一开机我就自己来找你。" if want else "好, 这次等你叫我。"), 5.0)
        elif key == "chat_model":
            self.pick_next_model()                    # 模型列表要问代理, 这里只换
        elif self.v17_panel_action(key):
            return                                    # 副业那 14 行: 点一下她动一下(v17)
        else:
            L.log("面板传来不认识的动作: %s" % key)

    def pump_config(self):
        """每帧收面板的改动、把现值回灌过去。全程不阻塞, 也不碰 tkinter 对象。"""
        panel = self.panel
        if panel is None or not panel.is_alive():
            return
        for ch in panel.pop_changes():
            try:
                if ch[0]=="home40":
                    life.home.action(self,ch[1])
                elif ch[0]=="book39":
                    if ch[1]==78:
                        self.docstudy_now()
                    elif ch[1]==79:
                        self.open_study_note()
                elif ch[0] == "work":
                    if not self.work38.update(*ch[1:]):
                        self._panel_sig = ""
                        self.say(self.work38.error or "进度未保存，请检查任务名称或目录写入权限。",6)
                elif ch[0] == "set":
                    self.apply_setting(ch[1], ch[2])
                elif ch[0] == "run":
                    self.run_panel_action(ch[1])
                else:
                    L.log("配置面板异常: %s" % ch[1])
            except Exception as exc:  # noqa: BLE001
                L.log("面板改动处理失败: %s %s" % (ch[0], type(exc).__name__))
        if panel.is_open():
            self.push_panel_snapshot(panel)
        else:
            self._panel_sig = ""

    # ------------------------------------------------------------------ 菜单
    def popup(self):
        """一维右键菜单(v15): 只留点一下就立刻执行的动作, 设置全搬进二维面板。"""
        # RXH@2026 v23: 拆分第二刀 —— 一维右键菜单整段搬进 petevents.popup(菜单项表与 cmd 分派表一字未动), 这里只留薄委托。
        return petevents.popup(self)

    # ------------------------------------------------------------------- IPC
    def _read_line(self, conn, limit: int = 4096) -> str:
        """读一行命令。原来一次 recv(64) 就够了, 现在要装得下一整句话。"""
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents._read_line, 这里只留薄委托。
        return petevents._read_line(self, conn, limit)

    def _ipc_reply(self, conn, text: str):
        # RXH@2026 v23: 拆分第二刀 —— 实现搬进 petevents._ipc_reply, 这里只留薄委托。
        return petevents._ipc_reply(self, conn, text)

    def pump_ipc(self):
        # RXH@2026 v23: 拆分第二刀 —— IPC 泵整段搬进 petevents.pump_ipc(命令分派表一字未动), 这里只留薄委托。
        return petevents.pump_ipc(self)

    def review_ipc(self, body: str) -> str:
        """IPC 的 REVIEW 子命令: stat / rows / open / hide / min / drop <tag...>。

        drop 只删桌宠自己写的对话 TXT 里那几句 + 她自己的 SQLite 记忆,
        他盘上的原始文件一个字节都不碰(需求书 §5 只读硬约束)。
        """
        if not self.v17_ready("review", "chatlog"):
            return "NOPART %s" % (_V17.get("review") or _V17.get("chatlog") or "")
        verb, _, rest = (body or "").strip().partition(" ")
        verb = verb.strip().casefold()
        app = str(L.APP_DIR)
        if verb in ("", "stat", "status"):
            return "OK " + review.stat(app, self.cfg)
        if verb == "rows":
            rows = review.pending(app, self.cfg, self.dialog_messages(self.cfg))
            return "OK pending=%d %s" % (
                len(rows), " || ".join("%s[%s] %s" % (r["tag"], r["role"], r["content"][:40])
                                       for r in rows[:10]))[:900]
        if verb == "open":
            return "OK review=%s" % ("alive" if self.open_review() else "none")
        if verb == "hide":
            self.hide_review()
            return "OK"
        if verb == "min":
            self.minimize_review()
            return "OK"
        if verb == "drop":
            tags = [t for t in rest.split(",") if t.strip()]
            if not tags:
                return "NO 没给 tag"
            self.review_apply_now(tags, time.time())
            return "OK dropped=%d" % len(tags)
        return "?"

    def last_chat_line(self) -> str:
        """给 IPC 客户端读最近一条对话结果(命令行 / 脚本验证用)。"""
        if self.chat is None:
            return "NOCHAT %s" % (_CHAT_WHY or "")
        snap = self.chat.snapshot()
        rows = snap.get("rows") or []
        if snap.get("state") == chat.STATE_THINKING:
            return "THINKING"
        if snap.get("state") == chat.STATE_ERROR:
            return "ERR %s" % (snap.get("error") or "")
        for role, txt, _ts in reversed(rows):
            if role == "assistant":
                return "OK %s" % txt.replace("\n", " / ")
        return "EMPTY"

    def quit(self):
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        anch = self.char_anchor
        if anch is not None:
            self.cfg["anchor"] = [int(anch[0]), int(anch[1])]
            # pos 存"安静版画布原点", 下次开机没卡片时她就在同一个地方
            self.cfg["pos"] = [int(v) for v in (self.quiet_home or self.home)]
        else:
            self.cfg["pos"] = [int(self.home[0]), int(self.home[1])]
        try:                                  # 她带着这份心情下次再见你
            if self.mood is not None:
                self.mood.save()
        except Exception as exc:  # noqa: BLE001
            L.log("心情落盘失败: %r" % (exc,))
        try:                                  # RXH@2026 v26: 她的饱腹和好感也带走
            if getattr(self, "raiser", None) is not None:
                self.raiser.save()
        except Exception as exc:              # noqa: BLE001
            L.log("养成存档落盘失败: %r" % (exc,))
        try:                                  # RXH@2026 v27: 提醒和小结的账本也带走
            for attr in ("reminders", "recap"):
                obj = getattr(self, attr, None)
                if obj is not None:
                    obj.save()
        except Exception as exc:              # noqa: BLE001
            L.log("v27 存档落盘失败: %r" % (exc,))
        try:                                  # RXH@2026 v26: 关掉在飞的音效线程
            if getattr(self, "sfx", None) is not None:
                self.sfx.close()
        except Exception:                     # noqa: BLE001
            pass
        L.save_settings(self.cfg)
        with contextlib.suppress(OSError):
            (L.APP_DIR / "pet.disabled").write_text("quit by user\n", encoding="utf-8")
        self.stop_evt.set()
        self.refresh_evt.set()
        if self.bar is not None:            # tkinter 必须在它自己的线程里拆干净
            try:
                self.bar.close()
            except Exception as exc:  # noqa: BLE001
                L.log("输入条关闭异常: %r" % (exc,))
        if self.panel is not None:          # 配置面板是第二个 Tk 线程, 一样要收线
            try:
                self.panel.close()
            except Exception as exc:  # noqa: BLE001
                L.log("配置面板关闭异常: %r" % (exc,))
        if self.review_panel is not None:   # 审核窗是第三个 Tk 线程, 不收干净就 Tcl_AsyncDelete
            try:
                self.review_panel.close()
            except Exception as exc:  # noqa: BLE001
                L.log("审核窗关闭异常: %r" % (exc,))
        if self.chat is not None:
            try:
                self.chat.save_history()
            except Exception as exc:  # noqa: BLE001
                L.log("对话记录保存失败: %r" % (exc,))
        try:
            self.win.on_closed = None      # 防止 WM_CLOSE 再次回调 quit
            if self.win.hwnd:
                self.win.destroy()
        except Exception:  # noqa: BLE001
            pass


# ============================================================================ main
def main():
    sock = L.acquire_singleton()
    if sock is None:
        L.wake_pet()
        return
    pet = None
    try:
        pet = Pet(sock)
        L.write_pid()
        L.log("桌宠已启动 (pid=%d, scale=%.2f) · v40.7 四季家园" % (os_pid(), pet.scale))
        L.trim_log(pet.cfg)      # 日志按 log_keep_days 瘦身: 她在跑, 所以由她动笔
        try:
            pet.report = ccusage.read_usage(
                pet.cfg.get("db_path") or ccusage.DEFAULT_DB_PATH,
                hours=24, app_type=pet.cfg.get("app_type", "all"))
            pet.prev_total = pet.report.total_tokens if pet.report.ok else None
            pet.dirty = True
        except Exception as exc:  # noqa: BLE001
            L.log("首次读取失败: %r" % (exc,))
        pet.start_worker()
        wl.run_message_loop(pet.win, tick_ms=80)
    except Exception as exc:  # noqa: BLE001
        L.log("桌宠异常退出: %r" % (exc,))
        raise
    finally:
        L.clear_pid()
        with contextlib.suppress(OSError):
            L.MENU_PATH.unlink()
        with contextlib.suppress(OSError):
            sock.close()


def os_pid():
    import os
    return os.getpid()


if __name__ == "__main__":
    main()
