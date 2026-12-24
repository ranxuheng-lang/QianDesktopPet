# -*- coding: utf-8 -*-
"""千小姐的二维配置面板(v15)。

一维和二维的区别在这儿很具体:
  一维 = 右键菜单, 一条扁平列表, 只能"点一下就收摊", 三十多项开关挤在一起,
         找一个设置要翻半屏, 还老差点把"清空对话"点在手指底下;
  二维 = 这块面板, 纵轴是十八个标签页(外观/用量/对话/学习/搭话/见闻/感官/
         心情/只读眼睛/路由/记忆/统学/打包/空间/审核/临时/合规/系统),
         横轴是当前页里一条条设置项, 每项按值的形状给
         控件: 勾选框、数字格、滑块、单选、多选下拉、输入框、正文框、按钮。
         v16 起这块面板改成 Windows 传统样式 —— 系统标题栏、系统灰底、ttk
         原生控件、经典黄色提示泡, 不再自绘圆角卡片。改一项当场写回
         settings.json 并立即生效。
         补丁五起这块面板可以最小化: 标题栏上的最小化按钮和底栏的「最小化」
         都把它缩进任务栏, 点任务栏那枚按钮、或再走一次菜单里的「配置面板」
         就还原。以前它挂的是工具窗样式 —— 既没有最小化按钮, 也不进任务栏,
         想临时让开只能整块收起。补丁五之三还把它从任务栏底下捞了
         回来: 以前按整块屏高夹位置, 底栏连最小化/关闭两颗按钮一起
         压在任务栏下面。
  所以右键菜单只留"点一下就立刻执行"的动作 + 一个进面板的入口。

为什么又得单开一个线程:
  和输入条(chatui)完全一样的理由 —— 桌宠主线程整条命挂在 Win32 消息循环上,
  tkinter 自己还有一套事件循环, 两者挤在一个线程里互相抢会把画面卡成幻灯片,
  而且看门狗 PING 不应答几次就把进程强杀了。面板因此活在守护线程里,
  两边只用队列说话。

两条铁律(违反任一条, 进程退出时就会甩
  'Tcl_AsyncDelete: async handler deleted by the wrong thread' 并带退出码 3):
    1) 主线程不许 root.after(...) —— 要做事就投 _cmds 队列;
    2) 主线程不许持有任何 tkinter 对象, 最后一份引用必须由 Tk 线程释放。

数据只走单向消息, 两边都不碰对方的对象:
  面板 -> 主线程: ("set", 键, 新值) / ("run", 键)
  主线程 -> 面板: ("sync", {键: 现值}) 整份快照
"""
from __future__ import annotations

import queue
import threading
from qianwork import OPTIONS as WORK_OPTIONS
import contextlib

# v16 起面板是 Windows 传统样式: 系统标题栏 + 系统灰底 + ttk 原生控件。
# 下面这几枚颜色只用来兜底色, 不再自绘卡片; 立绘和气泡仍用原来那套深靛蓝。
FACE = "#f0f0f0"         # Windows 传统的对话框灰底
EDGE = "#a0a0a0"         # 原生凹边框
SUB = "#444444"          # 只读行那种"不能改"的灰字
TIP_BG = "#ffffe1"       # 经典 Windows 提示泡的黄
UI_FONT = "Microsoft YaHei UI"

PANEL_W = 900            # 逻辑像素, 实际尺寸 = 下列数值 * scale(v18 十九页要 834px)
PANEL_H = 648
TITLE = "千小姐 · 配置面板"
FOOT_HINT = "改一项当场生效 · 最小化进任务栏 · Esc 或 × 收起"

# 不是 settings.json 里的键, 而是"她替你去动一下/去读一眼现场"的行:
#   @autostart 改的是注册表 Run 项;
#   v17 那十四个 + v18 那四个 @ 开头的行要么是动作按钮(cycle, 文字由主线程快照给),
#   要么是后台线抄回来的读数(readonly) —— 面板自己从不碰磁盘和网络。
KEY_AUTOSTART = "@autostart"

# 控件类型: 布尔 / 单选枚举 / 多选枚举 / 整数 / 小数 / 字符串 / 密文 /
#           长文本 / 逗号列表 / 只读 / 点一下换下一个 / 点一下替我改系统
KINDS = ("bool", "enum", "multi", "int", "num", "str", "secret",
         "text", "list", "readonly", "cycle", "switch")

