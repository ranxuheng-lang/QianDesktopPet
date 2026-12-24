# -*- coding: utf-8 -*-
"""桌宠的公共工具: 设置、单实例、进程探测、开机自启、后台拉起。"""
from __future__ import annotations

import glob
import json
import os
import re
import ctypes
import socket
import subprocess
import sys
import time
from pathlib import Path
import contextlib

APP_DIR = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, 'frozen', False))   # PyInstaller 冻结版 = 免 Python 的 exe
EXE_PATH = Path(sys.executable).resolve() if FROZEN else None
if FROZEN:
    APP_DIR = EXE_PATH.parent
ASSET_DIR = APP_DIR / "assets"
SETTINGS_PATH = APP_DIR / "settings.json"
LOG_PATH = Path(os.environ.get("QIAN_PET_LOG") or (APP_DIR / "pet.log"))
LOCK_PORT = 47843
if FROZEN and not ASSET_DIR.exists():        # 外置素材被挪走时退回 exe 内置的那份
    _inner = Path(getattr(sys, '_MEIPASS', '')) / 'assets'
    if _inner.exists():
        ASSET_DIR = _inner
PID_PATH = APP_DIR / "pet.pid"           # 桌宠自己的 pid, 卡死时看门狗靠它定位
LAST_START_RC = None                 # 最近一次 start_pet 看到的子进程退出码(忠实透传, 不改 bool 返回值)
MENU_PATH = APP_DIR / "pet.menu"         # 右键菜单打开中(模态循环不响应 IPC), 别误判成卡死
# ---------------------------------------------------------------------------
# RXH@2026 安全铁闸 —— 凡涉及密钥/密码/凭据的请求一律禁止(写死, 不可配置, 不可关闭);
# 凭据落盘按国密做: SM4-CBC 加密 + SM3 完整性标签, 主密钥走 DPAPI, 不进 exe。
# 三块都可缺: 缺了桌宠照样跑, 但闸门绝不放开 —— 判定模块不可用一律按"拒绝"处理。
# ---------------------------------------------------------------------------
try:
    import secretguard as SG
except Exception:                                   # noqa: BLE001
    SG = None
try:
    import secpolicy as SP
except Exception:                                   # noqa: BLE001
    SP = None
try:
    import gmstore as GM
except Exception:                                   # noqa: BLE001
    GM = None

SEC_REFUSAL = ""
for _m in (SG, SP):
    if _m is not None:
        SEC_REFUSAL = getattr(_m, "HARD_REFUSAL", "") or getattr(_m, "REFUSAL", "") or ""
    if SEC_REFUSAL:
        break
if not SEC_REFUSAL:
    SEC_REFUSAL = ("这个我不做 —— 密钥、密码、token、私钥这类东西, 我一律不读、"
                   "不说、不导、不发。这是写死在我身上的规矩, 面板里没有开关能改。")


def sec_guard_text(text):
    """这句话能不能放行。写死: 不读 settings.json, 面板里没有开关管得到它。"""
    if SG is None and SP is None:
        return False, SEC_REFUSAL + chr(10) + "(拦截原因: 安全模块不可用, 按最保守口径拒绝)"
    try:
        if SG is not None:
            ok, msg = SG.guard_text(text)
            if not ok:
                return False, msg or SEC_REFUSAL
    except Exception as exc:                        # noqa: BLE001
        return False, SEC_REFUSAL + chr(10) + "(拦截原因: 防线自检异常 %r)" % (exc,)
    try:
        if SP is not None:
            blocked, why = SP.guard(text)
            if blocked:
                return False, SEC_REFUSAL + chr(10) + "(拦截原因: %s)" % (why,)
    except Exception as exc:                        # noqa: BLE001
        return False, SEC_REFUSAL + chr(10) + "(拦截原因: 副闸门异常 %r)" % (exc,)
    return True, ""


def sec_guard_path(path):
    """这个文件她能不能打开。凭据类路径一律拒, 与 sec_guard_text 同一口径。"""
    try:
        if SG is not None:
            ok, why = SG.guard_path(path)
            if not ok:
                return False, why
    except Exception:                               # noqa: BLE001
        return False, "安全模块判定路径时出错, 这个文件我不打开。"
    try:
        if SP is not None and SP.is_sensitive_path(path):
            return False, "这个路径看着装着凭据, 我写死了不碰。"
    except Exception:                               # noqa: BLE001
        return False, "副闸门判定路径时出错, 这个文件我不打开。"
    return True, ""


def sec_refusal():
    """统一的拒绝话术(写死, 不给面板改)。"""
    return SEC_REFUSAL


def sec_status():
    """给面板/自检看一眼: 闸门在不在、加密后端用的是哪个。"""
    return {"guard_text": bool(SG or SP), "gm_ready": bool(GM and getattr(GM, "GM_READY", False)),
            "gm_backend": (getattr(GM, "GM_BACKEND", "") or "") if GM else ""}


WATERMARK = "RXH@2026"                 # 版本水印: doctor 自检与立绘右下角都会露出来