# --------------------------------------------------------------------------- 规格
# 每行为（键, 名称, 控件, 值域, 一句话说明）。
#   enum/multi 的值域 = [(值, 显示名), ...]
#   int/num     的值域 = (最小, 最大, 步长)
#   其余控件的值域留 None
SPEC = [
    ("外观", [
        ("life_mode", "场景模式", "enum", [("desk","工作"),("friend","陪伴"),("play","娱乐"),("sleep","睡眠")],
         "工作只保留生活提醒，陪伴自然闲聊，娱乐可点扇猜心情，睡眠暂停主动消息。"),
        ("live_face", "动态表情与姿态", "bool", None, "青岚与初雪支持局部表情。青岚还支持全身动作，关闭后使用原立绘。"),
        ("idle_poses", "自主动作", "bool", None, "青岚偶尔读书、饮茶或展扇。工作时降低频率，勿扰期间暂停。"),
        ("follow_gaze", "视线跟随", "bool", None, "只在鼠标靠近人物时改变视线，光标位置不保存也不发送。"),
        ("character_cues", "性格与互动延续", "bool", None, "默认人设延续近期互动的语气，关闭后仍保留原有心情引擎。"),
        ("name", "她的称呼", "str", None, "气泡台词里对你们俩的称呼"),
        ("asset", "立绘皮肤", "str", None, "assets 文件夹里的 png 文件名, 换皮肤就改这里"),
        ("pet_height", "立绘高度", "int", (180, 760, 20), "像素; 一屏幕嫌挤就调小一点"),
        ("opacity", "不透明度", "num", (0.3, 1.0, 0.05), "0.30 薄得像层雾, 1.00 完全不透"),
        ("show_hud", "显示 HUD", "bool", None, "卡片顶上那条用量 HUD"),
        ("show_detail", "显示明细", "bool", None, "把请求数/费用/缓存命中率摊开"),
        ("show_sparkline", "24 小时柱状图", "bool", None, "卡片里那排按小时的小柱子"),
        ("phrases", "气泡台词", "bool", None, "关掉她就只默默待着, 一个字都不说"),
        ("pos", "窗口位置", "readonly", None, "拖动立绘自动记进 settings.json"),
        ("anchor", "立绘锚点", "readonly", None, "脚底中点的屏幕坐标; 气泡怎么长她都不挪窝"),
    ]),
    ("用量", [
        ("only_when_codex_running", "只在 Codex 运行时显示", "bool", None, "关掉 = 她一直待在桌面上"),
        ("app_type", "统计范围", "enum", [("all", "全部"), ("codex", "Codex"), ("claude", "Claude")],
         "从 ccusage 数据库里挑哪一家的账单"),
        ("budget_tokens", "24h 额度", "int", (0, 500000000, 1000000), "填 0 = 不显示额度进度条"),
        ("refresh_seconds", "刷新间隔", "int", (5, 600, 5), "秒; 工作线程轮询用量数据库的节奏"),
        ("db_path", "数据库路径", "str", None, "留空 = ~/.cc-switch/cc-switch.db"),
    ]),
    ("工作", [
        ("work_scene","工作场景","enum",WORK_OPTIONS,"每个场景各保存一份任务清单，切换场景不会清空进度。"),
        ("work_detect","推荐工作场景","bool",None,"默认关闭。开启后只在本机按前台程序名推荐，不读取标题或文件内容，不自动切换。"),
        ("@work_card","任务进度","readonly",None,"勾选可撤销。任务名称和进度保存在本机的千小姐任务.json。"),
    ]),
    ("生活", [
        ("@day_now", "当前时段与下一项", "readonly", None, "使用电脑的本地时钟，休眠恢复后直接切换到当前时段。"),
        ("daily_enabled","按作息生活","bool",None,"关闭后恢复原有的低频随机动作，暂停生活统计。"),
        ("daily_plan","每日时间表","str",None,"从晨起开始，使用 24 小时制。周末延后另算，时间表不会修改生活提醒。"),
        ("daily_weekend","周末延后（分钟）","int",(0,90,15),"周六、周日从晨起至夜眠整体顺延，可设 0 至 90 分钟。"),
        ("daily_interest","兴趣偏好","enum",[("auto","随互动"),("book","读书"),("tea","品茶"),("fan","赏扇")],"随互动只参考近七天主动发起的共同活动。也可以指定偏好。"),
        ("@day_hobby","当前偏好","readonly",None,"没有明显偏好时按时段安排。"),
        ("@day_count","今天的活动","readonly",None,"合计自主活动和共同活动。动作演示、预览和睡眠不计入。"),
        ("daily_history","本机七日手记","bool",None,"仅记录日期和各活动次数。关闭后暂停记录，已有数据保留，不参与偏好计算。"),
        ("@day_week","近七天手记","readonly",None,"自主动作持续 3 秒以上才会记录。不会记录聊天和屏幕内容。"),
    ]),
    ("对话", [
        ("chat_enabled", "对话总开关", "bool", None, "关掉就退回纯用量桌宠, 不再开口聊天"),
        ("api_base", "接口地址", "str", None, "默认走 CC Switch 的本地代理"),
        ("api_key", "接口密钥", "secret", None, "留空 = 不带头; 直连第三方 API 才要填"),
        ("chat_model", "对话模型", "cycle", None, "点一下换下一个(向代理要模型列表)"),
        ("chat_hotkey", "对话热键", "str", None, "改完当场重新注册; 被占用会退到候选键"),
        ("chat_hotkey_fallbacks", "热键候选", "list", None, "逗号分隔, 主热键被占就依次试"),
        ("chat_show", "对话记录常驻", "bool", None, "有记录就挂在卡片上, 不用等下次聊天"),
        ("chat_show_turns", "卡片保留轮数", "int", (1, 12, 1), "卡片里最多显示最近几轮"),
        ("chat_linger", "卡片停留秒数", "int", (0, 600, 5), "最后一次对话后再挂多久; 0 = 立刻收"),
        ("hide_hotkey", "隐身热键", "str", None,
         "一键让她从桌上消失/回来; 被占用会退到候选键"),
        ("hide_hotkey_fallbacks", "隐身键候选", "list", None,
         "逗号分隔, 主键被别的应用占了就依次试"),
        ("detail_hotkey", "明细开关键", "str", None, "一键收起/摊开卡片上的对话明细; 改完当场重绑"),
        ("detail_hotkey_fallbacks", "明细键候选", "list", None, "逗号分隔, 主键被别的应用占了就依次试"),
        ("chat_turns", "上下文轮数", "int", (1, 40, 1), "每次请求带几轮历史"),
        ("chat_max_tokens", "回复 token 上限", "int", (64, 4000, 50), "她一次最多说这么多 token"),
        ("chat_timeout", "请求超时", "int", (5, 180, 1), "秒; 超时就本地兜底一句"),
        ("chat_temperature", "温度", "num", (0.0, 2.0, 0.1), "越大越发散, 越小越稳"),
        ("chat_ui_scale", "对话窗口大小", "num", (0.5, 1.5, 0.05), "输入条/对话卡片/复盘窗一起缩放; 嫌大就调小, 改完当场重开生效"),  # RXH@2026 v24 输入条瘦身面板行, v25 改名并热生效
        ("chat_thinking", "允许长篇推理", "bool", None, "开了她先在心里想一大段, 费 token"),
        ("chat_reasoning_effort", "推理强度", "enum",
         [("", "跟随默认"), ("low", "低"), ("medium", "中"), ("high", "高")], "留给模型的 reasoning_effort"),
        ("chat_system", "自定义人设", "text", None, "留空 = 用 chat.py 里内置的千小姐人设"),
        ("chat_log_name", "对话日志文件名", "str", None, "她的记忆本体; 删掉里面的话就忘掉"),
        ("chat_log_enabled", "写对话日志", "bool", None, "关掉就不落 TXT, 也不从 TXT 认记忆"),
        ("chat_memory_enabled", "长期记忆", "bool", None, "把更早的对话压成摘要带上"),
        ("chat_memory_chars", "长期记忆字数", "int", (0, 8000, 100), "摘要的字数预算; 0 = 只带最近几轮"),
    ]),
    ("学习", [
        ("learn_enabled", "学习总开关", "bool", None, "关掉她就不再琢磨你, 也不带档案"),
        ("learn_file_name", "档案文件名", "str", None, "删掉这个 TXT = 重新认识你"),
        ("learn_min_msgs", "攒够几句再学", "int", (2, 400, 1), "新对话够这么多句才自动学一次"),
        ("learn_min_minutes", "两次学习间隔", "int", (0, 1440, 5), "分钟; 0 = 不设间隔"),
        ("learn_chars", "档案注入字数", "int", (0, 4000, 50), "写进 system 的预算; 0 = 不注入"),
        ("learn_max_tokens", "写档案 token", "int", (100, 4000, 50), "让她自己整理档案时的上限"),
        ("learn_sample_turns", "学习样本句数", "int", (4, 200, 2), "学习时最多带几句真实对话当样本"),
        # ---- RXH@2026: 实时学习与训练范围闸门(learn.py / study.py 读这几个键) ----
        ("learn_realtime_enabled", "实时学习", "bool", None,
         "开着: 每聊完一轮就增量学一次(受下面间隔节流)"),
        ("learn_realtime_gap_seconds", "实时学习间隔", "int", (10, 3600, 10),
         "秒; 两轮实时学习之间至少隔这么久"),
        ("learn_scope_limited", "训练范围闸门", "bool", None,
         "只认「对话内容 + 学习文件夹」当教材; 关掉 = 学习还能吃全盘索引"),
        ("learn_inbox_dir", "学习文件夹", "str", None,
         "桌宠目录下的投放位: 文本文件丢进去她就学, 删掉就不再学"),
        ("learn_word_enabled", "Word 教材", "bool", None,
         "开着才把 .docx 当教材：抽出正文，连同对话交由公用 AI 消化"),
        ("learn_manual_only", "教材仅手动", "bool", None,
         "开着: 学习文件夹的教材不会自动消化, 只有点「现在学一次」才读进去"),
        ("confirm_textbook", "手动学习与研读前确认", "bool", None,
         "开启后，手动学习、全文研读仅从右键确认后启动。后台对话学习不取新教材。"),
        ("study_doc_enabled", "研读教材", "bool", None,
         "开着才允许「研读教材」把整本教材逐段啃完; 关掉菜单点了只报开关关了"),
        ("study_chunks_per_run", "每轮研读段数", "int", (1, 40, 1),
         "点一次「研读教材」最多读几段; 一次读不完没关系, 下次接着读"),
        ("study_chunk_chars", "研读分段字数", "int", (600, 8000, 100),
         "每隔多少字算一段交给公用 AI 提炼要点"),
        ("study_run_seconds", "每轮研读上限", "int", (30, 1800, 10),
         "秒; 一轮研读最多跑这么久, 到点自己收工, 剩下的下次接着读"),
        ("study_note_chars", "研读笔记字数上限", "int", (800, 26000, 100),
         "超过此字数时压缩较早的笔记。"),
        ("study_inject_chars", "研读笔记注入", "int", (0, 6000, 50),
         "字; 她读到的笔记带进对话的预算, 0 = 不带(只存档不上嘴)"),
    ]),
    # ---- RXH@2026 v19: 联网查询(websearch.py / chat.py 读这几个键) ----
    ("联网查询", [
        ("web_search_enabled", "联网查询", "bool", None,
         "他说「帮我查查…」这类话时, 她真联网搜一轮再答; 没网会如实说搜不动"),
        ("web_search_top_n", "投喂条数", "int", (1, 20, 1),
         "一次最多喂她几条搜索结果"),
        ("web_search_timeout_sec", "搜索超时", "int", (2, 60, 1),
         "秒; 打一个搜索引擎的单次超时"),
        ("web_search_probe_sec", "联网判断超时", "int", (1, 15, 1),
         "秒; 判断在不在线的超时"),
        ("web_search_engines", "搜索引擎", "str", None,
         "逗号分隔优先级, 如 bing,baidu; ddg 国内直连常超时"),
        # RXH@2026 v20: 原生搜索 / 结果缓存 / 每小时上限 —— 三键与 launcher.DEFAULTS 对应
        ("web_native_search", "原生搜索", "bool", None,
         "当前路由是百炼/DashScope 时直接让模型自带搜索查, 其它路由走网页抓取"),
        ("web_search_cache_sec", "结果缓存", "int", (0, 3600, 60),
         "秒; 同一查询词这段时间内直接复用上次的搜索结果, 0=每次都真搜"),
        ("web_search_max_per_hour", "每小时上限", "int", (1, 200, 1),
         "每小时最多真搜几次; 缓存命中不计, 防着她连环查烧额度"),
        # RXH@2026 v21: 卡片末尾的联网来源 —— 与 launcher.DEFAULTS 同名键对应
        ("web_show_sources", "显示联网来源", "bool", None,
         "查到来源时在对话卡片末尾加最多两行「来源 · 标题」; 关掉就只给结论"),
        # ---- RXH@2026 v25: 搜索结果语义重排(websearch.py rank_results 读, 坏一条退一条) ----
        ("web_search_embed", "语义重排", "bool", None,
         "开=搜完再用 embedding 按语义相似度重排, 最贴题的排前面; 嵌入调不通自动退回原顺序, 绝不因此搜不了"),
        ("web_search_embed_model", "重排嵌入模型", "str", None,
         "走同一条 CC Switch 路由的 /v1/embeddings, 如 text-embedding-v3; 留空=不开重排"),
    ]),
    ("搭话", [
        ("proactive_enabled", "主动搭话", "bool", None, "关掉她就只被动回答, 绝不开口"),
        ("proactive_freq", "搭话频率", "enum",
         [("slow", "慢"), ("normal", "适中"), ("lively", "活泼")], "档位; 想更细就改下面四个数字"),
        ("proactive_min_minutes", "最少隔几分钟", "int", (0, 600, 1), "0 = 跟档位"),
        ("proactive_max_minutes", "最多隔几分钟", "int", (0, 1440, 5), "0 = 跟档位"),
        ("proactive_max_per_hour", "每小时最多几句", "int", (0, 20, 1), "0 = 跟档位; 这是硬上限"),
        ("proactive_quiet_minutes", "聊完安静几分钟", "int", (0, 120, 1), "0 = 跟档位"),
        ("proactive_boot_delay_minutes", "开机先憋几分钟", "int", (0, 120, 1), "别一上来就搭话"),
        ("proactive_night_quiet", "深夜不吵", "bool", None, "深夜区间里绝不主动开口"),
        ("proactive_night_hours", "深夜区间", "str", None, "小时, 形如 23-6, 支持跨零点"),
        ("proactive_watch_system", "愿意聊电脑上的动静", "bool", None, "你回来了/拔电了/盘快满了"),
        ("proactive_share_news", "愿意聊见闻", "bool", None, "把抓到的见闻捡着讲给你听"),
        ("proactive_mute_fullscreen", "你全屏时不打扰", "bool", None, "看片/开会时她自动闭嘴"),
        ("proactive_cooldown_scale", "同类话题冷却倍数", "num", (0.2, 5.0, 0.1), "越大越不啰嗦"),
        ("proactive_max_tokens", "搭话 token 上限", "int", (64, 800, 10), "搭话只要一句, 别长篇大论烧 token"),
        ("proactive_timeout", "搭话超时", "int", (5, 120, 1), "秒; 超了就换成兜底句"),
        ("proactive_max_chars", "那句话最长几字", "int", (20, 400, 5), "气泡里那句的字符上限"),
        # ---- RXH@2026 v30: 说话预算 —— 提醒/小结/里程碑/搭话共用一道开口罩 ----
        ("talk_budget_on", "说话预算", "bool", None,
         "开=她开口前先数一眼今天的话; 关掉就各层想说就说"),
        ("talk_min_gap_sec", "两句之间至少隔几秒", "int", (0, 600, 5),
         "秒; 0 = 不限隔多久, 默认 25 秒内不连着开口"),
        ("talk_max_per_hour", "每小时最多主动说几句", "int", (0, 99, 1),
         "句; 0 = 不限, 超了就咽回去(回答你说话不算在内)"),
        ("talk_night_quiet", "深夜也管着嘴", "bool", None,
         "开=深夜区间里她一律不主动开口; 默认关"),
        ("talk_night_hours", "深夜区间", "str", None,
         "小时, 形如 23-6, 支持跨零点; 写坏当没写"),
        ("@talkbudget_status", "说话预算此刻", "readonly", None,
         "间隔/每小时额度/夜间静默 + 本小时已说几句 + 一共咽回几句"),
    ]),
    ("见闻", [
        ("digest_enabled", "抓见闻", "bool", None, "关掉就没有新话题可讲"),
        ("digest_file_name", "见闻文件名", "str", None, "你可以自己往里加话题, 她照样读"),
        ("digest_sources", "话题源", "multi",
         [("ithome", "IT之家"), ("sspai", "少数派"), ("zhihu", "知乎"), ("toutiao", "头条"),
          ("hitokoto", "一句话"), ("weather", "天气")], "勾选她愿意聊哪几路; 全在联网线程里跑"),
        ("digest_city", "天气城市", "str", None, "wttr.in 认这个名字"),
        ("digest_refresh_minutes", "重抓间隔", "int", (10, 720, 5), "分钟; 两轮见闻之间的最小间隔"),
        ("digest_timeout", "单源超时", "int", (2, 60, 1), "秒; 一个话题源最多等这么久"),
    ]),
    ("感官", [
        ("senses_away_minutes", "离开多久算出门", "int", (1, 240, 1), "超过这么久, 回来才算「你回来了」"),
        ("senses_gone_minutes", "走神阈值", "int", (1, 240, 1), "这么久没碰键鼠, 她觉得你走神了"),
        ("senses_disk_low_gb", "磁盘报警线", "int", (1, 500, 1), "系统盘低于这么多 G 她就提醒"),
    ]),
    ("心情", [
        ("emotion_enabled", "喜怒哀乐", "bool", None, "关掉 = 她一直平平静静"),
        ("emotion_sensitivity", "敏感度", "num", (0.2, 2.5, 0.1), "同一件事在她心里能掀多高"),
        ("emotion_persist", "心情存档", "bool", None, "关掉 = 每次开机都是张白纸"),
        ("mood_file_name", "心情文件名", "str", None, "删掉 = 重新做个人"),
    ]),
    ("只读眼睛", [
        ("file_view_enabled", "允许翻文件", "bool", None, "只读: 不写、不删、不改名, 也只在你开口问时才看"),
        ("file_view_roots", "可看范围", "list", None, "逗号分隔; desktop 是桌面别名, 例如 D:\\, desktop"),
        ("file_view_max_chars", "上下文总字数", "int", (200, 8000, 100), "整段塞给对话的字数上限"),
        ("file_view_max_bytes", "单文件字节", "int", (1000, 2000000, 10000), "单个文件最多读这么多字节"),
        ("file_view_excerpt_chars", "单文件摘字", "int", (100, 4000, 50), "单个文件正文最多摘这么多字"),
        ("file_view_scan_ms", "一次最多扫几毫秒", "int", (200, 10000, 100), "超时就没扫到的照实说"),
        ("file_view_max_entries", "最多看几条目", "int", (500, 200000, 500), "一次提问最多遍历这么多个条目"),
        ("file_view_max_depth", "目录最多下几层", "int", (1, 12, 1), "目录树往下走的深度上限"),
        ("file_view_list_items", "列目录报几条", "int", (4, 200, 2), "列一个目录最多报几条"),
        ("file_view_search_hits", "搜索命中报几条", "int", (2, 100, 1), "搜索/最近/内容命中最多报几条"),
    ]),
    ("路由", [
        ("route_gate_enabled", "路由闸门", "bool", None,
         "开 = 发请求之前先核对 CC Switch 走的是哪一路; 关 = 不看路由直接发"),
        ("route_mode", "她的自我定位", "enum",
         [("daily", "日常"), ("study", "学习"), ("temp", "临时处理")],
         "只是她对当前路由的判断; 切换始终由你在 CC Switch 里手点"),
        # ---- RXH@2026: 学习模式放行公用路由(router.gate 用), 本地路由仍是首选 ----
        ("study_allow_public", "学习允许公用AI", "bool", None,
         "开: CC Switch 指着公用 AI 时学习照跑(素材已过范围闸门+脱敏); 关: 学习只认U盘本地路由"),
        ("local_provider_name", "U 盘本地供应商", "str", None,
         "CC Switch 里那一路的显示名; 关着 study_allow_public 时学习模式要求它探活通过"),
        ("public_provider_names", "公用供应商", "list", None,
         "逗号分隔, 按顺序探活; 日常对话和搭话都走这几路"),
        ("route_probe_timeout_sec", "探活超时", "int", (1, 30, 1),
         "秒; 向 CC Switch 问一句状态最多等这么久"),
        # ---- RXH@2026 v21: 路由切换感知(router.py 读这两个键) ----
        ("route_watch_enabled", "路由切换感知", "bool", None,
         "cc-switch 切了当前路由时她冒泡提示一句; 关掉就完全不盯路由变化"),
        ("route_watch_sec", "路由感知间隔", "int", (15, 600, 15),
         "秒; 她多久看一眼 CC Switch 此刻是哪一路"),
        ("@route_status", "路由此刻", "readonly", None,
         "后台线抄回来的读数, 面板从不为它去碰网络"),
        ("@route_recheck", "重新探一次", "cycle", None,
         "点一下 = 丢掉缓存, 重新问一遍 CC Switch 此刻是谁在通"),
    ]),
    ("记忆", [
        ("memory_db_enabled", "SQLite 记忆库", "bool", None,
         "开 = 对话之外再攒一份事实/事件记忆; 关 = 只靠对话 TXT"),
        ("memory_db_name", "记忆库文件名", "str", None,
         "单个 .db 文件, 就放在桌宠文件夹下面"),
        ("memory_decay_factor", "事件衰减系数", "num", (0.5, 1.0, 0.01),
         "每轮事件记忆强度乘这个数; 事实类不衰减"),
        ("memory_decay_hours", "多久老化一轮", "int", (1, 720, 1),
         "小时; 到点才乘一次衰减系数"),
        ("memory_reinforce", "召回强化增量", "num", (0.0, 0.5, 0.01),
         "被想起来一次就加这么多强度"),
        ("memory_forget_threshold", "遗忘阈值", "num", (0.0, 0.9, 0.01),
         "低于这条就不再召回, 但记录仍留着"),
        ("memory_recall_min", "至少召回几条", "int", (0, 10, 1),
         "拼进 system 的记忆条数下限"),
        ("memory_recall_max", "最多召回几条", "int", (1, 10, 1),
         "条数上限(和成长阶段一起决定此刻取几条)"),
        ("memory_stage_baby", "幼儿期门槛", "int", (5, 500, 5),
         "记忆攒够这么多条就升级 —— 用记忆量模拟成长"),
        ("memory_stage_toddler", "少年期门槛", "int", (20, 2000, 10),
         "再攒够这么多条就是少年期了"),
        ("@memory_status", "记忆库此刻", "readonly", None,
         "事实/事件/沉睡/召回各多少条, 现在算到哪一阶段"),
        ("@memory_decay", "手动老化一轮", "cycle", None,
         "点一下 = 现在就把事件强度乘一遍衰减系数"),
        ("@memory_rebuild", "整份重建记忆库", "cycle", None,
         "点一下 = 照对话 TXT 从头抽一遍事实与事件"),
    ]),
    ("统学", [
        ("study_enabled", "统一学习总开关", "bool", None,
         "关掉 = 菜单和面板里的学习动作全部拒绝执行"),
        ("study_workspace_root", "训练工作区", "str", None,
         "F 盘那块不占 300MB 的地方; 数据集与适配器都写这儿"),
        ("study_scan_roots", "只读扫描范围", "list", None,
         "逗号分隔; desktop 是桌面别名。只看不写, 一个字节都不改"),
        ("study_exclude_dirs", "排除目录", "list", None,
         "程序目录一律不学: 按目录名整段跳过"),
        ("study_exclude_ext", "排除后缀", "list", None,
         "可执行文件与程序依赖库的后缀, 学不到也不该学"),
        ("study_include_ext", "只收这些后缀", "list", None,
         "留空 = 除了排除项全收; 填了就只收这些后缀"),
        ("study_max_entries", "最多索引几条", "int", (100, 200000, 100),
         "本地索引的条目上限, 超了就停"),
        ("study_max_depth", "目录最多下几层", "int", (1, 12, 1),
         "扫描递归深度上限"),
        ("study_scan_slice_ms", "一轮最多扫几毫秒", "int", (20, 2000, 10),
         "扫描切片预算, 免得把桌宠卡成幻灯片"),
        ("study_excerpt_chars", "单文件摘字", "int", (50, 4000, 50),
         "进数据集之前每份文件只留这么多字的摘要"),
        ("study_skip_log_name", "只读跳过记录", "str", None,
         "打不开/读不了的文件记在这一份里, 绝不重试也不提权"),
        ("study_excerpts_per_job", "一次作业几条", "int", (10, 5000, 10),
         "每轮统一学习带多少条本地摘要进数据集"),
        # ---- RXH@2026 v21: 学习数据自动备份(watchdog.py 读这四个键) ----
        ("study_backup_enabled", "学习数据自动备份", "bool", None,
         "开 = 看门狗按下面的间隔把档案/对话日志这些学习数据备份一份"),
        ("study_backup_interval_hours", "自动备份间隔", "int", (1, 168, 1),
         "小时; 两次自动备份之间至少隔这么久"),
        ("study_backup_keep", "备份保留份数", "int", (1, 30, 1),
         "自动备份只留最近这几份, 超了删最旧的"),
        ("study_backup_dir", "备份目的地", "str", None,
         "自由文本路径; 留空 = 程序自动选目的地"),
        ("lora_rank", "LoRA 秩", "int", (2, 64, 2),
         "适配器秩; 越大越占地方也越慢"),
        ("lora_alpha", "LoRA alpha", "int", (4, 128, 4),
         "缩放系数, 一般取秩的两倍"),
        ("lora_lr", "学习率", "str", None,
         "写成 0.0002 这样的小数; 滑轨只到两位小数, 所以留文本格"),
        ("lora_epochs", "训练轮数", "int", (1, 20, 1),
         "数据集在 U 盘上跑几遍"),
        ("lora_batch", "批量大小", "int", (1, 16, 1),
         "多少个样本一批"),
        ("replay_mix_percent", "防遗忘回放比例", "int", (0, 60, 1),
         "第二次起混多少比例的老样本; 需求书要 10 到 30"),
        # ---- RXH@2026 v25: 补齐两把早就进默认表却没上面板的旋钮(study/trainer 读) ----
        ("study_min_samples", "起练门槛", "int", (10, 500, 10),
         "数据集不足这个数就停在数据集这一步, 不打包不开练"),
        ("train_timeout_sec", "训练超时", "int", (60, 7200, 60),
         "秒; 一轮训练子进程最多跑这么久, 到点整组强杀, 不留孤儿进程过夜"),
        ("@study_status", "学习此刻", "readonly", None,
         "在不在跑 / 到哪一步 / 索引多少条 / 下次打包口径"),
        ("@study_start", "启动统一学习", "cycle", None,
         "点一下 = 走 preflight, 路由不对就地拒绝"),
        ("@study_cancel", "喊停这一轮", "cycle", None,
         "点一下 = 给作业打停止标记"),
    ]),
    ("打包", [
        ("pack_first_scope", "第一次打包范围", "enum",
         [("dialog", "只有对话"), ("dialog_new", "对话+本地新增")],
         "需求书 §5: 第一次只交对话数据"),
        ("pack_later_scope", "第二次起范围", "enum",
         [("dialog", "只有对话"), ("dialog_new", "对话+本地新增"), ("new", "只有新增")],
         "默认对话 + 自上次学习以来的本地新增"),
        ("pack_max_mb", "打包数据量上限", "int", (10, 2000, 10),
         "MB(算压缩前原始字节, 不是 zip); 超了就报错终止本次学习, 不分包不截断"),
        ("pack_out_dir", "zip 输出子目录", "str", None,
         "相对桌宠文件夹; 不许往别处写"),
        ("pack_delete_scope", "打完清什么", "enum",
         [("none", "什么都不删"), ("staging", "只标已学完"),
          ("learned_index", "再清索引摘要")],
         "只碰桌宠自己生成的记录; 对话 TXT 的去留由审核说了算"),
    ]),
    ("空间", [
        ("space_total_mb", "总额度", "int", (50, 2000, 10),
         "桌宠自有文件的总量; U 盘模型和训练工作区不算在内"),
        ("space_models_mb", "模型预留额度", "int", (0, 1500, 5),
         "MB; 三池之一"),
        ("space_rawdb_mb", "原始数据库额度", "int", (0, 1500, 5),
         "MB; 记忆库/索引/待学数据"),
        ("space_result_mb", "结果库额度", "int", (0, 1500, 5),
         "MB; 学习产出/打包产物/日志"),
        ("space_warn_percent", "提醒水位", "int", (10, 100, 5),
         "总量到这个百分比开始提醒"),
        ("space_alarm_percent", "告警水位", "int", (10, 100, 5),
         "总量到这个百分比她就不高兴了"),
        ("compress_enabled", "允许压缩", "bool", None,
         "只压桌宠自己下面的东西; 用户盘上的原始文件一个都不压"),
        ("compress_targets", "压缩清单", "multi",
         [("logs", "日志"), ("old_adapters", "旧适配器"),
          ("learned_dialogs", "已学完的对话备份"), ("pack_intermediates", "打包中间产物")],
         "勾中的才是压缩对象; 压完校验不过就回滚"),
        ("compress_level", "压缩级别", "int", (1, 9, 1),
         "gzip 级别, 9 最狠也最慢"),
        ("compress_trigger_percent", "到几成就自动压", "int", (10, 95, 5),
         "总量水位过这条线, 巡检时自动压一轮"),
        ("compress_log_days", "日志压几天前的", "int", (1, 365, 1),
         "超过这么多天的日志才进压缩包"),
        ("adapters_keep", "适配器留几份", "int", (1, 20, 1),
         "只留最近这么几份 LoRA, 更老的压起来"),
        ("@quota_status", "空间此刻", "readonly", None,
         "总量与三池各用了多少、有没有越线"),
        ("@compress_run", "现在压一次", "cycle", None,
         "点一下 = 不等水位, 照压缩清单立刻走一轮"),
    ]),
    ("审核", [
        ("review_enabled", "对话要人工审", "bool", None,
         "关 = 每句都默认保留(不推荐: 学习数据就没人把关了)"),
        ("review_batch_size", "一次摊开几句", "int", (4, 400, 4),
         "审核窗一轮最多列这么多句; 审过的前缀算已保留"),
        ("@review_status", "待审此刻", "readonly", None,
         "还有几句没审 / 水位到哪 / 留下多少"),
        ("@review_open", "审核窗开关", "cycle", None,
         "点一下摊开待审清单; 没勾中的当场从对话 TXT 里删掉"),
    ]),
    ("临时", [
        ("temp_public_enabled", "允许借公用 AI", "bool", None,
         "默认关; 开了才谈得上临时处理"),
        ("temp_public_scopes", "允许哪些数据", "multi",
         [("text", "现敲的一段话"), ("question", "外务查询"),
          ("dialog", "某几句对话"), ("file", "某个文件")],
         "只有列在这里的范围才允许临时发给公用 AI"),
        ("temp_confirm_before_send", "发送前先看摘要", "bool", None,
         "开 = 第二下才真发; 关 = 点一下就走(不推荐)"),
        ("temp_result_save", "结果留在本地", "bool", None,
         "开 = 结果写进桌宠下的临时目录; 永远不进学习库"),
        ("temp_dialog_lines", "带最近几句", "int", (1, 20, 1),
         "临时处理某几句对话时取最近几句"),
        ("temp_excerpt_chars", "文件摘字", "int", (100, 4000, 50),
         "临时处理某个文件时只发这么多字"),
        ("temp_max_send_chars", "单次最多发几字", "int", (100, 8000, 100),
         "最小信息原则的硬闸"),
        ("temp_max_tokens", "回复 token 上限", "int", (50, 4000, 50),
         "临时处理要的是结论, 不是长篇"),
        ("temp_reply_chars", "结果留几字", "int", (50, 4000, 50),
         "她读给你听或落地时保留的长度"),
        ("temp_timeout_sec", "临时处理超时", "int", (5, 180, 5),
         "秒; 超时就老实说没回音"),
        ("temp_model", "指定模型", "str", None,
         "留空 = 用公用那一路的默认模型"),
        ("temp_system_prompt", "临时指令", "text", None,
         "只对这一次请求生效, 不改她的人设"),
        ("temp_result_dir", "结果子目录", "str", None,
         "相对桌宠文件夹; 只在上面那项开着时才写"),
        ("temp_list_lines", "清单显示几行", "int", (1, 50, 1),
         "临时处理清单一次报几条"),
        ("@temp_status", "临时处理此刻", "readonly", None,
         "开关 / 允许范围 / 上一条结果"),
        ("@temp_run", "借一次公用 AI", "cycle", None,
         "第一下看要发什么, 第二下才发出去"),
    ]),
    ("合规", [
        ("redact_enabled", "发送前脱敏", "bool", None,
         "手机号/身份证/密钥这类一律先遮掉"),
        ("anonymize_check", "匿名化校验", "bool", None,
         "开 = 学习与打包前再检一遍能不能反推到人"),
        ("abstraction_level", "抽象化程度", "enum",
         [("摘要", "摘要"), ("关键词", "关键词"), ("原话", "原话")],
         "留在本地的输入侧记成什么形状; 原话最占地方也最敏感"),
        ("backup_path", "异地备份路径", "str", None,
         "留空 = 不备份; 只备份匿名化之后的结果"),
        ("backup_region", "备份在哪一境", "enum",
         [("domestic", "境内"), ("overseas", "境外")],
         "选境外时含个人信息的目录会被挡住"),
        ("log_keep_days", "日志保留天数", "int", (1, 365, 1),
         "启动时按这一项裁 pet.log"),
    ]),
    ("戳一戳", [
        ("pokeai_enabled", "戳一下现编一句", "bool", None,
         "关掉就退回她原本那句本地台词, 一个字都不多问"),
        ("pokeai_replace", "换掉本地台词", "bool", None,
         "开 = 只说 AI 现编那句; 关 = 本地句先应一声, AI 那句随后补上"),
        ("pokeai_env_parts", "带哪些环境", "multi",
         [("nature", "自然环境"), ("machine", "电脑环境"),
          ("weather", "外面天气"), ("mood", "她的心情")],
         "只把这些状态报给 AI; 你和她说过的对话一句都不带(最小信息原则)"),
        ("pokeai_send_recent", "多带一句你说的话", "bool", None,
         "默认关; 开了也只带最近一句且先脱敏, 不附上下文"),
        ("pokeai_temperature", "随机度", "num", (0.2, 1.6, 0.05),
         "越大每次说得越不一样"),
        ("pokeai_max_tokens", "token 上限", "int", (32, 512, 8),
         "只要一句话, 别让它长篇大论"),
        ("pokeai_say_chars", "那句话最多几字", "int", (10, 120, 5),
         "气泡装得下的长度, 也写进给 AI 的规矩里"),
        ("pokeai_say_seconds", "气泡停几秒", "num", (2, 20, 0.5),
         "这一句在气泡里待多久"),
        ("pokeai_timeout_sec", "请求超时", "int", (2, 60, 1),
         "秒; 超了就只当她没现编出来"),
        ("pokeai_cooldown_sec", "两戳之间隔几秒", "int", (0, 600, 1),
         "防连点: 冷却期内戳她只用旧台词顶"),
        ("pokeai_max_per_hour", "每小时最多几句", "int", (1, 200, 1),
         "再密就改用旧台词, 不烧 token"),
        ("pokeai_write_txt", "写进台词本", "bool", None,
         "关 = 这一句只在气泡里说一遍, 不落盘"),
        ("pokeai_file_name", "台词本文件名", "str", None,
         "专门那个 TXT, 永远落在桌宠文件夹本层(计入原始数据库池)"),
        ("pokeai_max_lines", "本子最多留几条", "int", (5, 2000, 5),
         "超了以后每轮清扫忘掉一条(一次只丢一条, 不清空)"),
        ("pokeai_max_kb", "本子最多几 KB", "int", (4, 512, 4),
         "体积也是闸门: 超了同样每轮丢一条最生疏的"),
        ("pokeai_decay_factor", "遗忘系数", "num", (0.5, 0.995, 0.005),
         "每过一个衰减周期, 那一句的分量乘这个数"),
        ("pokeai_decay_hours", "衰减周期(小时)", "num", (1, 720, 1),
         "按每行自己的时间戳折算, 不是整本一起老"),
        ("pokeai_reinforce", "重提加深", "num", (0, 0.5, 0.01),
         "同一句再讲一次, 分量加这么多(封顶 1)"),
        ("pokeai_forget_threshold", "遗忘线", "num", (0.05, 0.9, 0.01),
         "低过这条线才有资格被忘掉; 没到线一条都不丢"),
        ("pokeai_sweep_minutes", "多久扫一轮", "int", (1, 720, 1),
         "按墙上时间节流; 一轮最多忘掉最低分那一条"),
        ("pokeai_reuse_saved", "没网时用旧句顶上", "bool", None,
         "路由不通时从台词本挑一句旧话, 而不是闷着"),
        ("pokeai_dup_hours", "几小时不重播", "num", (0, 168, 1),
         "这段时间内同一句不再新增一行, 只把它重新记牢"),
        ("pokeai_keep_env_in_txt", "本子里留环境", "bool", None,
         "行尾「# 当时:」那一小段留不留(嫌长可以关)"),
        ("@pokeai_status", "台词本此刻", "readonly", None,
         "开关 / 条数 / 上限 / 节流 / 最近一次的情况"),
        ("@pokeai_ask", "现在现问一句", "cycle", None,
         "照此刻的环境让 AI 现编一句(要走网络, 在后台线里做)"),
        ("@pokeai_forget", "忘掉最生疏的一句", "cycle", None,
         "手工替她忘一条: 只丢当前分数最低那句"),
        ("@pokeai_open", "打开台词本", "cycle", None,
         "用默认编辑器打开那个 TXT, 你可以自己删行改分量"),
    ]),
    ("交互", [
        # RXH@2026 v26: 让她更像一只真的活物 —— 声音 / 养数值 / 陪伴感
        ("sfx_on", "音效", "bool", None,
         "戳、摸、投喂、拎起落地都给一声; 全部本地合成, 不联网不下素材"),
        ("raising_enabled", "养成值", "bool", None,
         "饱腹 / 好感 / 精神三条值, 会饿会开心会困, 存在「千小姐养成.json」"),
        ("feed_decay_min", "饿得有多快", "int", (10, 720, 10),
         "隔这么久不吃东西, 饱腹就见底(小时更直观, 这里按分钟记)"),
        ("@raising_status", "她此刻的状态", "readonly", None,
         "三条值 + 距上次投喂多久 + 今天互动了多少回"),
        ("bounce_enabled", "落地弹一下", "bool", None,
         "把她扔下去时按落下的速度弹一弹, 轻放就不弹"),
        ("pet_hold_sec", "抚摸要按住几秒", "num", (0.2, 3.0, 0.1),
         "按住不放再松手 = 摸头; 短按仍是戳一下"),
        ("companion_mode", "键鼠陪伴", "bool", None,
         "只数你敲了多少下键盘、按了几次鼠标, 一个字都不看; 默认关"),
        ("@companion_status", "陪伴读数此刻", "readonly", None,
         "今天累计按键数 / 最近一次敲键盘是几分钟前(纯计数, 不落内容)"),
        ("persona", "人设包", "str", None,
         "留空 = 千小姐本人; 填 personas 里的文件夹名就换成那个人设"),
        ("@persona_status", "人设包此刻", "readonly", None,
         "扫到几个人设 / 当前用哪个 / 有没有换立绘和换系统设定"),
        # RXH@2026 v27: 她会照顾人了 —— 提醒 / 今日小结(待机小动作已下线)
        ("remind_water_on", "劝你喝水", "bool", None,
         "开着才劝; 你不在电脑前时她不会白劝"),
        ("remind_sit_on", "催你起身", "bool", None,
         "只数你在不在敲键盘鼠标, 不看内容"),
        ("remind_wrap_on", "提醒添衣", "bool", None,
         "每天到点说一句, 一天只说一次"),
        ("remind_water_min", "多久劝一次水", "int", (5, 600, 5),
         "分钟; 太频繁自己也烦"),
        ("remind_sit_min", "坐多久催起身", "int", (10, 600, 10),
         "连续这么久没停就催; 你走开超过下面这个时长就不算了"),
        ("remind_sit_idle_min", "离开多久算休息", "int", (1, 120, 1),
         "分钟; 这段空档从久坐里扣掉"),
        ("remind_wrap_at", "几点提醒添衣", "str", None,
         "写 18:30 这样的时间; 说错格式她会照默认时间走"),
        ("@remind_status", "提醒此刻", "readonly", None,
         "四项开关 + 下一次什么时候开口 + 今天已经劝了几次"),
        # RXH@2026 v27 收尾: "自己动一动"整组(开关/间隔/此刻读数)已下线 ——
        # 每帧微动作重建立绘, 拖动窗口时发飘; 呼吸浮动仍然在。
        # ---- RXH@2026 v30: 番茄钟(第四类提醒) / 松手吸附 / 成长卡读数 ----
        ("remind_focus_on", "专注番茄钟", "bool", None,
         "开着才切轮; 一轮到点说一声, 不看内容只看时长"),
        ("remind_focus_min", "一轮几分钟", "int", (5, 600, 5),
         "分钟; 一轮坐满这么久她就报一次"),
        ("snap_on_release", "松手贴边", "bool", None,
         "开=拖到离屏幕左右/底边很近时自动吸齐, 不再歪着悬在半空"),
        ("snap_margin", "贴边判定距离", "int", (8, 200, 4),
         "像素; 离边小于这个数才吸, 太大反而不听话"),
        ("@growth_card", "成长卡", "readonly", None,
         "阶段 + 饱腹/精神/好感 + 连续天数 + 今天互动轮数(后台算, 不卡主线程)"),
        ("recap_enabled", "今日小结", "bool", None,
         "到点自己回顾一遍今天都干了什么, 一句话"),
        ("recap_at", "几点说小结", "str", None,
         "写 21:30 这样的时间; 错过了当天不再补"),
        ("recap_file", "小结存成文件", "bool", None,
         "同时写一份 千小姐日报.txt, 想留档就开着"),
        ("streak_min_inter", "连击要互动几次", "int", (1, 200, 1),
         "一天不够这么多轮才算数；填 1 = 只要说过话就算"),
        ("persona_sample", "生成人设包样例", "bool", None,
         "没动过人设包时给一份能直接抄的模板; 你改过就不再碰"),
        # ---- RXH@2026 v31 生活层二期: 护眼/饭点/简报/音乐/成就/纪念日/乖点商店/隐身热键 ----
        ("remind_eyes_on", "护眼提醒", "bool", None,
         "开=每隔一阵催你看远处, 默认二十分钟一轮, 人离椅不催"),
        ("remind_eyes_min", "多少分钟护眼一轮", "int", (5, 180, 5),
         "分钟; 连续在屏幕前坐够这么久才催"),
        ("remind_meal_on", "饭点提醒", "bool", None,
         "到点催吃饭, 一顿一天只催一次, 过了点也不追着念"),
        ("remind_meal_at", "饭点表", "str", None,
         "写 12:00,18:30 这样的钟点, 逗号分隔; 空=用默认两顿"),
        ("brief_on", "早安简报", "bool", None,
         "每天到点说一句话: 天气+今天的账+该干什么; 默认关"),
        ("brief_at", "几点报简报", "str", None,
         "写 08:00 这样的时间; 错过这个点当天不再补"),
        ("music_on", "正在播放", "bool", None,
         "开=轮询系统在放什么歌, 换歌时提一句; 不联网不上传"),
        ("music_poll_sec", "听歌轮询间隔", "int", (15, 600, 15),
         "秒; 多久问一次后台播到哪首, 太小费电"),
        ("coin_shop_on", "好乖点商店", "bool", None,
         "投喂/摸头/专注轮攒乖点, 攒够了兑换随便说，勿扰始终免费"),
        ("feats_on", "成就册", "bool", None,
         "连签/专注/投喂到关口她主动说一句, 达成过的不重复报"),
        ("anniv_on", "纪念日提醒", "bool", None,
         "照着你填的清单, 到日子提前念叨一句"),
        ("anniv_list", "纪念日清单", "str", None,
         "写 认识=2023-05-01;生日=2024-03-09, 分号分隔, 年份缺省当今年"),
        ("anniv_lead_days", "提前几天念叨", "int", (0, 30, 1),
         "0=只在当天说"),
        ("@recap_status", "小结此刻", "readonly", None,
         "上次说了没 / 今天各项统计读数 / 日报文件在哪"),
    ]),
    ("系统", [
        (KEY_AUTOSTART, "开机自动启动", "switch", None, "改的是注册表 Run 项, 不是 settings.json"),
    ]),
]

_GROUP_ROWS = dict(SPEC)
GROUP_NAMES = list(_GROUP_ROWS)
_SEARCH_ROWS = tuple(
    ((group, key, name), (key+" "+name).casefold(),
     (group+" "+key+" "+name+" "+str(hint)).casefold())
    for group, rows in SPEC for key, name, _, _, hint in rows
)
ROWS = [行 for _, 行列表 in SPEC for 行 in 行列表]
ALL_KEYS = [行[0] for 行 in ROWS]
SETTING_KEYS = [k for k in ALL_KEYS if not k.startswith("@")]
PSEUDO_KEYS = [k for k in ALL_KEYS if k.startswith("@")]
NAME_OF = {行[0]: 行[1] for 行 in ROWS}      # 键 -> 中文名, 桌宠哼那句的时候用
KIND_OF = {行[0]: 行[2] for 行 in ROWS}      # 键 -> 控件类型, 密文之类不当众播报


def rows_of(group: str) -> list:
    """某一组的全部行(二维矩阵的一行)。"""
    return _GROUP_ROWS.get(group, [])


def check_spec() -> list:
    """自检 SPEC: 返回问题清单, 空列表就是干净的。"""
    bad = []
    seen = set()
    for key in ALL_KEYS:
        if key in seen:
            bad.append("键重复: %s" % key)
        seen.add(key)
    if len(GROUP_NAMES) != len(set(GROUP_NAMES)):
        bad.append("分组名有重复")
    for key, 名称, kind, opts, 说明 in ROWS:
        if kind not in KINDS:
            bad.append("%s 的控件类型不认识: %s" % (key, kind))
        if not 名称 or not 说明:
            bad.append("%s 少了名称或说明" % key)
        if kind in ("enum", "multi"):
            if not isinstance(opts, list) or not opts:
                bad.append("%s 的枚举值域不对" % key)
                continue
            labs = [lab for _, lab in opts]
            if len(labs) != len(set(labs)):
                bad.append("%s 的枚举显示名有重复" % key)
        if kind in ("int", "num"):
            if not isinstance(opts, tuple) or len(opts) != 3:
                bad.append("%s 的值域要 (最小, 最大, 步长)" % key)
                continue
            lo, hi, step = opts
            if not (lo < hi) or step <= 0:
                bad.append("%s 的值域不合法: %s" % (key, (lo, hi, step)))
            if kind == "int" and not all(float(v).is_integer() for v in (lo, hi, step)):
                bad.append("%s 是整数项, 值域却是小数: %s" % (key, (lo, hi, step)))
        if kind in ("bool", "switch", "str", "secret", "text", "list", "readonly", "cycle"):
            if opts is not None:
                bad.append("%s 这种控件不该带值域" % key)
    return bad