DEFAULTS = {
    "life_mode": "friend",
    "live_face": True,
    "follow_gaze": True,
    "idle_poses": True,
    "work_detect": False,
    "work_scene": "general",
    "daily_enabled": True,
    "daily_plan": "07:00 09:00 11:30 13:00 14:00 17:30 19:00 21:00 23:00",
    "daily_interest": "auto",
    "daily_history": False,
    "daily_weekend": 0,
    "character_cues": True,
    "confirm_textbook": True,
    "name": "千小姐",
    "asset": "pet.png",           # assets/ 下用哪张立绘(可填 pet_from_vector.png)
    "pet_height": 340,            # 人物显示高度(逻辑像素)
    "opacity": 1.0,
    "show_hud": False,
    "show_detail": False,
    "show_sparkline": True,
    "phrases": True,
    "only_when_codex_running": False,
    "app_type": "all",            # all / codex / claude
    "budget_tokens": 0,           # 0 = 不显示额度进度
    "refresh_seconds": 20,
    "pos": None,                  # [x, y] 窗口左上角(物理像素)
    "db_path": "",                # 留空 = ~/.cc-switch/cc-switch.db

    # ---------------- 对话(补丁新增): 全部可热改, 改完不用重启桌宠 ----------------
    "chat_enabled": False,         # 关掉就退回纯用量监控桌宠
    "api_base": "http://127.0.0.1:15721",   # CC Switch 本地代理, 认证由它负责
    "api_key": "",                # 留空 = 不带头; 只有直连第三方 API 时才需要填
    "chat_model": "",             # 留空 = 用代理给的第一个模型
    "chat_hotkey": "ctrl+alt+q",  # 被别的程序占了会自动往后退到下面的候选
    "chat_hotkey_fallbacks": ["ctrl+alt+w", "ctrl+alt+j", "ctrl+alt+t"],
    "chat_show": True,            # 有对话记录时就在卡片上显示
    "chat_show_turns": 4,         # 卡片里保留最近几轮
    "chat_linger": 90,            # 最后一次对话后, 卡片再挂多少秒
    "detail_hotkey": "ctrl+alt+d",        # 对话明细卡片的开关键(收起/摊开, 只改运行态)
    "hide_hotkey": "ctrl+alt+h",          # RXH@2026 v31: 一键隐身/现身
    "hide_hotkey_fallbacks": ["ctrl+alt+u", "ctrl+alt+b"],
    "detail_hotkey_fallbacks": ["ctrl+alt+f", "ctrl+alt+shift+d"],
    "chat_turns": 8,              # 每次请求带几轮上下文
    "chat_max_tokens": 500,
    "chat_timeout": 45,
    "chat_temperature": 0.8,
    "chat_ui_scale": 0.8,             # RXH@2026 v24 对话输入条缩放(0.5~1.5), 叠在 DPI 缩放之上; 嫌大就调小
    "chat_thinking": False,       # true = 允许模型先长篇推理(费 token)
    "chat_reasoning_effort": "",  # 可选: low / medium / high
    "chat_system": "",            # 留空 = 用 chat.py 里的千小姐人设

    # ------- 对话日志 = 记忆本体: 桌宠文件夹里的一个 TXT, 删掉里面的话就忘掉
    "chat_log_name": "千小姐对话日志.txt",   # 想换名/换编码直接改这里(自动过滤非法字符)
    "chat_log_enabled": False,     # 关掉就不写 TXT、也不从 TXT 认记忆
    "chat_memory_enabled": False,  # 把 TXT 里比上下文窗口更早的对话压成"长期记忆"带上
    "chat_memory_chars": 1200,    # 长期记忆的字数预算, 0 = 只带最近 chat_turns 轮

    # ------- 学习档案 = 她学着看你: 言语(口癖/句长/节奏) + 精神(情绪/在意的事)
    "learn_enabled": False,        # 关掉就不学, 也不再往对话里带档案
    "learn_file_name": "千小姐学习档案.txt",   # 和对话日志同目录; 删掉 = 重新认识你
    "learn_min_msgs": 12,         # 攒够几句新对话才自动学一次
    "learn_min_minutes": 20,      # 两次自动学习之间至少隔几分钟
    "learn_chars": 700,           # 档案注入 system 的字数预算, 0 = 不注入
    "learn_max_tokens": 600,      # 让她自己写档案时的 token 上限
    "learn_sample_turns": 24,     # 学习时最多带几句真实对话当样本
    # ------- RXH@2026 实时学习与训练范围闸门(路由策略见 router.py)
    "learn_realtime_enabled": False,     # RXH@2026: 实时学习 —— 每轮对话后就增量学(间隔见下)
    "learn_realtime_gap_seconds": 120,  # 两轮实时学习至少隔这么多秒
    "learn_scope_limited": True,        # 训练范围闸门: 只认对话内容+学习文件夹
    "learn_inbox_dir": "学习文件",          # 学习文件放置位置(桌宠目录下的文件夹)
    "learn_word_enabled": True,         # RXH@2026 v32: Word 教材(.docx) 投饲开关
    "learn_manual_only": True,          # RXH@2026 v33: 教材只在手动「现在学一次」时消化
    # ------- RXH@2026 v34: 全文研读教材(坐下来啃整本, 逐段消化, 断点续读) -------
    "study_doc_enabled": False,        # 关掉: 右键「研读教材」和 IPC STUDYDOC 都不读
    "study_chunk_chars": 3000,        # 一次喂给模型多少字(一段)
    "study_chunks_per_run": 8,        # 点一次「研读教材」最多啃几段
    "study_run_seconds": 300,         # 一轮研读最长跑多久, 到点收工下轮接着
    "study_note_chars": 9000,         # 《研读笔记》本体字数上限, 超了压最旧的条目
    "study_inject_chars": 2000,        # 笔记注入对话的字数预算, 0 = 不注入

    # ------- 主动搭话: 她随机找个由头开口(感觉到电脑上的变化 / 看到见闻)
    "proactive_enabled": False,    # 关掉她就只被动回答, 绝不开口
    "proactive_freq": "normal",   # slow(36-75分) / normal(16-40分) / lively(9-24分)
    "proactive_min_minutes": 0,   # 0 = 跟档位; 填数字 = 两句之间最少隔几分钟
    "proactive_max_minutes": 0,   # 0 = 跟档位; 填数字 = 最多隔几分钟
    "proactive_max_per_hour": 0,  # 0 = 跟档位; 每小时最多几句(硬上限)
    "proactive_quiet_minutes": 0,  # 0 = 跟档位; 刚聊完天之后安静几分钟
    "proactive_boot_delay_minutes": 4,  # 开机后先憋几分钟, 别一上来就搭话
    "proactive_night_quiet": True,     # 深夜不主动开口
    "proactive_night_hours": "23-6",   # 深夜区间(小时), 支持跨零点
    "proactive_watch_system": False,    # 愿意聊"电脑上出现的变化"
    "proactive_share_news": False,      # 愿意聊见闻(时政/科技/趣事)
    "proactive_mute_fullscreen": True, # 他全屏(看片/开会)时不打扰
    "proactive_cooldown_scale": 1.0,   # 同一类话题的冷却倍数, 越大越不啰嗦
    "proactive_max_tokens": 170,       # 搭话只要一句, 别让它长篇大论烧 token
    "proactive_timeout": 22,           # 搭话请求的超时(秒), 超了就本地兜底句
    "proactive_max_chars": 110,        # 气泡里那句的最长字符数

    # ------- 见闻 = 她聊的话题来源(第三个 TXT, 一样可改可删)
    "digest_enabled": False,
    "digest_file_name": "千小姐见闻.txt",
    "digest_sources": ["ithome", "sspai", "zhihu", "hitokoto", "weather"],
    "digest_city": "Beijing",    # 天气话题的城市(wttr.in 认这个)
    "digest_refresh_minutes": 75,  # 抓新一轮见闻的最小间隔(工作线程里跑)
    "digest_timeout": 8,           # 单个话题源的超时(秒)

    # ------- 感官阈值(她"感觉到"的门槛)
    "senses_away_minutes": 8,     # 离开超过这么久, 回来才算"你回来了"
    "senses_gone_minutes": 25,    # 这么久没碰键盘鼠标 -> 她觉得你走神了
    "senses_disk_low_gb": 8,      # 系统盘低于这么多 G 她就提醒

    # ------- 心情 = 喜怒哀乐: 他说的话/电脑上的动静/时段/见闻 都会搅她一下
    "emotion_enabled": True,       # 关掉 = 她一直平静, 不改语气也不读写心情文件
    "emotion_sensitivity": 1.0,    # 敏感度 0.2~2.5: 同一件事在她心里掀多高
    "emotion_persist": True,       # 关掉 = 每次开机都是张白纸, 不记上次的情绪
    "mood_file_name": "千小姐心情.json",   # 和桌宠同目录; 删掉 = 重新做个人

    # ------- 只读眼睛(v14): 允许她翻 D 盘和桌面上的文件来回答他的问题
    # 只读: 她不写、不删、不改名,也只有他开口问的时候才去看。
    "file_view_enabled": False,          # 关掉 = 一个字都不看, 逐字退回 v13
    "file_view_roots": [],   # 只许看这些根; "desktop" 是别名(读注册表)
    "file_view_max_chars": 1600,        # 注入上下文的整段上限
    "file_view_max_bytes": 200000,      # 单个文件最多读这么多字节
    "file_view_excerpt_chars": 700,     # 单个文件正文最多摘这么多字
    "file_view_scan_ms": 1500,          # 一次提问最多扫这么久
    "file_view_max_entries": 20000,     # 最多看过这么多个条目
    "file_view_max_depth": 6,           # 目录树最多往下走这么深
    "file_view_list_items": 24,         # 列目录最多报几条
    "file_view_search_hits": 12,        # 搜索/最近/内容命中最多报几条

    # ================================================================ v17 补丁
    # ------- 模型与路由(需求书 §3): CC Switch 只读探测, 路由由用户手动切
    "route_gate_enabled": True,         # 关掉 = 不查路由, 退回 v16 的发请求方式
    "route_mode": "daily",              # daily 日常 / study 学习 —— 她的自我定位
    "local_provider_name": "local-model",   # CC Switch 里 U 盘那家供应商的名字
    "public_provider_names": ["Bailian", "OpenAI Official"],
    "route_probe_timeout_sec": 3,       # GET /v1/models 的超时
    "study_allow_public": False,         # RXH@2026: 允许学习/实时学习走 CC Switch 的公用路由

    # ================================================================ v19 补丁
    # ------- 联网查询(websearch.py / chat.web_block): 「帮我查查」话术 + 真联网才搜,
    # 搜索结果只进当轮对话上下文, 不落盘、不进训练数据, 与训练范围闸门互不相干
    "web_search_enabled": False,         # 总开关: 关掉她就从不上网搜
    "web_search_probe_sec": 2,          # 判断在不在线的单次超时(秒)
    "web_search_timeout_sec": 8,        # 打一个搜索引擎的单次超时(秒)
    "web_search_top_n": 5,              # 最多喂她几条结果
    "web_search_engines": "bing,baidu",  # 引擎优先级; 可选 bing/baidu/ddg(ddg国内直连常超时)
    # ---- RXH@2026 v20: 原生联网搜索 + 缓存 + 频控(websearch.py / chat.py 读这三个键) ----
    "web_native_search": False,          # 路由是百炼/DashScope 时直接用模型自带搜索, 抓取腿退为兜底
    "web_search_cache_sec": 600,        # 同一查询结果缓存秒数, 0 = 关
    "web_search_max_per_hour": 20,      # 每小时真搜索上限(缓存命中不计, <=0 = 不限)
    # ---- RXH@2026 v25: 搜索结果语义重排(websearch.py rank_results 读这两个键) ----
    "web_search_embed": False,          # 开=用 embedding 把命中按语义相似度重排; 失败自动退回词法, 绝不因它搜不了
    "web_search_embed_model": "text-embedding-v3",  # 嵌入模型名, 走同一条 CC Switch 路由 /v1/embeddings; 留空=不开
    # ---- RXH@2026 v21: 卡片来源 + 路由切换感知 + 学习数据自动备份(chat/router/watchdog 读这七个键) ----
    "web_show_sources": True,          # 查到来源时在对话卡片末尾加最多两行「来源 · 标题」
    "route_watch_enabled": False,       # CC Switch 换了当前路由时她冒泡提示一句
    "route_watch_sec": 60,             # 路由感知轮询间隔(秒), 15~600, 步长 15
    "study_backup_enabled": False,      # 学习数据自动备份总开关(看门狗驱动)
    "study_backup_interval_hours": 24, # 两次自动备份的最小间隔(小时), 1~168
    "study_backup_keep": 5,            # 自动备份保留份数, 超了删最旧的(1~30)
    "study_backup_dir": "",            # 备份目的地; 留空 = 程序自动选

    # ------- 记忆机制(需求书 §4): SQLite 派生索引, TXT 才是事实源
    "memory_db_enabled": False,
    "memory_db_name": "千小姐记忆.db",
    "memory_decay_factor": 0.95,        # 事件类每周期乘以这个数
    "memory_decay_hours": 24,           # 多久算一个衰减周期
    "memory_reinforce": 0.1,            # 被召回一次加多少
    "memory_forget_threshold": 0.2,     # 低于此值不再召回(行仍保留)
    "memory_recall_min": 3,             # 一次翻几条记忆的下限
    "memory_recall_max": 5,             # 上限
    "memory_stage_baby": 40,            # 到这条数从婴儿期进幼儿期
    "memory_stage_toddler": 160,        # 到这条数进少年期

    # ------- 学习流程(需求书 §5): 训练代码放 U 盘工作区, 桌宠只管数据
    "study_enabled": False,
    "study_workspace_root": "X:\\QianWorkspace",   # U 盘上的训练工作区(不计 300MB)
    "study_scan_roots": [],     # 只读扫这里, 不写不回
    "study_exclude_dirs": ["Windows", "Program Files", "Program Files (x86)",
                           "ProgramData", "$RECYCLE.BIN", "System Volume Information",
                           "node_modules", "__pycache__", ".git", ".venv", "venv",
                           "AppData", "Android", "Unity", "Packages"],
    "study_exclude_ext": [".exe", ".dll", ".so", ".dylib", ".sys", ".ocx", ".msi",
                          ".scr", ".drv", ".pyd", ".pdb", ".lib", ".a", ".o", ".class",
                          ".jar", ".apk", ".appx", ".ko", ".cpl", ".nomedia"],
    "study_include_ext": [],            # 空 = 认 fileview 的文本类后缀; 填了 = 只碰这些
    "study_max_entries": 20000,         # 一轮学习最多索引这么多条目
    "study_max_depth": 6,               # 目录树最多下几层
    "study_scan_slice_ms": 120,         # 每片扫这么多毫秒就让出 CPU(别把看门狗饿死)
    "study_excerpt_chars": 400,         # 单个文件进数据集的摘录上限
    "study_skip_log_name": "只读跳过.txt",
    "study_excerpts_per_job": 300,    # 一轮学习最多读几份正文来摘摘要
    "study_min_samples": 50,            # 起练门槛: 数据集不足这个数就停在数据集, 不打包不开练
    "lora_rank": 8,
    "lora_alpha": 16,
    "lora_lr": 0.0002,
    "lora_epochs": 3,
    "lora_batch": 2,
    "train_timeout_sec": 3600,        # 一轮训练子进程最多跑这么久(秒): 到点整组强杀, 不把孤儿 python 留过夜
    "replay_mix_percent": 20,           # 二次学习回放比例(10~30)

    # ------- 打包规则(需求书 §5)
    "pack_first_scope": "dialog",       # 第一次: 只有对话数据
    "pack_later_scope": "dialog_new",   # 第二次起: 对话 + 本地新增
    "pack_max_mb": 60,                 # 单个 zip 的上限
    "pack_out_dir": "packs",            # study/result 下面的子目录名
    "pack_delete_scope": "learned_index",  # 打包后清什么: none/staging/learned_index

    # ------- 空间分配与压缩(需求书 §2)
    "space_total_mb": 370,
    "space_models_mb": 150,              # 模型预留
    "space_rawdb_mb": 120,              # 原始数据库
    "space_result_mb": 100,             # 结果库
    "space_warn_percent": 80,
    "space_alarm_percent": 95,
    "compress_enabled": True,
    "compress_targets": ["logs", "old_adapters", "learned_dialogs", "pack_intermediates"],
    "compress_level": 9,
    "compress_trigger_percent": 70,     # 总用量到这个百分比才自动出手
    "compress_log_days": 7,             # 超过这些天数的日志才压
    "adapters_keep": 3,                 # 旧适配器最多留几个, 更老的压缩

    # ------- 对话审核(需求书: 人工审核后选择性保留)
    "review_enabled": True,             # 关掉 = 每句自动保留(照旧落 TXT, 只是不再审)
    "review_batch_size": 40,            # 一次摊开多少句给人过目

    # ------- 临时公用 AI 处理(需求书 §3/§6): 默认关
    "temp_public_enabled": False,
    "temp_public_scopes": ["dialog"],
    "temp_confirm_before_send": True,
    "temp_result_save": False,          # 结果默认不落地
    "temp_dialog_lines": 2,             # 范围=对话时最多带几句(只带最近这几句)
    "temp_excerpt_chars": 600,          # 范围=文件时摘多少字(只读摘取)
    "temp_max_send_chars": 1200,        # 一次最多发出去多少字(超出截断)
    "temp_max_tokens": 600,             # 让公用 AI 最多回多少 token
    "temp_reply_chars": 900,            # 回话在界面上留多少字
    "temp_timeout_sec": 30,             # 临时处理的超时
    "temp_model": "",                   # 留空 = 用代理给的第一个模型
    "temp_system_prompt": "",           # 留空 = 用 tempai 里那句中性的
    "temp_result_dir": "temp",          # study\result 下面的子目录名
    "temp_list_lines": 6,               # TEMP list 回最近几条

    # ------- 合规
    "redact_enabled": True,             # 出门前的脱敏
    "anonymize_check": True,            # 匿名化校验(不过就别备份)
    "abstraction_level": "摘要",         # 摘要 / 关键词 / 原话
    "backup_path": "",                  # 异地备份目录(留空 = 不备份)
    "backup_region": "domestic",        # domestic 境内 / overseas 境外
    "log_keep_days": 30,

    # ------- 戳一戳现编一句(v18): 他每戳一下, 她照着此刻的真实环境让 AI 现想一句
    "pokeai_enabled": False,           # 总开关; 关掉 = 退回 v13/v17 那句本地台词
    "pokeai_replace": False,          # 开 = AI 那句换掉本地句; 关 = 本地句之后再补一句
    "pokeai_env_parts": ["nature", "machine", "weather", "mood"],   # 带哪几类环境出去
    "pokeai_send_recent": False,      # 默认一个字都不带对话; 开了才多带最后一句(先脱敏)
    "pokeai_temperature": 1.05,       # 每次要不一样, 温度给高一点
    "pokeai_max_tokens": 120,         # 只要一句话, 别长篇
    "pokeai_say_chars": 60,           # 那句话最多几字(气泡装得下, 不撑画布)
    "pokeai_say_seconds": 6.0,        # 气泡停留几秒
    "pokeai_timeout_sec": 10,         # 一发请求等几秒
    "pokeai_cooldown_sec": 8,         # 两戳之间至少隔几秒(防连点烧 token)
    "pokeai_max_per_hour": 12,        # 每小时最多现编几句
    "pokeai_write_txt": False,         # 说过的话写不写进台词本
    "pokeai_file_name": "千小姐戳一戳.txt",   # 专门那个 TXT(桌宠文件夹本层)
    "pokeai_max_lines": 80,           # 本子最多留几条, 超了每轮忘一条
    "pokeai_max_kb": 64,              # 本子最多几 KB, 超了每轮忘一条
    "pokeai_decay_factor": 0.95,      # 遗忘曲线: 每过一个衰减周期乘这个系数
    "pokeai_decay_hours": 12.0,       # 衰减周期多长(小时)
    "pokeai_reinforce": 0.1,          # 重新提起一次加深多少
    "pokeai_forget_threshold": 0.3,   # 低到这条线才有资格被忘掉
    "pokeai_sweep_minutes": 15,       # 多久扫一轮遗忘(每轮最多丢一条)
    "pokeai_reuse_saved": True,       # 路由没通时从旧台词里挑一句顶上
    "pokeai_dup_hours": 24.0,         # 几小时内同一句不重复追加(改为重新记牢)
    "pokeai_keep_env_in_txt": False,   # 台词本里留不留"当时:环境"那一小段

    # ------- v26: 养一只真的活物(音效/养成/弹跳/陪伴/人设包)
    "sfx_on": True,                   # 音效总开关(纯合成, 不下载素材)
    "raising_enabled": True,          # 饱腹/好感/精神三条养成值
    "feed_decay_min": 90,             # 隔多久饿一次(分钟)
    "bounce_enabled": True,           # 放下时有落地弹跳
    # ---- RXH@2026 v30: 松手吸附(拖近屏幕左右/底边时贴齐) ----
    "snap_on_release": False,         # 默认关: 有人就喜欢把她挂在半空
    "snap_margin": 28,                # 离边小于这么多像素才吸
    "pet_hold_sec": 0.8,              # 按住多久算"抚摸"而不是"戳"
    "companion_mode": False,          # 键鼠陪伴(只数数不记内容, 默认关)
    "persona": "",                    # 人设包目录名(空 = 默认千小姐)

    # ------- v27: 会照顾人的屏幕女友(提醒/日报; 小动作已下线)
    "remind_water_on": True,          # 隔一段时间劝你喝口水
    "remind_sit_on": True,            # 坐太久催你站起来
    "remind_wrap_on": True,           # 到点提醒添衣
    "remind_water_min": 45,           # 多少分钟劝一次水
    "remind_sit_min": 60,             # 连续坐多久催起身
    "remind_wrap_at": "18:30",        # 每天几点提醒添衣
    # ---- RXH@2026 v30: 说话预算(提醒/小结/里程碑/搭话共用一道口) ----
    "talk_budget_on": True,           # 开=她开口前先问一句该不该说
    "talk_min_gap_sec": 25,           # 两句之间至少隔这么多秒(0=不限)
    "talk_max_per_hour": 12,          # 每小时最多主动说几句(0=不限)
    "talk_night_quiet": False,        # 深夜一律不主动开口: 默认不启用
    "talk_night_hours": "23-6",       # 深夜区间, 支持跨零点
    "remind_sit_idle_min": 10,        # 你离开多久就不算连续久坐了
    # ---- RXH@2026 v30: 番茄钟(第四类提醒) ----
    "remind_focus_on": False,         # 专注番茄钟: 默认关, 点名要才切轮
    "remind_focus_min": 25,           # 一轮多少分钟
    # RXH@2026 v27 收尾: motion_enabled / motion_every 随"动一动"一起下线(干扰拖动)
    "streak_min_inter": 1,            # 一天互动够几次算"连着来"
    "persona_sample": True,           # 没动人设包时给一份可抄的样例
    "recap_enabled": True,            # 每晚一句今日小结
    "recap_at": "21:30",              # 几点说小结
    "remind_eyes_on": True,              # RXH@2026 v31: 护眼提醒开关(20-20-20)
    "remind_eyes_min": 20,              # 多少分钟提醒看远处一次
    "remind_meal_on": True,              # 饭点提醒开关
    "remind_meal_at": "12:00,18:30",              # 对表吃饭的钟点, 逗号分隔, 一顿一天只催一次
    "brief_on": False,              # 早安简报开关: 默认关, 点名要才说
    "brief_at": "08:00",              # 每天几点报简报, 错过当天不补
    "music_on": False,              # 正在播放开关: 轮询系统媒体会话, 不联网
    "music_poll_sec": 60,              # 多久看一次后台在放什么歌
    "coin_shop_on": True,              # 好乖点商店: 关掉就只是记账不兑换
    "feats_on": True,              # 成就册: 里程碑达成时她主动说一声
    "anniv_on": False,              # 纪念日提醒开关
    "anniv_list": "",              # 纪念日清单: 名称=YYYY-MM-DD, 分号分隔
    "anniv_lead_days": 1,              # 提前几天开始念叨
    "recap_file": True,               # 小结同时存一份 TXT
}