def _panel_handle(hide, minimize, nb, open_at, page_for, rebuild, root, sync_snapshot, cmd):
    act = cmd[0]
    if act == "open":
        open_at(cmd[1], cmd[2])
    elif act in ("daily","work"):
        page="生活" if act=="daily" else "工作"
        tab,pc,_,_=page_for(page)
        nb.select(tab)
        rebuild(page)
        pc.yview_moveto(0)
    elif act == "min":
        minimize()
    elif act == "hide":
        hide()
    elif act == "sync":
        sync_snapshot(cmd[1] or {})
    elif act == "probe":
        cmd[1]()                      # 投递进来的代码, 炸了也只算这一条失败
    elif act == "quit":
        root.quit()                   # 让 mainloop 在自家线程里正常退出
        return False                  # 不再排下一次 drain
    return True

def _control_cycle(px, run, ttk, ctl, key):
    btn = ttk.Button(ctl, text="", command=lambda k=key: run(k))

    def _paint(v):
        txt = brief(v)
        btn.configure(text=txt or "(留空 = 自动)")
    btn.pack(side="left", padx=(0, px(8)))
    return _paint

def _control_text(f_main, put, px, root, st, tk, ctl, key):
    box = tk.Frame(ctl, bg="white", bd=1, relief="sunken",
                   width=px(330), height=px(88))
    box.pack(side="left")
    box.pack_propagate(False)
    tx = tk.Text(box, wrap="word", bg="white", fg="#000000", font=f_main,
                 relief="flat", bd=0, padx=px(5), pady=px(3),
                 highlightthickness=0, insertbackground="#000000",
                 undo=False)
    tx.place(x=0, y=0, relwidth=1, relheight=1)

    def commit_text(k=key, tt=tx):
        if st["busy"]:
            return
        put(k, tt.get("1.0", "end-1c"))

    def settle():
        st["pending"] = None
        commit_text()

    def on_key(_evt):
        if st["pending"] is not None:
            try:
                root.after_cancel(st["pending"])
            except Exception as exc:
                from launcher import report_fault
                report_fault("configui.on_key", exc)
        st["pending"] = root.after(800, settle)

    tx.bind("<KeyRelease>", on_key)
    tx.bind("<FocusOut>", lambda e: commit_text())

    def apply_text(v, tt=tx):
        if tt.get("1.0", "end-1c") == str(v or ""):
            return
        tt.delete("1.0", "end")
        tt.insert("1.0", str(v or ""))
    return apply_text

def _control_str(put, px, root, st, tk, ttk, ctl, key, kind):
    var = tk.StringVar(master=root)

    def commit_str(k, kk, vv=var):
        if st["busy"]:
            return "break"
        raw = vv.get()
        if kk == "list":
            out = _split_list(raw)
            vv.set(", ".join(out))
        else:
            out = raw.strip()
        put(k, out)
        return "break"

    ent = ttk.Entry(ctl, textvariable=var, width=px(30),
                    show="*" if kind == "secret" else "")
    ent.pack(side="left")
    ent.bind("<Return>", lambda e, k=key, kk=kind: commit_str(k, kk))
    ent.bind("<FocusOut>", lambda e, k=key, kk=kind: commit_str(k, kk))

    def apply_str(v, vv=var, kk=kind):
        if kk == "list":
            vv.set(", ".join(str(x) for x in (v or [])))
        else:
            vv.set("" if v is None else str(v))
    return apply_str

def _control_num(put, px, root, st, tk, ttk, ctl, key, opts):
    lo, hi, step = opts
    var = tk.DoubleVar(master=root)
    lab = ttk.Label(ctl, text="", width=px(6), anchor="e")

    def commit_num(k, vv=var, a=lo, b=hi, lp=step):
        if st["busy"]:
            return
        raw = float(vv.get())
        q = max(a, min(b, a + round((raw - a) / lp) * lp))
        q = round(q, 4)
        vv.set(q)
        lab.configure(text=_fmt_num(q))
        put(k, round(q, 3))

    sc = ttk.Scale(ctl, from_=lo, to=hi, orient="horizontal",
                   length=px(210), variable=var)

    def live(_name, _idx, _mode, lb=lab, vv=var):
        lb.configure(text=_fmt_num(vv.get()))
    var.trace_add("write", live)
    sc.pack(side="left")
    lab.pack(side="left", padx=(px(8), px(8)))
    sc.bind("<ButtonRelease-1>", lambda e, k=key: commit_num(k))
    sc.bind("<KeyRelease>", lambda e, k=key: commit_num(k))

    def apply_num(v, vv=var, lb=lab, a=lo):
        got = _as_float(v, a)
        vv.set(got)
        lb.configure(text=_fmt_num(got))
    return apply_num

def _control_int(put, px, root, st, tk, ttk, ctl, key, opts):
    lo, hi, step = opts
    var = tk.StringVar(master=root)

    def commit_int(k, a, b, vv=var):
        if st["busy"]:
            return "break"
        try:
            v = int(round(float(vv.get())))
        except (TypeError, ValueError):
            v = _as_int(st["snapshot"].get(k), a)
        v = max(int(a), min(int(b), v))
        vv.set(str(v))
        put(k, v)
        return "break"

    sp = ttk.Spinbox(ctl, from_=lo, to=hi, increment=step,
                     textvariable=var, justify="right", width=px(12),
                     command=lambda k=key, a=lo, b=hi: commit_int(k, a, b))
    sp.pack(side="left")
    sp.bind("<Return>", lambda e, k=key, a=lo, b=hi: commit_int(k, a, b))
    sp.bind("<FocusOut>", lambda e, k=key, a=lo, b=hi: commit_int(k, a, b))

    def apply_int(v, vv=var, a=lo):
        vv.set(str(_as_int(v, a)))
    return apply_int

def _control_multi(f_main, put, px, root, tk, ctl, key, opts):
    pairs = [(str(v), lb) for v, lb in (opts or [])]
    var_of = {}
    mb = tk.Menubutton(ctl, text="", bg=FACE, relief="raised", bd=1,
                       anchor="w", font=f_main, cursor="hand2",
                       direction="below", padx=px(8), pady=px(2))
    menu = tk.Menu(mb, tearoff=0, font=f_main)

    def paint_multi(pp, mo, b=mb):
        sel = [lb for v, lb in pp if mo[v].get()]
        b.configure(text="%s  (%d/%d)" % ("、".join(sel) or "一项都没选",
                                          len(sel), len(pp)))

    for val, lb in pairs:
        bv = tk.BooleanVar(master=root)
        var_of[val] = bv
        menu.add_checkbutton(
            label=lb, variable=bv,
            command=lambda k=key, pp=pairs, mo=var_of:
            (paint_multi(pp, mo),
             put(k, [v for v, _ in pp if mo[v].get()])))
    mb.configure(menu=menu)
    mb.pack(side="left")

    def apply_multi(v, pp=pairs, mo=var_of):
        cur = {str(x) for x in (v or [])}
        for val, _ in pp:
            mo[val].set(val in cur)
        paint_multi(pp, mo)
    return apply_multi