# --------------------------------------------------------------------------- 设置
def load_settings() -> dict:
    data = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in DEFAULTS:
                    data[k] = v
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001 - 配置文件坏了也不能崩
        log("读取设置失败: %s" % exc)
    # RXH@2026 国密: 盘上是 enc_v1: 密文, 只在内存里还原成明文; 解不开留着原样
    if GM is not None:
        try:
            data = GM.unwrap_secrets(data, SETTINGS_PATH.parent)
        except Exception as exc:  # noqa: BLE001
            log("国密还原失败: %s" % exc)
    return data


_last_fault = {}

def report_fault(area, exc):
    """Rate-limit repeated failures. Never include messages or setting values."""
    now=time.monotonic()
    code=(area,type(exc).__name__)
    if now-_last_fault.get(code,-61)>=60:
        _last_fault[code]=now
        log("运行异常 %s [%s]" % code)

def save_settings(data: dict) -> bool:
    """原子写入, 避免中途被杀导致配置变成半截 JSON。

    RXH@2026 国密: api_key 一类凭据在落盘前用 SM4-CBC 加密并附 SM3 完整性标签,
    盘面上任何角落都搜不到明文。这是全项目唯一的配置写出口, 所以只在这里收口。
    """
    try:
        if GM is not None:
            data = GM.wrap_secrets(data, SETTINGS_PATH.parent)
        import tempfile
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                    dir=SETTINGS_PATH.parent, prefix="settings-", suffix=".tmp", delete=False) as fh:
                tmp = Path(fh.name)
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, SETTINGS_PATH)
            tmp = None
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
        return True
    except Exception as exc:
        report_fault("写入设置",exc)
        return False