def _control_enum(put, px, root, tk, ttk, ctl, key, opts):
    pairs = [(str(v), lb) for v, lb in (opts or [])]
    var = tk.StringVar(master=root)
    box = ttk.Frame(ctl)
    box.pack(side="left")
    for i, (val, lb) in enumerate(pairs):
        rb = ttk.Radiobutton(box, text=lb, value=val, variable=var)
        rb.grid(row=i // 3, column=i % 3, sticky="w", padx=(0, px(10)))
        rb.configure(command=lambda k=key, v=val: put(k, v))

    def apply_enum(v, vv=var, pp=pairs):
        got = str(v)
        if got not in [x for x, _ in pp]:
            got = pp[0][0] if pp else ""
        vv.set(got)
    return apply_enum

def _control_bool(put, px, root, run, tk, ttk, ctl, key, kind):
    var = tk.IntVar(master=root)
    lab = ttk.Label(ctl, text="关")
    cb = ttk.Checkbutton(ctl, text="", variable=var)
    cb.pack(side="left")
    lab.pack(side="left", padx=(px(4), px(8)))
    if kind == "bool":
        cb.configure(command=lambda k=key, vv=var: put(k, bool(vv.get())))
    else:
        cb.configure(command=lambda k=key: run(k))

    def apply_flag(v, vv=var, lb=lab):
        on = bool(v)
        vv.set(1 if on else 0)
        lb.configure(text="开" if on else "关")
    return apply_flag

def _panel_build_ctl(f_main, put, px, root, run, self, st, tk, ttk, ctl, key, kind, opts):
    """按 kind 造一个 Windows 原生控件, 返回"把现值灌进控件"的函数(只在 Tk 线程里调)。"""
    if key=="@work_card":
        from qianwork import build_card
        return build_card(ctl,self._out.put,put,px)
    if key=="daily_plan":
        from qianroutine import build_editor
        return build_editor(ctl,put)
    if key.startswith("@day_"):
        lab=ttk.Label(ctl,foreground="#433983",justify="left",wraplength=px(440))
        lab.pack(anchor="w")
        return lambda value:lab.configure(text=value or "")
    if kind in ("bool", "switch"):
        return _control_bool(put, px, root, run, tk, ttk, ctl, key, kind)

    if kind == "enum":
        return _control_enum(put, px, root, tk, ttk, ctl, key, opts)

    if kind == "multi":
        # 多选一律走下拉: 一个 Menubutton, 点开是一列带勾的原生菜单项,
        # 按钮上永远写着"选了哪几项(几个/共几个)"。
        return _control_multi(f_main, put, px, root, tk, ctl, key, opts)

    if kind == "int":
        return _control_int(put, px, root, st, tk, ttk, ctl, key, opts)

    if kind == "num":
        return _control_num(put, px, root, st, tk, ttk, ctl, key, opts)

    if kind in ("str", "secret", "list"):
        return _control_str(put, px, root, st, tk, ttk, ctl, key, kind)

    if kind == "text":
        return _control_text(f_main, put, px, root, st, tk, ctl, key)

    if kind == "cycle":
        return _control_cycle(px, run, ttk, ctl, key)

    # readonly(以及任何没兜住的类型): 只显示, 不投 set/run。
    # 长读数原样交出去由 wraplength 折行 —— 空间与学习那两行被砍成
    # 46 字就等于没写, 而横轴又没有滚动条, 撑宽只会把整行推出页外。
    lab = ttk.Label(ctl, text="", foreground=SUB, justify="left",
                    anchor="e", wraplength=px(300))
    lab.pack(side="left")
    return lambda v: lab.configure(text=_reading_text(v))

def _search_settings(text):
    """优先显示键名或名称匹配项，同级按原面板顺序排列。"""
    if not text:
        return []
    direct, related = [], []
    for row, title, full in _SEARCH_ROWS:
        if text in full:
            (direct if text in title else related).append(row)
    direct.extend(related)
    return direct


def _panel_find(hits, query, results):
    text = query.get().strip().casefold()
    hits[:] = _search_settings(text)
    results.configure(values=[g+"  /  "+name for g,k,name in hits])
    if hits:
        results.current(0)
    else:
        results.set("没有匹配项" if text else "输入名称或配置键，按回车定位")

def _scroll_pages(root, st, tk, ttk, nb, px):
    def refit(pc, hw, host, _evt=None):
        """滚动区的正确算法: 先定宽, 再按 host 的真实高度写 scrollregion。

        改之前这里是"先量 bbox 后定宽"。bbox("all") 量到的永远是上一次布局的
        结果, 而 pack 的几何要等 idle 才算完 —— 刚建好的页因此停在 1 像素高。
        再加上 <Configure> 只绑在 Canvas 上, host 长高时 Canvas 自己没动, 不会
        再触发重算, scrollregion 就一直错着: 除首屏「外观」外九个页全中, 「对话」
        20 行 657px 明明高出视口 85px 却拉不到底, 滑块还占满整条槽。
        """
        try:
            w = max(1, pc.winfo_width() - px(6))
            pc.itemconfigure(hw, width=w)
            # reqheight = 想要多高, height = 已经被铺成多高, 取大的那份。
            h = max(host.winfo_reqheight(), host.winfo_height())
            pc.configure(scrollregion=(0, 0, w, max(1, h)))
        except tk.TclError:
            pass

    def refit_soon(pc, hw, host):
        """补一刀: 这一轮 idle 里 pack 才把几何算完, 量两次比量一次稳。"""
        with contextlib.suppress(tk.TclError):
            pc.after_idle(refit, pc, hw, host)

    def page_for(gname):
        """一个组一个标签页, 页里是横轴(Canvas 套 host, 右边一条原生滚动条)。"""
        if gname in st["pages"]:
            return st["pages"][gname]
        tab = ttk.Frame(nb)
        nb.add(tab, text=gname)
        pc = tk.Canvas(tab, bg=FACE, highlightthickness=1,
                       highlightbackground=EDGE, bd=0, takefocus=0,
                       yscrollincrement=px(24))
        vsb = ttk.Scrollbar(tab, orient="vertical", command=pc.yview)
        pc.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        pc.pack(side="left", fill="both", expand=True)
        host = ttk.Frame(pc)
        hw = pc.create_window((0, 0), window=host, anchor="nw")
        # Canvas 变宽要重算, host 长高同样要重算 —— 两边都绑, 少一个就漏页。
        pc.bind("<Configure>", lambda e, p=pc, w=hw, h=host: refit(p, w, h, e))
        host.bind("<Configure>", lambda e, p=pc, w=hw, h=host: refit(p, w, h, e))
        st["pages"][gname] = (tab, pc, host, hw)
        return st["pages"][gname]

    def wheel(evt):
        """滚轮翻页, 但指针停在滑块/数字格/正文框上时别抢它自己的滚动。"""
        try:
            w = root.winfo_containing(evt.x_root, evt.y_root)
        except (KeyError, tk.TclError):
            w = None
        while w is not None and w is not root:
            if w.winfo_class() in ("Spinbox", "TSpinbox", "Scale", "TScale",
                                   "Text", "TEntry", "Entry"):
                return None
            w = getattr(w, "master", None)
        pg = st["pages"].get(st["group"])
        if pg:
            with contextlib.suppress(tk.TclError):
                # 一格 = yscrollincrement 24px, 两格 48px: 比原先半屏一跳细腻。
                pg[1].yview_scroll(-2 if evt.delta > 0 else 2, "units")
        return "break"
    return refit, refit_soon, page_for, wheel

def _tooltips(root, st, tk, status, f_small, px):
    def kill_tip():
        if st["tip"] is not None:
            with contextlib.suppress(tk.TclError):
                st["tip"].destroy()
        st["tip"] = None

    def pop_tip(text):
        st["tip_job"] = None
        if not text or not root.winfo_viewable():
            return
        kill_tip()
        tw = tk.Toplevel(root)
        tw.wm_overrideredirect(True)
        tw.wm_geometry("+%d+%d" % (root.winfo_pointerx() + px(16),
                                   root.winfo_pointery() + px(18)))
        with contextlib.suppress(tk.TclError):
            tw.attributes("-topmost", True)
        tk.Label(tw, text=text, justify="left", anchor="w", bg=TIP_BG,
                 fg="#000000", font=f_small, relief="solid", bd=1,
                 wraplength=px(340), padx=px(5), pady=px(3)).pack()
        st["tip"] = tw

    def hover_on(widget, text):
        """鼠标停在这一行: 说明先进状态栏, 420ms 后再补一个经典黄色提示泡。"""
        def enter(_e, t=text):
            st["hover"] = t
            if st["tip_hide"] is not None:
                try:
                    root.after_cancel(st["tip_hide"])
                except Exception as exc:
                    from launcher import report_fault
                    report_fault("configui.enter", exc)
                st["tip_hide"] = None
            status.configure(text=t)
            if st["tip"] is None and st["tip_job"] is None and t:
                st["tip_job"] = root.after(420, lambda t=t: pop_tip(t))

        def leave(_e, t=text):
            if st["hover"] is not t:
                return
            st["hover"] = None
            if st["tip_job"] is not None:
                try:
                    root.after_cancel(st["tip_job"])
                except Exception as exc:
                    from launcher import report_fault
                    report_fault("configui.leave", exc)
                st["tip_job"] = None
            if st["tip"] is not None and st["tip_hide"] is None:
                st["tip_hide"] = root.after(180, fade_tip)

        widget.bind("<Enter>", enter, add="+")
        widget.bind("<Leave>", leave, add="+")

    def fade_tip():
        st["tip_hide"] = None
        kill_tip()

    def descendants(w):
        out = [w]
        for c in w.winfo_children():
            out.extend(descendants(c))
        return out
    return kill_tip, hover_on, descendants

def _window_controls(self, root, tk, st, frame_box, rebuild, kill_tip, W, H):
    def panel_state():
        """窗口此刻的真实状态: normal(摊着) / iconic(缩进任务栏) / hidden(收起)。

        不靠 <Map>/<Unmap> 猜, 直接问 wm: Tk 在 Windows 上把最小化读成 iconic、
        收起读成 withdrawn, 用户自己点标题栏那两颗按钮走的也是同一条路,
        所以这一个读数同时涵盖程序化和手点两种最小化。
        """
        try:
            got = root.state()
        except tk.TclError:
            return "hidden"
        if got == "iconic":
            return "iconic"
        if got == "withdrawn":
            return "hidden"
        return "normal"

    def sync_vis():
        """把窗口状态抄成主线程能读的纯数据; _state 和 _box 只认这一个写的人。"""
        state = panel_state()
        self._state = state
        self._box = frame_box() if state == "normal" else (0, 0, 0, 0)

    def work_bottom():
        """主屏工作区底边(不含任务栏)。

        Tk 的 screenheight 是整块屏幕, 用它夹位置会把底栏整条推到任务栏
        底下 —— 实测 1920x1080/125% 那档客户区底边落到 1058, 而工作区只到
        1020, 「最小化」「关闭」两颗按钮正好压在任务栏下面点不到。问不到
        就退回整块屏高(顶多还是老行为, 不会更糟)。
        """
        try:
            import ctypes
            import ctypes.wintypes as wt
            rect = wt.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                    0x0030, 0, ctypes.byref(rect), 0):
                return int(rect.bottom)
        except Exception:  # noqa: BLE001
            pass
        return root.winfo_screenheight()

    def open_at(x, y):
        if not st["built"]:
            rebuild(st["group"])
        sw, ab = root.winfo_screenwidth(), work_bottom()
        x = max(0, min(int(x), max(0, sw - W - 4)))
        y = max(0, min(int(y), max(0, ab - H)))
        if panel_state() == "iconic":
            # 从任务栏里捞回来必须先还原、再定位: 最小化状态下写进去的位置
            # 会被系统丢掉(实测窗口回到桌面还停在老坐标)。
            root.deiconify()
            root.update_idletasks()
        root.geometry("%dx%d+%d+%d" % (W, H, x, y))
        root.deiconify()
        root.lift()
        try:
            root.focus_force()
            root.update_idletasks()
        except tk.TclError:
            pass
        # Tk 的 +y 定的是窗口外框, 标题栏那截会把客户区整体往下推(125% 下
        # 实测 38 像素)。摊开之后拿真实客户区底边再校一次, 压到任务栏下面
        # 就往上顶回去 —— 上面那句 ab - H 只是第一遍的粗夹。
        over = root.winfo_rooty() + H - ab
        if over > 0:
            y = max(0, y - over)
            root.geometry("%dx%d+%d+%d" % (W, H, x, y))
            root.update_idletasks()
        rebuild(st["group"])              # 补一次徽标/页脚, 控件早就建好了
        sync_vis()

    def minimize():
        """缩进任务栏。is_open 仍然是 True: 她继续把现值回灌, 还原时不用重建。"""
        kill_tip()
        if panel_state() == "hidden":
            return                          # 整块收着的时候没东西可缩, 别把窗口叫回来
        with contextlib.suppress(tk.TclError):
            root.iconify()
        sync_vis()

    def hide():
        kill_tip()
        with contextlib.suppress(tk.TclError):
            # 从最小化直接 withdraw 是干净的(实测任务栏不留残影), 不用先还原。
            root.withdraw()
        sync_vis()
    return panel_state, sync_vis, open_at, minimize, hide

def _editing(root, tk, st, key):
    """焦点落在这一格里 = 他正在打字, 快照别回灌把光标抢走。"""
    try:
        fw = root.focus_get()
    except (KeyError, tk.TclError):
        return False
    box = st["ctl"].get(key)
    while fw is not None and box is not None:
        if fw is box:
            return True
        fw = getattr(fw, "master", None)
    return False

def _sync_snapshot(root, tk, st, snap):
    """主线程推来的快照: 逐个灌回控件, 全程 busy, 不会被当成用户改动。"""
    st["snapshot"] = dict(snap)
    if not st["built"]:
        return
    previous = st["busy"]
    st["busy"] = True
    try:
        for key, applier in list(st["apply"].items()):
            if key in snap and (key=="@work_card" or not _editing(root, tk, st, key)):
                try:
                    applier(snap[key])
                except Exception as exc:
                    from launcher import report_fault
                    report_fault("面板同步 "+key,exc)
    finally:
        st["busy"] = previous


def _panel_batch(commands, limit=64):
    """合并连续全量快照。操作指令保序，退出后不再读取。"""
    pending = None
    for _ in range(limit):
        try:
            cmd = commands.get_nowait()
        except queue.Empty:
            break
        if cmd[0] == "sync":
            pending = cmd
            continue
        if pending is not None:
            yield pending
            pending = None
        yield cmd
        if cmd[0] == "quit":
            return
    if pending is not None:
        yield pending


class ConfigPanel:
    """一块置顶的二维设置窗。

    主线程只许调这几个方法: start / open_at / minimize / hide / sync /
    pop_changes / panel_state / is_open / is_alive / box / probe / close。
    投消息的那些全都只是往队列里塞一条, 一个 tkinter 对象都不碰; 反方向
    Tk 线程也只交回字符串和元组这类纯数据。
    """

    def __init__(self, scale: float = 1.0):
        self.scale = max(0.5, float(scale))
        self._cmds: queue.Queue = queue.Queue()
        self._out: queue.Queue = queue.Queue()
        self._thread = None
        self._alive = False
        # 窗口状态只认这一个读数: hidden / normal / iconic, 由 Tk 线程每拍抄过来。
        # (以前另有一个"逻辑上开着"的标记, 各条路径各写各的, 一加最小化就会和
        #  真实窗口打架; 现在 _state 是唯一来源, is_open 从它推出来。)
        self._state = "hidden"
        self._root = None               # 只在 Tk 线程里有用, 主线程永远不读它
        self._box = (0, 0, 0, 0)        # 屏幕矩形, 截图/自检用; 只有摊着的时候非 0

    # ------------------------------------------------------------------ 状态
    def panel_state(self) -> str:
        """hidden(整块收起) / normal(摊在桌面上) / iconic(最小化在任务栏)。"""
        return self._state

    def is_open(self) -> bool:
        """逻辑上开着(可能正缩在任务栏里); 整块收起才是 False。"""
        return self._state != "hidden"

    def is_alive(self) -> bool:
        return self._alive

    def box(self) -> tuple:
        """当前面板在屏幕上的物理矩形 (x, y, w, h); 没显示时全 0。"""
        return self._box

    # ------------------------------------------------------------ 主线程接口
    def start(self) -> bool:
        """起 Tk 线程。这台机器的 Python 没带 tkinter 就返回 False(桌宠不崩)。"""
        if self._thread:
            return True
        try:
            import tkinter  # noqa: F401  可用性探针, 不是死码
        except Exception as exc:  # noqa: BLE001
            self._why = repr(exc)
            return False
        self._thread = threading.Thread(target=self._run, name="qian-config",
                                        daemon=True)
        self._thread.start()
        return True

    def open_at(self, x: int, y: int) -> None:
        self._cmds.put(("open", int(x), int(y)))

    def minimize(self) -> None:
        """缩进任务栏: 窗口逻辑上还开着, 只是从桌面上消失。"""
        self._cmds.put(("min",))

    def hide(self) -> None:
        self._cmds.put(("hide",))

    def sync(self, snapshot: dict) -> None:
        """主线程把整份现值推过来(单向, 面板不回读 cfg)。"""
        self._cmds.put(("sync", dict(snapshot)))

    def pop_changes(self, limit: int = 32) -> list:
        """取走面板这边攒下的改动: [("set", 键, 值) | ("run", 键), ...]。"""
        got = []
        while len(got) < limit:
            try:
                got.append(self._out.get_nowait())
            except queue.Empty:
                break
        return got

    def show_work(self):
        self._cmds.put(("work",))

    def show_daily(self):
        self._cmds.put(("daily",))

    def probe(self, fn) -> None:
        """把一小段代码投递到 Tk 线程里执行(自检/截图用), 主线程不碰控件。"""
        self._cmds.put(("probe", fn))

    def close(self, timeout: float = 2.5) -> None:
        """退出前把 Tk 线程收干净, 详见 chatui 里那两条铁律。"""
        if not self._thread:
            return
        self._cmds.put(("quit",))
        self._thread.join(timeout)
        self._thread = None

    # ------------------------------------------------------- tkinter 线程内部
    def _px(self, v: float) -> int:
        return max(1, int(round(v * self.scale)))

    def _run(self) -> None:
        try:
            self._loop()
        finally:
            self._teardown()

    def _teardown(self) -> None:
        """在自家线程里拆掉解释器: 先等 _loop 帧退栈, 再 gc, 最后 destroy。"""
        root = self._root
        self._root = None
        try:
            import gc
            for _ in range(3):
                gc.collect()
        except Exception:  # noqa: BLE001
            pass
        if root is not None:
            try:
                root.destroy()
            except Exception as exc:
                from launcher import report_fault
                report_fault("configui._teardown", exc)
        self._alive = False
        self._state = "hidden"
        self._box = (0, 0, 0, 0)


    def _loop(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk
            from tkinter import font as tkfont
        except Exception:  # noqa: BLE001
            self._alive = False
            return
        self._alive = True
        s = self.scale
        px = self._px
        root = tk.Tk(className="qianpetcfg")
        self._root = root
        # Windows 传统样式: 要系统标题栏、系统灰底、系统原生控件,
        # 不再自绘圆角卡片(overrideredirect + transparentcolor 那一套全撤了)。
        root.title(TITLE)
        root.resizable(False, False)
        root.attributes("-topmost", True)
        # 补丁五: 摘掉 -toolwindow。它把最小化按钮和任务栏按钮一起摘了 ——
        # 窗口既缩不下去, 万一缩下去也点不回来。换回普通顶层窗之后, 上面那句
        # resizable(False, False) 实测仍然留着 WS_MINIMIZEBOX、去掉 WS_MAXIMIZEBOX,
        # 正好是"能最小化、不能最大化、不能拖边改尺寸"。
        root.withdraw()

        sty = ttk.Style(root)
        for cand in ("winnative", "vista", "xpnative", "alt", "default"):
            if cand in sty.theme_names():
                sty.theme_use(cand)                   # winnative = 经典 Win32 外观
                break
        f_main = tkfont.Font(family=UI_FONT, size=max(8, int(9 * s)))
        f_small = tkfont.Font(family=UI_FONT, size=max(7, int(8 * s)))
        sty.configure(".", font=f_main)
        # padding 的左右值: 十页时代是 9, 十八页实测 780px; v18 加到十九页实测
        # 834px —— 比原来的 PANEL_W 826 宽 8px, 所以把窗口放宽到 900, 还剩 66px 余量。
        # 再加第二十个标签就会顶到上限, 那时候得先想清楚合并哪一页, 别硬塞。
        sty.configure("TNotebook.Tab", font=f_main, padding=(px(7), px(3)))

        W, H = px(PANEL_W), px(PANEL_H)
        root.geometry("%dx%d" % (W, H))

        st = {"snapshot": {}, "group": GROUP_NAMES[0], "apply": {}, "ctl": {},
              "busy": False, "built": set(), "pages": {},
              "pending": None, "hover": None, "tip_job": None,
              "tip_hide": None, "tip": None}

        def frame_box():
            """客户区的屏幕矩形。Tk 只认逻辑像素, 和 open_at 传进来的坐标同一套。

            (Tk 的 wm_frame 在 Windows 上回的是窗口句柄而不是 x/y/w/h,
            v15 那截圆角卡片时代留下的解包分支永远失败, 已删。)
            """
            try:
                return (root.winfo_rootx(), root.winfo_rooty(),
                        root.winfo_width(), root.winfo_height())
            except tk.TclError:
                return (0, 0, 0, 0)

        # ------------------------------------------------------------- 底部状态栏
        foot = ttk.Frame(root)
        foot.pack(fill="x", side="bottom")
        # pack 是按打包先后分地的: 右边这一坨必须先占, 否则「只读眼睛」这种长组名
        # 一上来, 提示条把宽度吃干净, 关闭按钮就被挤出窗口(v16 实机截图抓到)。
        right = ttk.Frame(foot)
        right.pack(side="right", padx=(px(4), px(7)))
        min_btn = ttk.Button(right, text="最小化", width=px(7),
                             command=lambda: minimize())
        min_btn.pack(side="left", padx=(0, px(4)), pady=(px(3), px(7)))
        quit_btn = ttk.Button(right, text="关闭", width=px(8),
                              command=lambda: hide())
        quit_btn.pack(side="left", pady=(px(3), px(7)))
        badge = ttk.Label(right, text="")
        badge.pack(side="left", padx=(px(6), 0), pady=px(3))
        status = tk.Label(foot, text=FOOT_HINT, anchor="w", relief="sunken", bd=1,
                          font=f_small, padx=px(5), pady=px(2))
        status.pack(side="left", fill="x", expand=True, padx=(px(7), px(4)),
                    pady=(px(3), px(7)))

        body = ttk.Frame(root)
        body.pack(fill="both", expand=True, padx=px(7), pady=(px(5), px(0)))

        # -------------------------------------------------------- 纵轴: 标签页分组
        tools = ttk.Frame(body)
        tools.pack(fill="x",pady=(px(2),px(6)))
        ttk.Label(tools,text="查找设置").pack(side="left",padx=(px(5),px(6)))
        query = tk.StringVar(root)
        search = ttk.Entry(tools,textvariable=query,width=19)
        search.pack(side="left")
        results = ttk.Combobox(tools,width=24,state="readonly",height=11)
        results.pack(side="left",padx=px(6),fill="x",expand=True)
        ttk.Button(tools,text="定位",width=6,command=lambda:jump()).pack(side="left")
        ttk.Button(tools,text="清除",width=6,command=lambda:query.set("")).pack(side="left",padx=px(4))
        simple = tk.BooleanVar(root,True)
        ttk.Checkbutton(tools,text="仅常用",variable=simple,command=lambda:filter_pages()).pack(side="left",padx=px(6))
        nb = ttk.Notebook(body)
        common = set(("life_mode live_face idle_poses follow_gaze character_cues name asset pet_height opacity show_hud show_detail phrases "
                      "chat_hotkey hide_hotkey detail_hotkey chat_enabled chat_linger chat_ui_scale "
                      "chat_show chat_log_enabled chat_memory_enabled learn_enabled learn_manual_only "
                      "confirm_textbook study_doc_enabled file_view_enabled file_view_roots web_search_enabled "
                      "proactive_enabled proactive_freq talk_budget_on talk_min_gap_sec talk_max_per_hour "
                      "talk_night_quiet talk_night_hours sfx_on raising_enabled snap_on_release bounce_enabled "
                      "remind_water_on remind_sit_on remind_wrap_on remind_wrap_at remind_focus_on "
                      "remind_focus_min remind_meal_on remind_meal_at remind_eyes_on brief_on recap_enabled "
                      "pokeai_enabled pokeai_max_per_hour").split())
        common.update(r[0] for r in rows_of("生活")+rows_of("工作"))
        hits, labels = [], {}
        common_rows = {g: [r for r in rows if r[0] in common] for g, rows in SPEC}

        def filter_pages():
            limited = simple.get()
            visible = common_rows if limited else _GROUP_ROWS
            keep = st["group"] if visible[st["group"]] else GROUP_NAMES[0]
            for group in GROUP_NAMES:
                tab,pc,host,hw = page_for(group)
                if visible[group]:
                    nb.tab(tab,state="normal")
                else:
                    nb.hide(tab)
                if group in st["built"]:
                    for key,*_ in rows_of(group):
                        line = st["ctl"][key].master
                        line.pack_forget()
                        if not limited or key in common:
                            line.pack(fill="x",padx=px(8),pady=px(2))
                    pc.yview_moveto(0)
                    refit_soon(pc,hw,host)
            nb.select(page_for(keep)[0])
            rebuild(keep)
        def find(*_trace):
            return _panel_find(hits, query, results)
        def jump(_event=None):
            if not hits:
                return
            g,k,name=hits[max(0,results.current())]
            if k not in common and simple.get():
                simple.set(False)
                filter_pages()
            tab,pc,host,hw=page_for(g)
            nb.select(tab)
            rebuild(g)
            def target():
                root.update_idletasks()
                line=st["ctl"][k].master
                pc.yview_moveto(max(0,line.winfo_y()-px(44))/max(1,host.winfo_height()))
                lab=labels[k]
                lab.configure(foreground="#5035bc")
                root.after(2200,lambda:lab.configure(foreground=""))
                status.configure(text="已定位  "+g+" / "+name+"   "+k)
            root.after(65,target)
        query.trace_add("write",find)
        find()
        root.bind("<Control-f>",lambda e:search.focus_set())
        search.bind("<Return>",jump)
        results.bind("<<ComboboxSelected>>",jump)
        nb.pack(fill="both", expand=True)

        refit, refit_soon, page_for, wheel = _scroll_pages(root, st, tk, ttk, nb, px)

        # ------------------------------------------------------------ 往主线程投递
        def put(key, value):
            if st["busy"]:                       # 回灌快照时不能把自己算成"用户改的"
                return
            self._out.put(("set", key, value))
            status.configure(text="已记下 %s = %s" % (key, brief(value)))

        def run(key):
            if st["busy"]:
                return
            self._out.put(("run", key))
            status.configure(text="%s: 已交给桌宠, 稍候见结果" % key)

        # ------------------------------------------------------------------- 控件
        def build_ctl(ctl, key, kind, opts):
            return _panel_build_ctl(f_main, put, px, root, run, self, st, tk, ttk, ctl, key, kind, opts)

        # 悬停说明（经典两味）。
        kill_tip, hover_on, descendants = _tooltips(root, st, tk, status, f_small, px)

        def add_row(host, row):
            key, name, kind, opts, hint = row
            line = ttk.Frame(host)
            line.pack(fill="x", padx=px(8), pady=px(2))
            left = ttk.Frame(line)
            left.pack(side="left", fill="x", expand=True)
            labels[key]=ttk.Label(left, text=name, anchor="w")
            labels[key].pack(fill="x")
            if key=="asset":
                # Native Tk image previews, loaded on the panel thread only.
                from launcher import ASSET_DIR
                rack=ttk.Frame(left)
                rack.pack(anchor="w",pady=px(3))
                for skin,title in (("pet_from_vector.png","青岚"),("qian_winter.png","初雪")):
                    try:
                        pic=tk.PhotoImage(master=root,file=str(ASSET_DIR/skin))
                        mini=pic.subsample(max(1,round(pic.height()/px(108))))
                        item=ttk.Button(rack,text=title,compound="top",image=mini,
                                        command=lambda s=skin:put("asset",s))
                        item.image=mini
                        item.pack(side="left",padx=(0,px(5)))
                    except (OSError,tk.TclError):
                        continue
            ctl = ttk.Frame(line)
            ctl.pack(side="right", padx=(px(6), px(2)))
            st["ctl"][key] = ctl
            applier = build_ctl(ctl, key, kind, opts)
            st["apply"][key] = applier
            applier(st["snapshot"].get(key))
            for wdg in descendants(line):          # 整行都是热区, 不只是文字那一块
                hover_on(wdg, hint)

        # --------------------------------------------------------------- 二维的走法
        def rebuild(gname):
            """纵轴换组: 这一页的条目在这一刻才造出来, 造完一直留着。"""
            st["group"] = gname
            limited = simple.get()
            visible = common_rows if limited else _GROUP_ROWS
            if gname not in st["built"]:
                _tab, pc, host, hw = page_for(gname)
                st["busy"] = True
                for row in rows_of(gname):
                    add_row(host, row)
                    if limited and row[0] not in common:
                        st["ctl"][row[0]].master.pack_forget()
                st["built"].add(gname)
                st["busy"] = False
                # 此刻 pack 的几何还没算, 先按现有值写一遍, 再排一次 idle 之后的重量;
                # 真正的兜底是 page_for 里 host 的 <Configure> 绑定。
                pc.yview_moveto(0)
                refit(pc, hw, host)
                refit_soon(pc, hw, host)
            badge.configure(text="%s · 本页 %d 项 · 共 %d 页" % (
                gname, len(visible[gname]), sum(map(bool, visible.values()))))
            status.configure(text=FOOT_HINT)

        def on_tab(_evt=None):
            try:
                idx = int(nb.index("current"))
            except (TypeError, ValueError, tk.TclError):
                return
            if 0 <= idx < len(GROUP_NAMES):
                rebuild(GROUP_NAMES[idx])

        nb.bind("<<NotebookTabChanged>>", on_tab)
        for nm in GROUP_NAMES:
            page_for(nm)                       # 十个页框一次建齐, 标签顺序才稳定
        rebuild(GROUP_NAMES[0])
        nb.select(0)
        filter_pages()
        root.bind_all("<MouseWheel>", wheel)
        root.bind("<Escape>", lambda e: hide())
        root.protocol("WM_DELETE_WINDOW", lambda: hide())
        # 不绑 <Configure> 记矩形: 最小化那一刻 Tk 回的坐标是 -32000 那种哨兵值,
        # 直接把 self._box 写脏。状态和矩形一律由 drain 每拍调一次 sync_vis()。

        def sync_snapshot(snap):
            _sync_snapshot(root, tk, st, snap)

        # --------------------------------------------------------------- 显示/收起
        panel_state, sync_vis, open_at, minimize, hide = _window_controls(self, root, tk, st, frame_box, rebuild, kill_tip, W, H)

        # ---------------------------------------------------------------- 队列泵
        def handle(cmd):
            return _panel_handle(hide, minimize, nb, open_at, page_for, rebuild, root, sync_snapshot, cmd)

        def drain():
            for cmd in _panel_batch(self._cmds):
                if cmd[0] == "quit":
                    handle(cmd)
                    return
                try:
                    handle(cmd)
                except Exception as exc:  # noqa: BLE001
                    self._out.put(("error", repr(exc)))
            sync_vis()                        # 每拍对一次表, 含他自己点标题栏那种
            root.after(70 if self._cmds.empty() else 1, drain)

        root.after(70, drain)
        try:
            root.mainloop()
        except Exception as exc:
            from launcher import report_fault
            report_fault("configui._loop", exc)
        # 剩下的收尾交给 _teardown —— 那里 _loop 的帧已经退掉了


# --------------------------------------------------------------------------- 杂项
def _as_int(v, default=0) -> int:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return int(default)


def _as_float(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _fmt_num(v) -> str:
    s = "%.2f" % _as_float(v)
    return s.rstrip("0").rstrip(".") if "." in s else s


def _split_list(raw: str) -> list:
    """把 Entry 里的一串拆成列表: 支持中英文逗号、顿号、分号。"""
    for sep in ("，", "、", ";", "；"):
        raw = raw.replace(sep, ",")
    return [p.strip() for p in raw.split(",") if p.strip()]


def brief(v) -> str:
    if isinstance(v, bool):
        return "开" if v else "关"
    if isinstance(v, float):
        return _fmt_num(v)
    if isinstance(v, (list, tuple)):
        return "、".join(str(x) for x in v) or "(空)"
    if isinstance(v, int):
        return "{:,}".format(v)
    s = str("" if v is None else v)
    return s if len(s) <= 46 else s[:43] + "..."



def _reading_text(v) -> str:
    """只读行的显示口径: 布尔/数字/列表仍走 brief, 长文本原样给。

    brief 那 46 字的截断是给气泡和播报用的(一句话不能说太长), 面板上一行
    读数没有这个约束 —— 它折得下。
    """
    if isinstance(v, str):
        return v
    return brief(v)


# 演示窗/自检用的副业读数: 真读数来自主线程快照, 这里只是让设置页里那些
# 在 python configui.py --gui 时不至于空着一排(文案取自实机读数的形状)。
DEMO_READS = {
    "@route_status": "日常 · 公用 Bailian 通 · 本地U盘 未探",
    "@route_recheck": "重新探一次",
    "@memory_status": "记忆=开 事实12 事件34 沉睡5 召回3 阶段幼儿期(51条)",
    "@memory_decay": "手动老化一轮",
    "@memory_rebuild": "整份重建记忆库",
    "@quota_status": ("quota=ok total=12.3% 模型预留=1.0MB/80MB "
                     "原始数据库=6.4MB/120MB 结果库=2.1MB/100MB"),
    "@compress_run": "现在压一次",
    "@study_status": "统学=就绪 F盘工作区在 · 索引18条待学 · 已学1次",
    "@study_start": "启动统一学习",
    "@study_cancel": "手上没在学习",
    "@review_status": "待审 1 句 · 水位从未 · 已留 0 句",
    "@review_open": "摊开待审清单",
    "@temp_status": "临时处理=关(默认)",
    "@temp_run": "看要发的是什么",
    "@pokeai_status": "戳一戳=开 台词7条(上限80条/64KB) 冷却8s·每小时12句 带自然环境+电脑环境+外面天气+她的心情",
    "@pokeai_ask": "现在现问一句",
    "@pokeai_forget": "忘掉最生疏的一句",
    "@pokeai_open": "打开台词本",
    # RXH@2026 v26: 活物层三行读数(文案取自实机读数的形状, 只为 --gui 演示窗不空)
    "@raising_status": "raising=开 feed=62 affinity=8.5(今日+2.0/封顶12) spirit=74(昼·目标78) 昨互动=11 日=2026-12-14",
    "@companion_status": "陪伴模式: 今天陪你干活 96 分钟 · 此刻在敲键盘(近 10 秒 41 次)",
    "@persona_status": "人设包: 占星术士[千小姐·占星] 立绘OK 台词9/4/3句 人设OK 开场2条 | 共1包",
    # RXH@2026 v27: 提醒/小结两条读数(给 --gui 预览用; 小动作行随 motion 下线)
    "@remind_status": "喝水=开·下次 14:20 起身=开·已坐 51 分钟 添衣=开·今天已说过 | 今天劝了 3 次",
    "@recap_status": "小结=开·今天已说于 21:30 | 对话12条 token3.1k 忙碌96分钟 提醒4次 投喂2次 连击5天",
    # RXH@2026 v30: 说话预算 + 成长卡(仅供 --gui 演示窗不空)
    "@talkbudget_status": "RXH@2026 v30 说话预算: 开 · 间隔25秒 · 每小时12 · 夜间23-6静默 · 本小时已说6句/剩6 · 咽回3句",
    "@growth_card": "成长卡: 幼儿期 · 饱腹62 精神74 好感8.5 · 连着20天 · 今天互动11轮 专注2轮",
}


def _demo_snapshot() -> dict:
    """自检/演示用的快照: 能 import 到 launcher 就拿它的 DEFAULTS, 否则给空值。"""
    cfg = {}
    try:
        import launcher as L
        cfg = dict(L.DEFAULTS)
    except Exception:  # noqa: BLE001
        pass
    snap = {}
    for key in ALL_KEYS:
        if key == KEY_AUTOSTART:
            snap[key] = False                               # 演示窗不动注册表
        elif key in DEMO_READS:
            snap[key] = DEMO_READS[key]              # 副业行给一段像样的读数
        else:
            snap[key] = cfg.get(key, "")
    snap["pos"] = [90, 60]                                  # 只读行也得有东西可显示
    snap["anchor"] = [90, 60]
    snap["chat_model"] = str(cfg.get("chat_model", "")) or "演示模型"
    return snap


def main(argv=None) -> int:
    """python configui.py 就是一次规格自检; 加 --gui 弹个演示窗, --shot=路径 顺手截图。"""
    import sys
    import time
    argv = list(sys.argv[1:] if argv is None else argv)
    problems = check_spec()
    print("分组 %d 个 · 条目 %d 行 · 其中 settings.json 键 %d 个 · 伪条目 %d 个"
          % (len(GROUP_NAMES), len(ALL_KEYS), len(SETTING_KEYS), len(PSEUDO_KEYS)))
    for name in GROUP_NAMES:
        print("  %-6s %2d 项" % (name, len(rows_of(name))))
    try:
        import launcher as L
        missed = sorted(set(L.DEFAULTS) - set(SETTING_KEYS))
        print("settings.json 里还没进面板的键: %d 个 %s" % (len(missed), missed))
        extra = sorted(set(SETTING_KEYS) - set(L.DEFAULTS) - {"anchor"})
        print("面板里多出来的键: %s" % (extra or "无"))
    except Exception as exc:  # noqa: BLE001
        print("(拿不到 launcher.DEFAULTS: %r)" % (exc,))
    for bad in problems:
        print("  ! " + bad)
    if problems:
        print("规格自检: 不通过")
        return 1
    print("规格自检: 通过")

    if "--gui" in argv:
        hold = 2.0
        for arg in argv:
            if arg.isdigit():
                hold = max(0.5, float(arg))
        panel = ConfigPanel(scale=1.0)
        if not panel.start():
            print("tkinter 不可用: %s" % getattr(panel, "_why", ""))
            return 2
        panel.sync(_demo_snapshot())
        panel.open_at(90, 60)
        t0 = time.time()
        while (not panel.is_open()) or time.time() - t0 < hold:
            time.sleep(0.1)
            if time.time() - t0 > hold + 8:
                break
        print("面板: alive=%s open=%s state=%s box=%s"
              % (panel.is_alive(), panel.is_open(), panel.panel_state(), panel.box()))
        changes = panel.pop_changes()
        if changes:
            print("演示期间收到改动: %s" % (changes,))
        shots = [a for a in argv if a.startswith("--shot")]
        if shots:
            out = shots[0].split("=", 1)[1] if "=" in shots[0] else "work/configui_demo.png"
            try:
                from PIL import ImageGrab
                x, y, w, h = panel.box()
                if w > 10:
                    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(out)
                    print("截图 -> %s (%d,%d %dx%d)" % (out, x, y, w, h))
                else:
                    print("截不了: 量到的矩形是 %s" % ((x, y, w, h),))
            except Exception as exc:  # noqa: BLE001
                print("截图失败: %r" % (exc,))
        panel.close()
        print("收线: %s" % ("Tk 线程已退" if not panel.is_alive() else "Tk 线程还在跑"))
        return 0 if not panel.is_alive() else 3
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