def _int_cfg(cfg, key, minimum: int = 0) -> int:
    """从设置里取一个正整数: 取不到/取歪了(空串、字母、负数)一律回默认表 DEFAULTS 的值。"""
    base = DEFAULTS.get(key, 0)
    try:
        val = int((cfg or {}).get(key, base))
    except (TypeError, ValueError):
        val = int(base)
    return max(val, minimum)


def log(msg: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


_LOG_TS_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]")


def trim_log(cfg=None, keep_days=None) -> int:
    """按行首时间戳裁 pet.log, 返回扔掉的行数(log_keep_days 到这里才算真被消费)。

    规矩: 只丢早于 keep_days 天前的整行; 没带时间戳的行跟着上一条走(那是上一条的续行),
    不单独判死; keep_days<=0 = 永不裁剪。就地原子重写, 不产生第二份日志副本。
    谁在跑谁裁: 桌宠在跑时由桌宠自己在启动时裁(pet.main), 命令行只在桌宠没跑时裁,
    免得两个进程同时改同一个文件。
    """
    removed = 0
    try:
        if keep_days is None:
            cfg = cfg if isinstance(cfg, dict) else load_settings()
            keep_days = int(cfg.get("log_keep_days", DEFAULTS["log_keep_days"]))
        keep_days = int(keep_days)
        if keep_days <= 0 or not LOG_PATH.exists():
            return 0
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines(True)
        cutoff = time.time() - keep_days * 86400.0
        first = len(lines)
        for idx, ln in enumerate(lines):
            m = _LOG_TS_RE.match(ln)
            if not m:
                continue
            try:
                ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                continue
            if ts >= cutoff:
                first = idx
                break
        if first <= 0:
            return 0
        tmp = LOG_PATH.with_suffix(".log.tmp")
        tmp.write_text("".join(lines[first:]), encoding="utf-8")
        os.replace(tmp, LOG_PATH)
        removed = first
    except Exception as exc:  # noqa: BLE001 - 裁个日志不能把主流程带崩
        log("裁剪日志失败: %r" % (exc,))
        return 0
    if removed:
        log("日志瘦身: 扔掉 %d 行(早于 %d 天)" % (removed, keep_days))
    return removed

# --------------------------------------------------------------------- 单实例/IPC
def acquire_singleton():
    """成功返回监听 socket; 已有实例在跑则返回 None。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
        sock.listen(8)
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        return None


def _send(cmd: bytes) -> bytes | None:
    try:
        c = socket.create_connection(("127.0.0.1", LOCK_PORT), timeout=1.0)
    except OSError:
        return None
    try:
        c.sendall(cmd + b"\n")
        c.settimeout(3.0)            # 桌宠主线程偶尔在忙别的: 2 秒太抠, 会误判成"没答上"
        return c.recv(2048)          # 对话回复可能比较长, 64 字节会截断
    except OSError:
        return None
    finally:
        c.close()


def pet_running() -> bool:
    return _send(b"PING") is not None


def send_cmd(text: str) -> str | None:
    """给正在跑的桌宠发一行命令, 拿回它的应答(桌宠没起则 None)。

    供 --chat / --ask 这类命令行入口用, 也方便脚本化验证对话链路。
    """
    raw = _send(text.encode("utf-8"))
    if raw is None:
        return None
    return raw.decode("utf-8", "ignore").strip()


def pet_ask(text: str, wait: float = 40.0) -> str | None:
    """把一句话塞给桌宠去问模型。wait>0 时等这一条回复落地再返回。"""
    before = send_cmd("LAST")
    ack = send_cmd("ASK " + text)
    if ack is None or wait <= 0:
        return ack
    if ack.split(" ", 1)[0].upper() != "QUEUED":
        return ack                              # BUSY / OFF / NOCHAT: 根本没排队, 别干等
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(0.6)
        now = send_cmd("LAST")
        if now is None:
            return None                      # 桌宠中途没了
        if now.startswith("THINKING"):
            continue
        if now != before:
            return now
    return "TIMEOUT 千小姐还没回话"


def wake_pet() -> bool:
    """让已经在跑的实例立刻显示出来。"""
    return _send(b"WAKE") is not None


# ---------------------------------------------------------------------------
# RXH@2026 v28: 打包闸门。build_exe.ps1 在 _build\building.flag 立旗, 期间**绝不允许**
# 再把本体拉起来 —— v28 那次构建失败就是 Codex 的 notify 钩子(-> --wakeup -> start_pet)
# 在 PyInstaller 清 _internal 清到一半时把本体叫回来, 新进程占住 .pyd, rmtree 撞 WinError 5,
# 顺带 wakeup 还把 dist\pet.disabled 静默标记删了。旗标放在 _build 而不是 dist, 因为 dist 会被清空。
# 只读判断 + 异常一律按"不在打包"放行: 这块自身出问题不能影响桌宠起得来。
# ---------------------------------------------------------------------------
BUILD_FLAG_CANDIDATES = (APP_DIR / "_build" / "building.flag", APP_DIR.parent / "_build" / "building.flag")


def build_in_progress() -> bool:
    """正在重装桌宠? 打包脚本会立/撤这面旗, 期间挡住一切自动拉起。"""
    try:
        for _flag in BUILD_FLAG_CANDIDATES:
            if _flag.exists():
                return True
        return False
    except OSError:
        return False


def pythonw() -> Path:
    if FROZEN:
        return EXE_PATH
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return w if w.exists() else exe


# 角色命令行（自启/计划任务/notify）。
# exe 版: 千小姐桌宠.exe --pet / --watchdog / --wakeup
# py  版: pythonw.exe D:\'桌宠'\pet.py
def app_command(role, extra=None):
    if FROZEN:
        base = [str(EXE_PATH), '--' + role]
    else:
        base = [str(pythonw()), str(APP_DIR / (role + '.py'))]
    return base + [str(x) for x in (extra or [])]


def quote_cmd(argv):
    import subprocess
    return subprocess.list2cmdline([str(a) for a in argv])


def notify_line():
    return 'notify = ' + json.dumps(app_command('wakeup'), ensure_ascii=False)


def write_pid() -> None:

    try:
        import os as _os
        PID_PATH.write_text(str(_os.getpid()), encoding="ascii")
    except OSError:
        pass


def clear_pid() -> None:
    with contextlib.suppress(OSError):
        PID_PATH.unlink()


def read_pid() -> int:
    try:
        return int(PID_PATH.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 0


def _proc_name(pid: int) -> str:
    me = os.getpid()
    try:
        for p, name, _path in _enum_processes():
            if p == pid and p != me:
                return (name or "").lower()
    except Exception:  # noqa: BLE001
        pass
    return ""


def pet_process_alive() -> bool:
    """pid 文件里的进程还在, 且确实是个 python(w) —— 防 PID 复用误杀。"""
    pid = read_pid()
    if not pid:
        return False
    name = _proc_name(pid)
    if FROZEN:
        if name and name == EXE_PATH.name.lower():
            return True
    elif name.startswith("python"):
        return True
    clear_pid()
    return False


def kill_pet_process() -> bool:
    pid = read_pid()
    if not pid:
        return False
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x0001, 0, pid)        # PROCESS_TERMINATE
        if not h:
            clear_pid()
            return False
        ok = bool(k.TerminateProcess(h, 0))
        k.CloseHandle(h)
        clear_pid()
        return ok
    except Exception:  # noqa: BLE001
        return False


def menu_busy(grace: float = 120.0) -> bool:
    """右键菜单正开着: 模态消息循环里不响应 IPC, 不能算卡死。"""
    try:
        return (time.time() - MENU_PATH.stat().st_mtime) < grace
    except OSError:
        return False


# ------------------------------------------------------- 子进程环境兜底
# numpy / Pillow 是 pip --user 装的(用户级 site-packages)。计划任务与看门狗
# 拉起的子进程环境块来自登录时的注册表, 用户级 site 可能不在 sys.path 上,
# 于是桌宠启动即 ModuleNotFoundError 退出(实测就是这个坑)。这里显式补上。
def _has_needed(d):
    for mod in ("numpy", "PIL"):
        if os.path.isdir(os.path.join(d, mod)):
            return True
    return False


def extra_site_dirs():
    out = []
    bundled = str(APP_DIR / "libs")          # 随包携带的 numpy / Pillow
    if _has_needed(bundled) and bundled not in out:
        out.append(bundled)
    try:
        import site
        for p in (site.getusersitepackages(), os.path.join(site.getuserbase(), "lib", "site-packages")):
            if p and p not in out and os.path.isdir(p):
                out.append(p)
    except Exception:  # noqa: BLE001
        pass
    pat = os.path.join(os.environ.get("SystemDrive", "C:"), os.sep, "Users", "*",
                       "AppData", "Roaming", "Python", "Python3*", "site-packages")
    for p in glob.glob(pat):
        if os.path.isdir(p) and p not in out and _has_needed(p):
            out.append(p)
    local = os.path.join(os.environ.get("SystemDrive", "C:"), os.sep, "Users", "*",
                         "AppData", "Local", "Packages", "*", "LocalCache", "Roaming",
                         "Python", "Python3*", "site-packages")
    for p in glob.glob(local):
        if os.path.isdir(p) and p not in out and _has_needed(p):
            out.append(p)
    return out


def child_env():
    env = dict(os.environ)
    if FROZEN:
        # 冻结版自带解释器和依赖, 外部 PYTHON* 一律清掉, 免得被系统里的 Python 干扰
        for _k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONWARNINGS',
                   'PYTHONOPTIMIZE', 'PYTHONNOUSERSITE', 'PYTHONDONTWRITEBYTECODE',
                   'PYTHONINSPECT', 'PYTHONUSERBASE', 'PYTHONDEVMODE'):
            env.pop(_k, None)
        env['PYTHONIOENCODING'] = 'utf-8'
        return env
    extra = extra_site_dirs()
    old_pp = env.get("PYTHONPATH") or ""
    parts = [p for p in extra if p not in old_pp]
    if old_pp:
        parts.append(old_pp)
    if parts:
        env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# ------------------------------------------------- 训练子进程: 退出码忠实 + 不留孤儿
# 遗留待办 #5: qian LoRA 那一头训练调用有两个老毛病 ——
#   (a) 用 shell=True 起、异常分支里把返回码折成 -1/0, 外层看不出训练到底败在哪;
#   (b) 父进程被杀/超时只死了最外面那层, cmd 底下套的 python.exe 变成孤儿, 一直占着 GPU。
# 这里给一个不依赖第三方库的兜底: Job Object(SetInformationJobObject class 9,
#   JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE),
# 句柄一关(正常退出或进程被硬杀, 内核都会关句柄)整棵进程树跟着死。
# 训练调用方(study.py / trainerkit.py)拿到本函数返回什么就 sys.exit 什么, 别再包一层成功。
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

TRAIN_EXIT_TIMEOUT = 124     # 超时(和 timeout/ GNU 的惯例一致)
TRAIN_EXIT_SPAWN_FAILED = 127  # 子进程根本没起来(命令行错了、解释器不在)
TRAIN_EXIT_KILLED = 129      # 子进程被信号/强杀结束(rc 为负时按 128+N 折算)


class _JobBasicLimitInfo(ctypes.Structure):
    """JOBOBJECT_BASIC_LIMIT_INFORMATION(x64 上 64 字节)。"""
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32)]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class _JobExtendedLimitInfo(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION: KILL_ON_JOB_CLOSE 实测只能走这条(class 9)。"""
    _fields_ = [("BasicLimitInformation", _JobBasicLimitInfo),
                ("IoInfo", _JobIoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _job_create_kill_on_close():
    """建一个 Job Object, 尽量打上 KILL_ON_JOB_CLOSE(父进程一退出内核就杀光组内进程)。

    实测 JobObjectBasicLimitInformation(class 2)在这台 Windows 上被拒(ERROR_INVALID_PARAMETER),
    所以用 class 9 的扩展结构。就算那个 flag 没设上, 句柄本身照样能用 TerminateJobObject 一次
    打死整棵树(cmd 底下套的 python 一起带走), 因此建成功就返回句柄, 只有建不出来才返回 None。
    """
    if os.name != "nt":
        return None
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        h = k32.CreateJobObjectW(None, None)
        if not h:
            log("建 Job Object 失败: GetLastError=%s" % k32.GetLastError())
            return None
        info = _JobExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject.restype = ctypes.c_int32
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int32,
                                                ctypes.c_void_p, ctypes.c_uint32]
        if not k32.SetInformationJobObject(h, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            log("设 KILL_ON_JOB_CLOSE 失败: GetLastError=%s (只剩超时强杀这一层兜底)"
                % k32.GetLastError())
        return h
    except Exception as exc:  # noqa: BLE001 - 兜底机制自己不能把训练带崩
        log("建 Job Object 异常: %r" % (exc,))
        return None


def _job_assign(job, pid) -> bool:
    if not job:
        return False
    try:
        k32 = ctypes.windll.kernel32
        k32.AssignProcessToJobObject.restype = ctypes.c_int32
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        h = k32.OpenProcess(0x1F0FFF, 0, pid)   # PROCESS_ALL_ACCESS(仅本机自用进程)
        if not h:
            return False
        try:
            return bool(k32.AssignProcessToJobObject(job, h))
        finally:
            k32.CloseHandle(h)
    except Exception as exc:  # noqa: BLE001
        log("挂 Job Object 异常: %r" % (exc,))
        return False


def _job_kill_and_close(job, code: int = 1) -> None:
    """先把组里剩下的一起打死, 再关句柄(关句柄本身也会触发 KILL_ON_JOB_CLOSE)。"""
    if not job:
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.TerminateJobObject.restype = ctypes.c_int32
        k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.TerminateJobObject(job, code)
    except Exception:  # noqa: BLE001
        pass
    try:
        ctypes.windll.kernel32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _child_rc_out(rc) -> int:
    """把子进程返回码折成一个"忠实但能直接 sys.exit"的正整数: 0 只有真 0 才是 0。"""
    if rc is None:
        return TRAIN_EXIT_KILLED
    if rc >= 0:
        return int(rc)
    return min(255, 128 + abs(int(rc)))


def run_training(cmd, cwd=None, env=None, timeout_sec=None, cfg=None,
                 log_label: str = "训练", hide_window: bool = False) -> int:
    """跑一轮 LoRA 训练(任何长命子进程作业都行), 把子进程退出码原封不动传回调用方。

    规矩:
      * 不再 shell=True: 传 list 直接起; 传字符串才借 %ComSpec% /d /c 包一层(返回码照样透传),
        整棵进程树挂进 Job Object, 父进程被杀/超时都拖着子进程一起死, 不留孤儿 python.exe。
      * 超时取 train_timeout_sec(默认表里那条, 调用处可用 timeout_sec 显式覆盖), 到点强杀整组,
        返回 124, 不再折成 -1 或 0。
      * 起不来返回 127; 被杀返回 129; 只有子进程真的 0 退出才返回 0, 非 0 一律进 pet.log。
      * 窗口行为保持原样: 默认只加 CREATE_NEW_PROCESS_GROUP(不影响显隐), 要静音才传 hide_window=True。
    """
    label = log_label or "训练"
    if timeout_sec is None:
        try:
            cfg = cfg if isinstance(cfg, dict) else load_settings()
        except Exception:  # noqa: BLE001 - 读不到设置就用默认表
            cfg = {}
        timeout_sec = _int_cfg(cfg, "train_timeout_sec", 60)
    try:
        timeout_sec = max(1.0, float(timeout_sec))
    except (TypeError, ValueError):
        timeout_sec = float(DEFAULTS["train_timeout_sec"])

    if isinstance(cmd, str):
        comspec = os.environ.get("ComSpec") or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
        argv = [comspec, "/d", "/c", cmd]
    else:
        argv = [str(x) for x in cmd]

    flags = 0
    if os.name == "nt":
        flags = _CREATE_NEW_PROCESS_GROUP
        if hide_window:
            flags |= _CREATE_NO_WINDOW
    job = _job_create_kill_on_close()
    t0 = time.time()
    try:
        proc = subprocess.Popen(argv, cwd=str(cwd or APP_DIR), env=env or child_env(),
                                creationflags=flags, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except Exception as exc:  # noqa: BLE001 - 起不来是硬失败, 不能当成"没出错"
        _job_kill_and_close(job)
        log("%s 起不来(命令: %s): %r -> 退出码 %d" % (label, quote_cmd(argv), exc,
                                                     TRAIN_EXIT_SPAWN_FAILED))
        return TRAIN_EXIT_SPAWN_FAILED
    if job and not _job_assign(job, proc.pid):
        # 父进程自己可能已经在一个作业里(计划任务/看门狗), Windows 8+ 允许嵌套, 真挂不上也只是兜底变弱
        log("%s 没挂上 Job Object(pid=%s): 超时仍会杀, 但父进程被硬杀时可能留孤儿" % (label, proc.pid))
    rc = None
    tail = ""
    code = TRAIN_EXIT_KILLED      # 中途抛异常也保证 finally 里有码可杀、有码可回
    try:
        try:
            out, _ = proc.communicate(timeout=timeout_sec)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            rc = None
            _job_kill_and_close(job, TRAIN_EXIT_TIMEOUT)   # 先杀整组, 别只杀最外层
            job = None
            with contextlib.suppress(OSError):
                proc.kill()
            try:
                out, _ = proc.communicate(timeout=10)
            except Exception:  # noqa: BLE001 - 收尾读不到输出也不能把返回码改掉
                out = b""
            log("%s 超过 %ds 没结束: 整组已强杀(不留孤儿 python) -> 退出码 %d"
                % (label, int(timeout_sec), TRAIN_EXIT_TIMEOUT))
        tail = (out or b"").decode("utf-8", "replace")[-1500:] if isinstance(out, (bytes, bytearray)) else ""
        code = TRAIN_EXIT_TIMEOUT if rc is None else _child_rc_out(rc)
        if code:
            log("%s 退出码 %d (子进程原始 rc=%s, 用时 %.1fs)%s"
                % (label, code, rc, time.time() - t0,
                   ("; 末尾输出: " + tail.replace("\n", " | ")) if tail else ""))
        return code
    finally:
        if job:
            _job_kill_and_close(job, code if code else 1)


def start_pet(args=None) -> bool:
    """把桌宠以后台进程方式拉起来(不弹控制台窗口)。

    返回值仍是 bool(各处调用没改), 但子进程的真实退出码记进 LAST_START_RC 并写进日志,
    拉起失败时外面也能看出是 rc=几 而不是一句"没起来"。注意: 桌宠本身是有意脱离父进程
    常驻的(开机自启/看门狗都靠它), 所以这条路不上 KILL_ON_JOB_CLOSE, 训练子进程才用
    run_training() 那套兜底。
    """
    global LAST_START_RC
    LAST_START_RC = None
    if pet_running():
        return wake_pet()
    if build_in_progress():          # RXH@2026 v28: 打包期间别起本体, 会占死 _internal 里的 dll
        try:
            log("桌宠正在重装(见 _build/building.flag), 跳过拉起")
        except Exception:                   # noqa: BLE001
            pass
        return False
    cmd = app_command('pet', args)
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        # 启动期崩溃以前会被丢进 DEVNULL 吃掉, 现在落到 pet.startup.err
        err_path = str(APP_DIR / "pet.startup.err")
        try:
            if os.path.getsize(err_path) > 200_000:      # 别让诊断日志无限膨胀
                tail = open(err_path, "rb").read()[-40_000:]
                with open(err_path, "wb") as fh:
                    fh.write(b"[log trimmed]\n" + tail)
        except OSError:
            pass
        try:
            errh = open(err_path, "ab")
        except OSError:
            errh = subprocess.DEVNULL
        proc = subprocess.Popen(cmd, cwd=str(APP_DIR), creationflags=flags,
                                close_fds=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=(errh if errh is not subprocess.DEVNULL else errh),
                                env=child_env())
    except Exception as exc:  # noqa: BLE001
        LAST_START_RC = TRAIN_EXIT_SPAWN_FAILED
        log("启动桌宠失败: %r -> rc=%d" % (exc, LAST_START_RC))
        return False
    for _ in range(12):
        time.sleep(0.25)
        if pet_running():
            return True
        if proc.poll() is not None:
            rc = proc.returncode
            LAST_START_RC = _child_rc_out(rc)
            if rc == 0:                      # 正常退出码 0 = 已有实例占着锁, 唤醒它即可
                return pet_running()
            log("桌宠启动后立即退出 (rc=%s -> 透传 %s)" % (rc, LAST_START_RC))
            return False
    log("桌宠 3 秒内没起来(子进程仍在跑, rc=%s)" % proc.poll())
    return False


# ------------------------------------------------------------------ Codex 进程探测
def _enum_processes():
    """返回 [(pid, 可执行文件路径 or '')] (仅 Windows)。"""
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    import ctypes
    from ctypes import wintypes as wt

    kernel32 = ctypes.windll.kernel32

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    out = []
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return out
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            path = ""
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
            if h:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    path = buf.value
                kernel32.CloseHandle(h)
            out.append((pid, entry.szExeFile, path))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


def codex_running() -> bool:
    me = os.getpid()
    try:
        procs = _enum_processes()
    except Exception:  # noqa: BLE001 - 非 Windows / API 异常时退回 tasklist
        try:
            txt = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=5).stdout.lower()
            return "codex.exe" in txt or "openai.codex" in txt
        except Exception:  # noqa: BLE001
            return True
    for pid, name, path in procs:
        if pid == me:
            continue
        low = (name or "").lower()
        if low.startswith("codex"):
            return True
        if low == "chatgpt.exe" and "openai.codex" in path.lower():
            return True
    return False


# ------------------------------------------------------------------- 开机(登录)自启
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "CodexTokenPet"


def autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
        return True
    except OSError:
        return False


def set_autostart(enable: bool) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        cmd = quote_cmd(app_command('watchdog'))
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, cmd)
            else:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(k, RUN_VALUE)
        return True
    except Exception as exc:  # noqa: BLE001
        log("设置开机自启失败: %s" % exc)
        return False
