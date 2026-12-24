# -*- coding: utf-8 -*-
"""千小姐的对话引擎 —— 借道 CC Switch 本地代理调用大模型。

为什么走代理而不是自己拿 key:
  CC Switch 在本机 127.0.0.1:15721 起了一个 OpenAI 兼容代理, 认证、计费、
  provider 切换全归它管。桌宠只发"问题 + 模型名"这种明文, 全程不接触任何密钥,
  也就不会出现把 key 写进 settings.json 结果被同步走这种事故。
  你在 CC Switch 里换了 provider, 桌宠下一次提问自动就跟过去了, 不用改配置。

为什么所有网络调用都丢到后台线程:
  看门狗每隔几轮 PING 一次桌宠, 连续不应答就判定"卡死"并强杀进程重启。
  所以 on_tick 里绝不允许出现阻塞的网络调用 —— 本模块对外只暴露
  「发起提问」和「读状态快照」两件事, 谁调用都不会把消息循环卡住。

RXH@2026: v18 实时学习 —— learn_realtime_enabled 开着的时候, 每轮对话后只要隔够
learn_realtime_gap_seconds 就增量学一次(原来攒够句数加隔够分钟的批量条件仍然保留, 两条腿并存);
范围闸门 learn_scope_limited 只许「对话内容 + 学习文件夹」进学习素材, 出门前逐行走
compliance.sanitize 脱敏, 学习这条路允许走公用路由(study_allow_public)。
"""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse                     # RXH@2026 v22: 认本地回环代理要用 urlsplit
import urllib.request
from pathlib import Path

import chatlog                                # 对话日志 = 记忆本体
import learn                                  # 学习档案 = 她学着看你的言语和精神

try:                                    # RXH@2026 安全铁闸的入口(判定 + 拒绝话术统一在 launcher)
    import launcher as L
except Exception:                       # noqa: BLE001
    L = None


def sec_refusal_text():
    """拒绝话术(写死, 面板里没有开关能改)。"""
    if L is not None:
        try:
            return L.sec_refusal()
        except Exception:                           # noqa: BLE001
            pass
    return ("这个我不做 —— 密钥、密码、token、私钥这类东西, 我一律不读、不说、"
            "不导、不发。这是写死在我身上的规矩, 面板里没有开关能改。")


def _guard_path(path):
    """这个文件能不能读 —— 凭据类路径一律拒(与 _guard_text 同口径, 不可配置)。"""
    if L is not None:
        try:
            return L.sec_guard_path(path)
        except Exception:                           # noqa: BLE001
            pass
    try:
        import secretguard as _sg
        return _sg.guard_path(path)
    except Exception:                               # noqa: BLE001
        return (False, "安全模块不可用, 这个文件我不打开。")


def _guard_text(text):
    """RXH@2026: (放行?, 拒绝话术)。写死在 secretguard/secpolicy 里, 面板没有开关能关。

    三层兜底: launcher -> 直接 import secretguard -> 什么都不通就返回"拒绝"。
    防线本身不可用时绝不放行 —— 宁可多说一句"这个我不能做"。
    """
    if L is not None:
        try:
            return L.sec_guard_text(text)
        except Exception:                           # noqa: BLE001
            pass
    try:
        import secretguard as _sg
        return _sg.guard_text(text)
    except Exception:                               # noqa: BLE001
        return (False, "这个我不做 —— 密钥、密码、token、私钥这类东西, 我一律不读、"
                       "不说、不导、不发。这是写死在我身上的规矩, 面板里没有开关能改。")


try:                                    # RXH@2026: 合规模块没带上来也不能把对话拖死
    import compliance                   # 兜法同 fileview 对 winreg 的处理
except Exception:                       # noqa: BLE001
    compliance = None

try:                                    # RXH@2026 v19: 联网查询模块没带上来, 她就当自己没网
    import websearch
except Exception:                       # noqa: BLE001
    websearch = None

try:                                    # RXH@2026 v22: 路由模块没带上来就只走抓取腿; 借它认代理背后接的是谁, 全程只读
    import router
except Exception:                       # noqa: BLE001
    router = None

# RXH@2026 v22: 代理背后真实路由的 base_url 缓存 = (monotonic 截止时刻, 小写 base)。
# active_stamp() 每问一次都要开一遍 sqlite, 连续问话不能句句去刷人家的库, 故缓存 10 秒;
# 这 10 秒也是「用户在 CC Switch 里手切了路由」到「她下一次提问能察觉」的最大滞后, 值了。
PROXY_BASE_TTL = 10.0
_proxy_base_cache = (0.0, "")

DEFAULT_BASE = "http://127.0.0.1:15721"
CHAT_PATH = "/v1/chat/completions"
MODELS_PATH = "/v1/models"
# 代理没起 / 拉不到模型列表时的兜底, 只是让菜单不空, 真发请求仍会报错说明情况
FALLBACK_MODELS = ["qwen3.8-flash", "glm-5.2", "deepseek-v4.1-flash"]

STATE_IDLE = "idle"
STATE_THINKING = "thinking"
STATE_ERROR = "error"

# 人设: 和 pet.py 里那几组台词(PHRASES_IDLE 的"水占术/星盘")保持一致的口吻
DEFAULT_SYSTEM = (
    "你是常驻用户桌面的桌宠「千小姐」, 一位嘴上不饶人但很贴心的占星术士。"
    "说话要求: 中文、口语化、最多两句话, 可以带一点水占术和星象的梗; "
    "不要用 Markdown、不要列表、不要代码块、不要客套的开场和收尾; "
    "用户正在写代码, 简短陪伴就好。确实不知道的事就说不知道, 不要编。"
)

_MAX_REPLY_CHARS = 900          # 单条回复的显示上限, 超出截断


# ------------------------------------------------------------------ 小工具
def norm_base(url: str) -> str:
    """把用户填的配置统一成 'http://host:port' 形态(容错他把整条 endpoint 粘进来)。"""
    u = (url or "").strip()
    if not u:
        return DEFAULT_BASE
    if not u.lower().startswith(("http://", "https://")):
        u = "http://" + u
    u = u.rstrip("/")
    for suffix in (CHAT_PATH, MODELS_PATH, "/v1"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    return u or DEFAULT_BASE


def base_is_bailian(base: str) -> bool:
    """RXH@2026 v22: 这个 base 像不像百炼/DashScope —— v20 那句域名判定收成一处, 两处复用。

    只认特征串不做严格解析: 能认 enable_search 的前提就是域名带这两个字样, 宁可宽松。
    """
    b = str(base or "").lower()
    return "dashscope" in b or "aliyuncs" in b


def base_is_loopback(base: str) -> bool:
    """RXH@2026 v22: base 的 host 是不是本机回环 —— CC Switch 代理就长这副样子。

    认 127.0.0.0/8、localhost、::1 (带方括号的 [::1]:15721 由 hostname 负责剥);
    只填了 host:port 也兜上。解析不动就回 False —— 宁可少认, 也不把远程路由当成能窥探的本地代理。
    """
    try:
        u = str(base or "").strip().lower()
        if u and not u.startswith(("http://", "https://")):
            u = "http://" + u
        host = urllib.parse.urlsplit(u).hostname or ""
    except Exception:    # noqa: BLE001 - 解析不动就当不是本地代理
        return False
    return host in ("localhost", "::1") or host.startswith("127.")


def tidy(text: str, limit: int = _MAX_REPLY_CHARS) -> str:
    """把模型输出压成适合气泡显示的纯文本。"""
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"```[a-zA-Z0-9_+\-.]*", "", t)          # 去掉围栏标记
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{2,}", "\n", t)
    t = t.strip()
    if len(t) > limit:
        t = t[:limit].rstrip() + "…"
    return t


def _int_cfg(cfg: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(cfg.get(key, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _float_cfg(cfg: dict, key: str, default: float) -> float:
    try:
        v = float(cfg.get(key, default))
    except (TypeError, ValueError):
        return default
    return v


def http_json(url: str, payload=None, timeout: float = 8.0, headers=None):
    """GET(payload=None) 或 POST 一个 JSON, 返回解析后的 dict。"""
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "QianPet/1.0 (desktop-pet chat)")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8", "replace"))


def extract_models(js) -> list:
    """兼容两种返回形态: CC Switch(codex) 的 {"models":[{"slug":...}]} 和
    OpenAI 官方风格的 {"data":[{"id":...}]}。按 priority 升序排。"""
    items = []
    if isinstance(js, dict):
        items = js.get("models") or js.get("data") or []
    out, seen = [], set()
    for m in items or []:
        if isinstance(m, str):
            name, disp = m, m
        elif isinstance(m, dict):
            name = (m.get("slug") or m.get("id") or m.get("display_name")
                    or m.get("name") or "")
            disp = m.get("display_name") or name
            if str(m.get("visibility") or "").lower() in ("hide", "hidden"):
                continue
        else:
            continue
        name = str(name or "").strip()
        if name and name not in seen:
            seen.add(name)
            pr = m.get("priority") if isinstance(m, dict) else None
            out.append((9999 if pr is None else int(pr), name, disp))
    out.sort(key=lambda x: (x[0], x[1]))
    return [(name, disp) for _pr, name, disp in out]


def pick_reply(js) -> tuple:
    """从 chat/completions 响应里捞正文。返回 (文本, 错误说明, usage, finish_reason)。"""
    if not isinstance(js, dict):
        return "", "代理返回的不是 JSON", {}, ""
    usage = js.get("usage") or {}
    err = js.get("error")
    if err:
        if isinstance(err, dict):
            return "", str(err.get("message") or err.get("code") or "上游报错"), usage, ""
        return "", str(err), usage, ""
    choices = js.get("choices") or []
    if not choices:
        return "", "返回里没有 choices", usage, ""
    ch = choices[0] or {}
    fin = str(ch.get("finish_reason") or "")
    msg = ch.get("message") or {}
    text = (msg.get("content") or "").strip()
    if not text:                                   # 有些模型只回了推理内容
        text = (msg.get("reasoning_content") or "").strip()
    if not text:
        text = (ch.get("text") or "").strip()
    if not text:
        return "", "模型回了个空, 试试换一个非 reasoning 模型", usage, fin
    return text, "", usage, fin


PRO_FALLBACK_CHARS = 60         # 条子里没写字数上限时的收口口径


def auth_headers(cfg) -> dict:
    """CC Switch 自己管凭据, 桌宠平时一个 key 都不带; 只有代理要求鉴权才挂上。"""
    key = str((cfg or {}).get("api_key") or "").strip()
    return {"Authorization": "Bearer " + key} if key else {}


def _clip_line(text, limit: int) -> str:
    """压成一行再按字数收口 —— 气泡和 TXT 都只装得下一行。

    和 pokeai.one_line 同口径, 但那边管的是台词本(160 字), 这边管的是气泡。
    """
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:max(1, int(limit))]


def one_sentence(text, limit: int) -> str:
    """把回话收成一句气泡装得下的话: 剥 Markdown/引号, 只留第一句, 超长截断。

    全项目只有这一处收口。v18 的戳一戳原本自带一份 tidy_text(), 和这个只差
    "自报家门的前缀"和"只留第一句"两步 —— 现在合成一份, 两步都留着。
    气泡为什么要死抠字数: 长文本会把画布撑大, 画布一撑大桌宠就被推得挪位。
    """
    s = tidy(str(text or ""), max(4, int(limit)) * 3)
    s = re.sub(r"[*_#`>]+", "", s)
    s = re.sub(r"^[-+\u00b7\s]+", "", s)
    s = s.strip().strip("\"'\u201c\u201d\u2018\u2019\u300c\u300d\u300e\u300f《》")
    s = re.sub(r"^[\s「『【]*(千小姐|小千|我|她)[」』】]?\s*[:：]\s*", "", s)
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])", s) if p.strip()]
    if len(parts) > 1:
        s = parts[0]
    s = _clip_line(s, max(4, int(limit)))
    if not s:
        s = _clip_line(parts[0] if parts else "", max(4, int(limit)))
    return s.rstrip("。！？!?；;,，、 ")


def pick_model(cfg, base, headers, timeout) -> str:
    """不依赖 Chat 实例的模型口径: 点过 chat_model 就用它, 否则问 CC Switch 要第一个。

    和 Chat.resolve_model() 各走各路是故意的, 别合: 那个要读实例上的 self.model
    和 list_models 缓存, 而命令行在桌宠没在跑时手上只有一份 cfg, 造不出那个实例。
    """
    want = str((cfg or {}).get("chat_model") or "").strip()
    if want:
        return want
    try:
        names = extract_models(http_json(base + MODELS_PATH, None,
                                         timeout=min(4.0, timeout), headers=headers))
        if names:
            return names[0][0]
    except Exception:  # noqa: BLE001 - 拉不到列表就用兜底, 由真发那一发去撞出原因
        pass
    return FALLBACK_MODELS[0]


def send_once(payload, base, headers, timeout) -> tuple:
    """发一趟, 把各种异常统一压成(正文, 错误说明, usage, finish_reason)。

    这是 Chat._attempt() 剥掉路由闸门之后的那一半: 闸门归调用方管(日常/学习/临时
    三种口径各自决定这一趟准不准发), 这一层只管"发出去 + 把报错说成人话"。
    两处都写在这一份里, 免得命令行那套脾气和桌宠里那套脾气长歪。
    """
    try:
        js = http_json(base + CHAT_PATH, payload, timeout=timeout, headers=headers)
        return pick_reply(js)
    except urllib.error.HTTPError as exc:
        body = ""
        with contextlib.suppress(OSError):
            body = exc.read().decode("utf-8", "replace")[:220]
        hint = {400: "这个 provider 不认请求里的扩展字段",
                401: "代理要求鉴权 —— CC Switch 里当前 provider 的凭据不可用",
                403: "当前 provider 拒绝了这个模型",
                404: "代理上没有这个模型, 换个模型试试",
                429: "被限流了, 等一会儿再问"}.get(exc.code)
        why = "HTTP %s%s" % (exc.code, (" · " + hint) if hint else "")
        if body and "error" in body:
            why += " · " + _brief_body(body)
        return "", why, {}, ""
    except urllib.error.URLError:
        port = str(base).rsplit(":", 1)[-1].strip("/")
        return "", ("连不上 CC Switch 代理 (%s) —— 确认 CC Switch 开着且代理端口是 %s"
                     % (base, port)), {}, ""
    except TimeoutError:
        return "", "回答超时了(%ds), 可以在 settings.json 调大对应的超时" % int(timeout), {}, ""
    except Exception as exc:  # noqa: BLE001
        return "", repr(exc)[:160], {}, ""


def two_shots(base_body: dict, thinking: bool = False, reasoning: str = "") -> list:
    """两发口径: 先发带 enable_thinking=False 的, 不通再发裸的。

    为什么非要两发(老代码在 _plans / _pro_plans / pokeai.plans 里各写了一遍, 现收成一处):
      1) 百炼那几个模型默认先在 reasoning 上烧掉几百 token, 正文被 max_tokens
         截成只剩一个字; enable_thinking=false 这个扩展字段能把一句话从 400 token
         压到 25~39 token, 且正文完整;
      2) 可有些 provider 不认这个扩展字段, 直接 400 —— 那就得再发一枪裸的。
    思考型模型(chat_thinking=true)只发一枪, 且裸的那一枪永远不带 reasoning_effort。
    """
    if thinking:
        p = dict(base_body)
        if reasoning:
            p["reasoning_effort"] = reasoning
        return [p]
    p = dict(base_body)
    p["chat_template_kwargs"] = {"enable_thinking": False}
    if reasoning:
        p["reasoning_effort"] = reasoning
    return [p, dict(base_body)]


def pro_plans(topic, system: str = "", window=None, max_tokens: int = 170,
              temperature: float = 0.95, thinking: bool = False,
              reasoning: str = "") -> list:
    """按"条子"拼主动搭话的请求参数。

    临时导向语只挂在这次请求上: 不进 messages, 也不写进对话日志 TXT。
    条子里自带的 system / max_tokens / temperature / thinking / reasoning 优先,
    没写才用调用方给的默认 —— 这样"她自己看见点事想搭一句"(带上下文)和
    "他戳一下要她现编一句"(不带上下文、字数更小、温度更高)能共用同一张嘴。
    """
    topic = topic or {}
    sys_txt = str(topic.get("system") or system or "")
    temp = topic.get("temperature")
    msgs = []
    if sys_txt:
        msgs.append({"role": "system", "content": sys_txt})
    msgs.extend(list(window or []))
    msgs.append({"role": "user", "content": str(topic.get("guide") or "")})
    body = {"messages": msgs,
            "max_tokens": int(topic.get("max_tokens") or max_tokens),
            "temperature": float(temperature if temp is None else temp),
            "stream": False}
    return two_shots(body, topic.get("thinking", thinking),
                     str(topic.get("reasoning") or reasoning))


def pro_send(cfg, topic, gate=None) -> dict:
    """拿着条子直接发一趟, 不经过 Chat 实例。桌宠在跑时不走这条(走 proactive())。

    给谁用: main.py 的 pokeai_cli —— 桌宠没在跑的时候命令行也得能现编一句。
    两边走的是同一张条子、同一套两发口径、同一个收口函数, 不会再长出第二张嘴。
    返回 {ok, text, error, hint, usage, finish, model}; 任何情况都不抛。
    """
    cfg = cfg or {}
    topic = topic or {}
    hint = ""
    if gate is not None:
        try:
            ok, hint = gate()
        except Exception as exc:  # noqa: BLE001 - 闸门自己坏了不许把这一句带崩
            return {"ok": False, "error": "路由闸门读不动: %s" % repr(exc)[:60],
                    "hint": ""}
        if not ok:
            return {"ok": False,
                    "error": hint or "CC Switch 现在不通, 这一句只能我自己想",
                    "hint": ""}
    base = norm_base(cfg.get("api_base") or DEFAULT_BASE)
    headers = auth_headers(cfg)
    timeout = float(topic.get("timeout") or _float_cfg(cfg, "chat_timeout", 45.0))
    err = ""
    for plan in pro_plans(topic):
        payload = dict(plan)
        payload["model"] = pick_model(cfg, base, headers, timeout)
        text, why, usage, fin = send_once(payload, base, headers, timeout)
        if text:
            limit = int(topic.get("max_chars") or PRO_FALLBACK_CHARS)
            return {"ok": True,
                    "text": (one_sentence(text, limit) if topic.get("tight")
                             else tidy(text, limit)),
                    "usage": usage, "finish": fin, "hint": hint or "",
                    "model": payload["model"]}
        err = why or "没拿到正文"
        if "连不上" in (why or "") or "超时" in (why or ""):
            break                   # 端口没人听/干等到超时, 第二发也只是再等一遍
    return {"ok": False, "error": err or "两发都没回话", "hint": hint or ""}


# --------------------------------------------------------------------- 引擎
class Chat:
    """线程安全的对话状态机。主线程读快照, 工作线程写状态。"""

    def __init__(self, cfg: dict | None = None, history_path=None, log_path=None,
                 profile_path=None):
        self._lock = threading.Lock()
        self.messages: list[dict] = []      # [{role, content, ts}]
        self.state = STATE_IDLE
        self.status = ""
        self.last_error = ""
        self.last_usage: dict = {}
        self.rev = 0                        # 状态版本号, 桌宠靠它判断要不要重画
        self._models_cache: tuple = ([], 0.0)
        self.history_path = Path(history_path) if history_path else None
        self.configure(cfg or {})
        # 记忆本体是桌宠文件夹里的 TXT; chat_history.json 退化成镜像。
        self.log_path = Path(log_path) if log_path else None
        self._log_seen = chatlog.stat(self.log_path) if self.log_path else (0, 0)
        self._log_pending = None            # 外部改动要连续两轮指纹一致才认, 防读到半截文件
        # 学习档案(又一个 TXT): 她对你的观察, 用户可改可删。
        self.profile_path = Path(profile_path) if profile_path else None
        self._prof_seen = (0, 0)
        self._prof_machine = ""             # 她写的那一节
        self._prof_user = ""                # `@@ 我自己补充` 以下, 永远归用户
        self.learn_state = STATE_IDLE
        self.learn_status = ""
        self.learn_error = ""
        self.learn_at = 0.0                 # 上次学成的时间
        self.learn_rev = 0                  # 档案/状态版本号, 桌宠靠它播报
        self._learn_seen = 0                # 上次学时已有多少句(攒够才再学)
        self.learn_usage = {}
        # RXH@2026 v34: 全文研读教材(坐下来啃整本) —— 独立一套状态, 不和学习档案抢锁外的字段
        self._study_state = STATE_IDLE
        self._study_status = ""
        self._study_error = ""
        self._study_rev = 0
        self._study_done = 0
        # 心情底色由桌宠注入(一个返回 str 的回调); 没注入就等于她一直是平静的。
        self.mood_provider = None
        # 只读眼睛(v14): 桌宠注入一个 fn(question) -> str 的回调, 返回该塞进
        # system 的一段"她刚看到的东西"。没注入 = 她从不碰他的文件。
        self.file_provider = None
        # ---- v17 的三个注入点(全可选, 没注入 = 和 v16 一模一样)
        # 路由闸门: fn() -> (可以发吗, 为什么)。RXH@2026 v18 口径: study_allow_public 开着
        # 时学习是可以走 CC Switch 的公用路由的, 但素材只许「对话内容 + 学习文件夹」, 且出门
        # 前逐段脱敏; 闸门本身没变(关到最严照样拒绝, 平时返回 (True, "") 不影响旧行为)。
        self.route_gate = None
        # 记忆库召回: fn(question) -> str, 把 SQLite 里记得的事塞进 system。
        # 没注入 = 长期记忆只有原来那份 TXT 摘要, 行为不变。
        self.memory_provider = None
        # 来源标记: fn(role, content)。每落地一句就告诉桌宠"这句是谁给的",
        # 二次学习的防遗忘回放靠它挑干净样本。没注入 = 什么都不记。
        self.provenance_hook = None
        # ------- 主动搭话: 她自己看到点事就开口, 状态单独一套, 不抢对话的 state
        self.pro_active = False             # 有一次搭话正在请求中
        self.pro_state = STATE_IDLE
        self.pro_status = ""
        self.pro_error = ""
        self.pro_at = 0.0                   # 上次搭话落地的时间
        self.pro_rev = 0                    # 桌宠靠它判断"有新的一句话了"
        self.pro_kind = ""
        self.pro_text = ""                  # 她最终说出口的那句(已 tidy)
        self.pro_usage = {}
        self.pro_told = 0                   # 累计主动搭话次数
        self.load_history()
        self.adopt_log()
        if self.profile_usable():
            learn.ensure(self.profile_path)
        self.profile_refresh(force=True)
        # 档案里已经有她写的东西 -> 只学新话; 档案空着(第一次/被删了) -> 手上的对话全算待学
        self._learn_seen = len(self.messages) if self._prof_machine else 0

    # ------------------------------------------------------------ 配置
    def configure(self, cfg: dict) -> None:
        cfg = cfg or {}
        self.enabled = bool(cfg.get("chat_enabled", True))
        self.base = norm_base(cfg.get("api_base") or cfg.get("api_url"))
        self.model = str(cfg.get("chat_model") or "").strip()      # 空 = 自动挑
        self.system = str(cfg.get("chat_system") or DEFAULT_SYSTEM)
        self.turns = _int_cfg(cfg, "chat_turns", 8, 1, 40)         # 带几轮上下文
        self.max_tokens = _int_cfg(cfg, "chat_max_tokens", 500, 64, 8192)
        self.timeout = _float_cfg(cfg, "chat_timeout", 45.0)
        self.temperature = _float_cfg(cfg, "chat_temperature", 0.8)
        self.show_turns = _int_cfg(cfg, "chat_show_turns", 4, 1, 20)
        self.name = str(cfg.get("name") or "千小姐").strip() or "千小姐"
        self.log_on = bool(cfg.get("chat_log_enabled", True))      # 关掉就完全不写 TXT
        self.memory_on = bool(cfg.get("chat_memory_enabled", True))
        self.memory_chars = _int_cfg(cfg, "chat_memory_chars", 1200, 0, 20000)
        # 学习（言语 + 精神）。
        self.learn_on = bool(cfg.get("learn_enabled", True))
        self.learn_min_msgs = _int_cfg(cfg, "learn_min_msgs", 12, 2, 400)
        self.learn_gap = _int_cfg(cfg, "learn_min_minutes", 20, 0, 1440) * 60.0
        self.learn_chars = _int_cfg(cfg, "learn_chars", 700, 0, 8000)
        self.learn_tokens = _int_cfg(cfg, "learn_max_tokens", 600, 128, 4096)
        self.learn_turns = _int_cfg(cfg, "learn_sample_turns", 24, 4, 200)
        # ---- v18 实时学习 + 范围闸门 (RXH@2026)
        self.learn_rt = bool(cfg.get("learn_realtime_enabled", True))
        self.learn_rt_gap = _int_cfg(cfg, "learn_realtime_gap_seconds", 120, 10, 3600) * 1.0
        self.learn_scope = bool(cfg.get("learn_scope_limited", True))
        self.allow_public_learn = bool(cfg.get("study_allow_public", True))
        # RXH@2026: 脱敏要读 redact_enabled / abstraction_level 这些键, 顺手存一份配置快照;
        # configure 会被反复调, 覆盖就是最新的。
        self._learn_cfg = dict(cfg)
        # RXH@2026 v19: 联网查询 —— 「帮我查查」话术触发, 只在 chat 工作线程里跑
        self.web_on = bool(cfg.get("web_search_enabled", True))
        self._web_cfg = dict(cfg)
        # RXH@2026 v20: 原生联网搜索开关 —— 路由是百炼/DashScope 时优先让模型自带搜索
        self.web_native = bool(cfg.get("web_native_search", True))
        # ---- 主动搭话
        self.pro_on = bool(cfg.get("proactive_enabled", True))
        self.pro_tokens = _int_cfg(cfg, "proactive_max_tokens", 170, 40, 1200)
        self.pro_timeout = _float_cfg(cfg, "proactive_timeout", 22.0)
        self.pro_max_chars = _int_cfg(cfg, "proactive_max_chars", 110, 20, 600)
        # 实测: 百炼这几个模型默认会先在 reasoning 上烧掉几百 token, 正文反而被
        # max_tokens 截成一个字。chat_template_kwargs.enable_thinking=false 能被
        # 这个代理认下来, 一句话的回复从 400 token 掉到 25~39 token, 且正文完整。
        # 所以桌宠默认关掉思考; 想让它认真想想就把 chat_thinking 设成 true。
        self.thinking = bool(cfg.get("chat_thinking", False))
        self.reasoning = str(cfg.get("chat_reasoning_effort") or "").strip()
        # ---- 只读眼睛: 关掉 = 一个字都不看, 和 v13 完全一致
        self.file_on = bool(cfg.get("file_view_enabled", True))
        self.headers = auth_headers(cfg)      # 口径见 auth_headers(), 和命令行共用一份

    # ------------------------------------------------------------ 历史
    def load_history(self) -> None:
        p = self.history_path
        if not p or not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rows = data.get("messages") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return
        msgs = []
        for m in rows:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            content = str(m.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                msgs.append({"role": role, "content": content,
                             "ts": float(m.get("ts") or 0.0)})
        with self._lock:
            self.messages = msgs[-40:]
            self.rev += 1

    def save_history(self) -> None:
        p = self.history_path
        if not p:
            return
        try:
            with self._lock:
                rows = self.messages[-40:]
            tmp = p.with_suffix(".json.tmp")
            # migrated 标记: 老 json 的记忆只允许被一次性抄进 TXT,
            # 之后用户删掉 TXT 就是真失忆, 不能再从 json 把记忆捞回来。
            tmp.write_text(json.dumps({"messages": rows, "migrated": True},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    # ------------------------------------------------- 对话日志(TXT) = 记忆本体
    def log_usable(self) -> bool:
        return bool(self.log_path) and bool(self.log_on)

    def memory_count(self) -> int:
        """记忆里现在有多少句话(不是多少轮)。"""
        with self._lock:
            return len(self.messages)

    def write_log(self, role: str, content: str) -> bool:
        """把一句话抄进 TXT。写完刷新指纹, 免得自己的写入被当成"用户在外面改过"。"""
        if not self.log_usable():
            return False
        if chatlog.append(self.log_path, role, content, None, self.name):
            self._log_seen = chatlog.stat(self.log_path)
            self._log_pending = None
            return True
        return False

    def adopt_log(self) -> None:
        """启动时认领记忆: TXT 里有话就以 TXT 为准;
        TXT 从没建过而老 json 里有对话 -> 一次性迁移进去, 之后 TXT 是唯一事实源。"""
        if not self.log_usable():
            return
        p = self.log_path
        from_txt = chatlog.parse(p, self.name)
        if from_txt:
            with self._lock:
                self.messages = from_txt
                self.rev += 1
            self._log_seen = chatlog.stat(p)
            self._log_pending = None
            self.save_history()
            return
        old = []
        try:
            if self.history_path and self.history_path.exists():
                data = json.loads(self.history_path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and not data.get("migrated"):
                    for m in (data.get("messages") or []):
                        if (isinstance(m, dict) and m.get("role") in ("user", "assistant")
                                and str(m.get("content") or "").strip()):
                            old.append({"role": m["role"],
                                        "content": str(m["content"]).strip(),
                                        "ts": float(m.get("ts") or 0.0)})
        except (OSError, ValueError, TypeError):
            old = []
        chatlog.ensure(p, self.name)
        self._log_seen = chatlog.stat(p)
        self._log_pending = None
        if old:
            with self._lock:
                self.messages = old[-chatlog.RAM_LIMIT:]
                self.rev += 1
            chatlog.write_all(p, self.messages, self.name)
            self._log_seen = chatlog.stat(p)
            self.save_history()
        elif self.messages:
            # TXT 里一句对话都没有(刚被删掉/被清空) -> 记忆就是空的。
            # 绝不从 chat_history.json 镜像把旧对话捞回来, 否则「删掉 TXT
            # 就彻底失忆」这条规则在重启之后会被悄悄推翻。
            with self._lock:
                self.messages = []
                self.rev += 1
            self.save_history()

    def maybe_reload_log(self) -> bool:
        """用户直接编辑了 TXT(删几行 = 忘掉那几句, 加几句 = 多几段记忆) -> 热同步。

        连续两轮指纹一致才动手: 记事本写文件是"先清空再写", 中间那一瞬可能读到半截。
        """
        if not self.log_usable():
            return False
        p = self.log_path
        st = chatlog.stat(p)
        if st == self._log_seen:
            self._log_pending = None
            return False
        if self._log_pending != st:
            self._log_pending = st
            return False
        self._log_pending = None
        self._log_seen = st
        msgs = chatlog.parse(p, self.name)
        with self._lock:
            now = [(m["role"], m["content"]) for m in self.messages]
            new = [(m["role"], m["content"]) for m in msgs]
            if now == new:
                if not p.exists():
                    chatlog.ensure(p, self.name)
                    self._log_seen = chatlog.stat(p)
                return False
            self.messages = msgs
            self.rev += 1
        self.save_history()
        return True

    def memory_block(self) -> str:
        """上下文窗口之外的老对话, 压成一段"长期记忆"。"""
        if not self.memory_on or self.memory_chars <= 0:
            return ""
        with self._lock:
            msgs = list(self.messages)
        keep = self.turns * 2
        older = msgs[:-keep] if len(msgs) > keep else []
        if not older:
            return ""
        try:
            return chatlog.digest(older, self.memory_chars, self.name)
        except Exception:  # noqa: BLE001 - 记忆摘要绝不能把正常问答带崩
            return ""

    def gate_block(self) -> str:
        """出门前的路由闸门。返回空串 = 放行; 否则是这一趟不许发的理由。"""
        fn = self.route_gate
        if not fn:
            return ""
        try:
            ok, why = fn()
        except Exception:  # noqa: BLE001 - 闸门自己坏了不许把对话也关掉
            return ""
        return "" if ok else str(why or "路由不对, 这一趟先不发")

    def recall_block(self, question: str) -> str:
        """SQLite 记忆里跟他这句话对得上的那几条(v17)。没注入/炸了 = 空。

        别和上面那个 memory_block() 混: 那个是 v1 起就有的"老对话压成一段摘要"
        (对话日志里的长期记忆), 这个是 v17 新加的"按他这句现翻记忆库"。两样都要,
        各走各路 —— 前者进 system_text, 后者进这一趟的 extra。
        """
        fn = self.memory_provider
        if not fn or not question:
            return ""
        try:
            return str(fn(question) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def provenance(self, role: str, content: str) -> None:
        """落一句就报一句的来源(谁给的这句话)。报不动就算了, 不打断对话。"""
        fn = self.provenance_hook
        if not fn or not content:
            return
        try:
            fn(role, content)
        except Exception:  # noqa: BLE001
            return

    def file_block(self, question: str) -> str:
        # RXH@2026 安全铁闸: 问的就是凭据类东西 -> 不去翻他的文件
        """他这句话要不要去翻文件, 翻到了什么。

        只在**他开口问**这条路径上调用。主动搭话(_pro_plans)永远不走这里 ——
        她不该趁他没问的时候去读他的硬盘。回调没给/炸了/关了都当没这回事。
        """
        fn = self.file_provider
        if not (self.file_on and fn) or not question:
            return ""
        try:
            return str(fn(question) or "").strip()
        except Exception:  # noqa: BLE001 - 翻文件绝不能把正常问答带崩
            return ""

    def web_block(self, question: str) -> str:
        """RXH@2026 v19: 他说「帮我查查X」时上网搜一把, 结果当本轮 extra 上下文。

        只在提问路径上调用(主动搭话永远不走这里); 没网/搜不动都返回"如实告知"
        说明块而非空串, 免得她拿记忆硬编; 任何一步炸了都当没这回事。
        """
        if not (self.web_on and websearch is not None) or not question:
            return ""
        def _say(s):
            try:
                with self._lock:
                    if self.state == STATE_THINKING and s:
                        self.status = s
                        self.rev += 1
            except Exception:  # noqa: BLE001
                pass
        try:
            return str(websearch.web_ask(
                question, getattr(self, "_web_cfg", None) or {}, _say) or "").strip()
        except Exception:  # noqa: BLE001 - 联网查询绝不能把正常问答带崩
            return ""

    def _proxy_real_base(self) -> str:
        """RXH@2026 v22: 本地代理背后真实路由的 base_url(小写); 认不出来一律回 ""。

        为什么要多这一问: self.base 平时就是 CC Switch 的 127.0.0.1:15721, 域名里永远不含
        dashscope/aliyuncs, 可代理背后接的也许正是百炼 —— 不问这一句, v20 的原生搜索腿在
        代理模式下永远走不到。router.active_stamp(cfg, mode) 回 (标识, 中文标签, base_url_norm),
        纯只读(库以 mode=ro 打开, 不写盘不起后台补探), 但每次都要开一遍 sqlite, 所以外面套了
        一层 PROXY_BASE_TTL 的模块级缓存。cfg 复用 configure() 存下的 _web_cfg —— 那就是桌宠
        传进来的整份 settings, 和 pet.pump_route_watch 递给 active_stamp 的是同一份。
        router 为 None / 指纹为空 / 任何异常, 一律回 ""(调用方退回 v19 抓取腿), 绝不抛。
        """
        global _proxy_base_cache            # RXH@2026 v22: 双字段缓存 (截止时刻, 值)
        now = time.monotonic()
        until, cached = _proxy_base_cache
        if now < until:
            return cached
        real = ""
        try:
            if router is not None:
                cfg = getattr(self, "_web_cfg", None) or {}
                stamp = router.active_stamp(cfg, cfg.get("route_mode", "daily"))
                if isinstance(stamp, (tuple, list)) and len(stamp) >= 3:
                    real = str(stamp[2] or "").strip().lower()
        except Exception:                # noqa: BLE001 - 侦测失败就当没命中百炼
            real = ""
        _proxy_base_cache = (now + PROXY_BASE_TTL, real)
        return real

    def _native_web(self, question: str) -> tuple:
        """RXH@2026 v22: 「帮我查查」+ 开关允许 + base(或本地代理背后)是百炼 → (指令块, 查询词)。

        任何一条不满足都返回 ("", "") , 调用方回退 v19 的网页抓取腿。绝不抛。
        """
        try:
            if not (self.web_on and getattr(self, "web_native", False)):
                return "", ""
            if websearch is None or not question:
                return "", ""
            hit, query = websearch.search_intent(question)
            if not hit:
                return "", ""
            base = (self.base or "").lower()
            # 域名判定: DashScope OpenAI 兼容端点才认 enable_search, 本地模型路由不认
            if not base_is_bailian(base):
                # RXH@2026 v22: 代理模式的盲区 —— self.base 看不穿, 只有本地回环这一种才值得
                # 去问一次路由指纹; 明确的远程/本地模型路由(非回环)照旧直接判死, 行为不变。
                if not base_is_loopback(base):
                    return "", ""
                if not base_is_bailian(self._proxy_real_base()):
                    return "", ""
            q = (query or "").strip() or str(question).strip()[:80]
            block = ("【联网查询·原生】他让你上网查: %s\n"
                     "这一趟请求已带 enable_search, 你会拿到现搜的网页内容; "
                     "请根据搜索结果回答, 自然说出查到的关键信息; "
                     "搜不到或不靠谱就如实告诉他没查到, 别拿记忆硬编。" % q)
            return block, q
        except Exception:  # noqa: BLE001 - 判定失败就当没触发, 退回抓取腿
            return "", ""

    def system_text(self, extra: str = "") -> str:
        """人设 + 长期记忆 + 学习档案。三样都是文件里读出来的, 都能被用户改掉。

        extra 是这一次提问临时带上的上下文(比如她刚翻到的文件), 不落盘、不进记忆。
        """
        parts = [self.system]
        mem = self.memory_block()
        if mem:
            parts.append(mem)
        prof = self.profile_block()
        if prof:
            parts.append(prof)
        # RXH@2026 v34: 她把整本教材研读出来的笔记, 单独一段带进 system(和学习档案分开算预算)
        try:
            note = self.study_block()
            if note:
                parts.append(note)
        except Exception:                          # noqa: BLE001 - 笔记绝不能把正常问答带崩
            pass
        mood_block = self.mood_block()
        if mood_block:
            parts.append(mood_block)
        if extra:
            parts.append(extra)
        return "\n\n".join(parts)

    def mood_block(self) -> str:
        """她此刻的心情 -> system 里的一行底色。回调没给/炸了都当没这回事。"""
        fn = self.mood_provider
        if not fn:
            return ""
        try:
            return str(fn() or "").strip()
        except Exception:  # noqa: BLE001 - 心情绝不能把正常问答带崩
            return ""

    # 学习档案（言语 + 精神）。
    def profile_usable(self) -> bool:
        return bool(self.profile_path)

    def profile_refresh(self, force: bool = False) -> bool:
        """档案文件被用户手改过 -> 重新读进来。指纹没变就什么都不做。"""
        if not self.profile_usable():
            return False
        st = learn.stat(self.profile_path)
        if st == self._prof_seen and not force:
            return False
        self._prof_seen = st
        machine, user, _exists = learn.read(self.profile_path)
        changed = (machine != self._prof_machine) or (user != self._prof_user)
        self._prof_machine, self._prof_user = machine, user
        return changed

    def profile_block(self) -> str:
        """档案转成 system 里的一段(用户自己补充那节优先保留)。"""
        if not self.learn_on or self.learn_chars <= 0:
            return ""
        try:
            self.profile_refresh()
            return learn.block(self._prof_machine, self._prof_user,
                               self.learn_chars, self.name)
        except Exception:  # noqa: BLE001 - 档案绝不能把正常问答带崩
            return ""

    def learn_stats(self) -> dict:
        with self._lock:
            msgs = list(self.messages)
        return learn.stats(msgs, self.name)

    def learn_pending(self, msgs=None) -> int:
        """距离上次学习, 新攒了几句。msgs 由已经握着锁的调用方传进来, 别二次加锁。"""
        if msgs is not None:
            return max(0, len(msgs) - self._learn_seen)
        with self._lock:
            return max(0, len(self.messages) - self._learn_seen)

    def learn_due(self, msgs=None) -> bool:
        if not (self.learn_on and self.profile_usable()):
            return False
        if self.learn_state == STATE_THINKING:
            return False
        # RXH@2026: 实时学习先命中 —— 每轮对话后就增量学, 只卡一个最小间隔秒数。
        # learn_at 初值是 0, 所以启动后第一轮对话就够格, 这是预期行为。
        if (self.learn_rt and self.learn_pending(msgs) >= 1
                and (time.time() - self.learn_at) >= self.learn_rt_gap):
            return True
        return (self.learn_pending(msgs) >= self.learn_min_msgs
                and (time.time() - self.learn_at) >= self.learn_gap)

    def maybe_auto_learn(self) -> bool:
        """聊够了、也隔够了, 就自己在后台学一次。

        RXH@2026 v33: force=False -> 这一路只吃对话, 不碰学习文件夹里的教材。
        """
        return self.learn_now(force=False)

    def learn_now(self, force: bool = False) -> bool:
        """起一个后台线程去琢磨用户。主线程永远不碰网络(看门狗会误杀)。"""
        if not self.profile_usable():
            return False
        with self._lock:
            if self.learn_state == STATE_THINKING:
                return False
            # 注意: 这里已经持有 self._lock(非重入), 必须把 messages 直接递进去,
            # 否则 learn_due -> learn_pending 会再来抢同一把锁 -> 主线程死锁。
            if not force and not self.learn_due(self.messages):
                return False
            # RXH@2026 v33: 教材采用手动开启学习 —— force(用户点「立刻学习」/IPC LEARN)
            # 才是"手动"信号; 实时自动学习带不动教材(inbox_pending 里判 manual)。
            self._learn_manual = bool(force)
            self.learn_state = STATE_THINKING
            # RXH@2026: 实时模式播报得清楚点, 省得以为她又在攒批
            self.learn_status = ("在琢磨你(实时)…" if self.learn_rt else "在琢磨你…")
            self.learn_error = ""
            self.learn_rev += 1
        threading.Thread(target=self._learn_run, daemon=True).start()
        return True

    def _learn_payload(self, prompt: str, model: str) -> dict:
        p = {"messages": [{"role": "system", "content": learn.LEARN_SYSTEM},
                          {"role": "user", "content": prompt}],
             "max_tokens": self.learn_tokens,
             "temperature": 0.4,
             "stream": False,
             "model": model}
        if not self.thinking:                       # 学习不需要长篇推理
            p["chat_template_kwargs"] = {"enable_thinking": False}
        return p

    def _learn_safe(self, text: str) -> str:
        """RXH@2026: 学习素材出门前逐行脱敏 —— 范围闸门/公用路由有一条开着就过。

        compliance 没装、模块自己报错、两个开关都关着 -> 原样返回: 脱敏只是加保险,
        绝不能反过来把学习带崩。sanitize 给的是 (正文, 命中说明), 这里只要正文。
        """
        t = text or ""
        if not t:
            return t
        # RXH@2026 安全铁闸: 学习素材里凡是索要密钥/凭据的句子整行摘除 ——
        # 免得把这种话当成"他教过我的事"记进档案, 哪天自己又冒出来问一遍。
        # 这一步排在合规脱敏之前, 而且不受 learn_scope/allow_public_learn 两个开关管:
        # 写死的规矩没有开关。
        try:
            kept = [ln for ln in t.split(chr(10)) if _guard_text(ln)[0]]
            t = chr(10).join(kept)
        except Exception:                           # noqa: BLE001
            pass
        if not t or compliance is None:
            return t
        if not (self.learn_scope or self.allow_public_learn):
            return t
        try:
            cfg = getattr(self, "_learn_cfg", None) or {}
            return chr(10).join(compliance.sanitize(l, cfg)[0] for l in t.split(chr(10)))
        except Exception:  # noqa: BLE001
            return t

    def _learn_run(self) -> None:
        st = self.learn_stats()
        if not st.get("n_user"):
            with self._lock:
                self.learn_state = STATE_IDLE
                self.learn_status = ""
            return
        with self._lock:
            sample = learn.sample_dialog(self.messages, self.learn_turns)
        old_machine, user_zone = self._prof_machine, self._prof_user
        sample = self._learn_safe(sample)           # RXH@2026: 对话样本出门前先脱敏
        # RXH@2026 范围闸门: 能进学习素材的就两样 —— 对话内容 + 桌宠目录下的学习文件夹。
        # 投喂只从档案所在目录里那个文件夹扫, 没建过/读不到都当没有; 任何一步炸了都不许
        # 影响学习主流程, 而且没学成不记账(inbox_commit), 这批文件下一轮重学。
        app_dir = str(Path(self.profile_path).parent) if self.profile_path else ""
        inbox_text, inbox_files = "", []
        manual = bool(getattr(self,"_learn_manual",False))
        if self.learn_scope and app_dir and (manual or not self._learn_cfg.get("confirm_textbook",True)):
            try:
                inbox_text, inbox_files = learn.inbox_pending(
                    app_dir, self._learn_cfg,
                    manual=bool(getattr(self, "_learn_manual", False)))
                inbox_text = self._learn_safe(inbox_text)   # RXH@2026: 投喂材料也逐行脱敏
            except Exception:  # noqa: BLE001 - 投喂出问题 = 这轮没有投喂
                inbox_text, inbox_files = "", []
        prompt = learn.learn_prompt(st, sample, old_machine, user_zone,
                                    material=inbox_text)   # RXH@2026
        try:
            model = self.resolve_model()
        except Exception:  # noqa: BLE001
            model = self.model or ""
        plans = [self._learn_payload(prompt, model)]
        alt = dict(plans[0])
        alt.pop("chat_template_kwargs", None)
        if "chat_template_kwargs" in plans[0]:
            plans.append(alt)                       # provider 不认扩展字段就原样再发一次
        text, why, usage = "", "", {}
        for plan in plans:
            txt, err, u, _fin = self._attempt(plan)
            if txt:
                text, usage = txt, u
                break
            if err:
                why = err
                if "连不上" in err:
                    break
        written = False
        if text:
            machine = learn.normalize_sections(learn.clean_machine(text))
            if machine:
                written = learn.write_machine(self.profile_path, machine, user_zone)
        elif not old_machine:
            # 模型没通, 而且手上还没有档案 -> 用纯统计兜底, 学习这件事不依赖网络
            written = learn.write_machine(
                self.profile_path,
                learn.normalize_sections(learn.fallback_machine(st)), user_zone)
        with self._lock:
            self.learn_usage = usage or {}
            if written:
                self.learn_at = time.time()
                self._learn_seen = len(self.messages)
                self.learn_state = STATE_IDLE
                self.learn_status = ""
                self.learn_error = ""
                self.learn_rev += 1
                self._prof_seen = learn.stat(self.profile_path)
                m, u, _e = learn.read(self.profile_path)
                self._prof_machine, self._prof_user = m, u
            else:
                self.learn_state = STATE_ERROR
                self.learn_status = "没学成"
                self.learn_error = why or "档案写不进去"
        # RXH@2026: 档案真写成了才给这批投喂文件记进度, 学不成就不记 —— 下轮重学它们。
        if written and app_dir and inbox_files:
            try:
                learn.inbox_commit(app_dir, self._learn_cfg, inbox_files)
            except Exception:  # noqa: BLE001 - 记账炸了不影响已经学到的东西
                pass

    # ------------------------------------------------ RXH@2026 v34: 全文研读教材
    def study_block(self) -> str:
        """研读笔记 -> system 里的一段。budget=0 或没笔记返回空串。"""
        if not self.learn_on or not self.profile_usable() or learn is None:
            return ""
        try:
            sc = learn.study_cfg(self._learn_cfg or {})
            if sc["study_inject_chars"] <= 0:
                return ""
            return learn.note_block(self._app_dir(), self._learn_cfg,
                                    sc["study_inject_chars"], self.name)
        except Exception:                          # noqa: BLE001
            return ""

    def study_due(self) -> bool:
        """还有没读完的文档、且现在没在读 -> 可以开一轮研读。"""
        if not self.profile_usable() or not learn.study_cfg(getattr(self, "_learn_cfg", None) or {})["study_doc_enabled"]:
            return False
        with self._lock:
            if self._study_state == STATE_THINKING:
                return False
        try:
            return bool(learn.pending_docs(self._app_dir(), self._learn_cfg))
        except Exception:                          # noqa: BLE001
            return False

    def _app_dir(self) -> str:
        return str(Path(self.profile_path).parent) if self.profile_path else ""

    def study_doc_now(self, force: bool = True) -> bool:
        """右键菜单 / IPC STUDYDOC: 起后台线程去啃教材(主线程绝不碰网络)。"""
        if not self.profile_usable() or learn is None:
            return False
        if not learn.study_cfg(getattr(self, "_learn_cfg", None) or {})["study_doc_enabled"]:
            return False
        with self._lock:
            if self._study_state == STATE_THINKING:
                return False
            try:
                if not learn.pending_docs(self._app_dir(), self._learn_cfg):
                    return False
            except Exception:                      # noqa: BLE001
                return False
            self._study_state = STATE_THINKING
            self._study_status = "在读教材…"
            self._study_error = ""
            self._study_rev += 1
        threading.Thread(target=self._study_run, daemon=True).start()
        return True

    def _study_payload(self, prompt: str, model: str) -> dict:
        p = {"messages": [{"role": "system", "content": learn.NOTE_SYSTEM},
                          {"role": "user", "content": prompt}],
             "max_tokens": 400, "temperature": 0.3, "stream": False, "model": model}
        if not self.thinking:                       # 研读不需要长篇推理
            p["chat_template_kwargs"] = {"enable_thinking": False}
        return p

    def _study_run(self) -> None:
        """一段一趟: 挑未读的下一段 -> 公用 AI 提炼要点 -> 写进笔记 -> 记进度, 到量或到点收工。

        全程套 v20 的纪律: 出门前逐行脱敏(_learn_safe), 请求过 _attempt 的密钥铁闸与
        公用路由; 读一段记一段, 中途被关掉也不白读; 任何一步炸了都不抛到主线程。
        """
        cfg = self._learn_cfg or {}
        sc = learn.study_cfg(cfg)
        app_dir = self._app_dir()
        try:
            model = self.resolve_model()
        except Exception:                          # noqa: BLE001
            model = self.model or ""
        deadline = time.time() + sc["study_run_seconds"]
        budget = sc["study_chunks_per_run"]
        read = 0
        err = ""
        while read < budget and time.time() < deadline:
            try:
                pick = learn.pick_chunk(app_dir, cfg)
            except Exception:                      # noqa: BLE001
                pick = None
            if not pick:
                # 队列里只剩翻不开的(坏 docx / 空正文): 记一笔跳过, 别让它永远堵在待读里
                try:
                    stuck = learn.pending_docs(app_dir, cfg)
                except Exception:                  # noqa: BLE001
                    stuck = []
                moved = 0
                for r in stuck:
                    try:
                        if not learn.chunks_for(r["key"], r["size"], r["mts"], cfg):
                            learn.mark_unreadable(app_dir, cfg, r["key"],
                                                  r["size"], r["mts"], r["total"])
                            moved += 1
                    except Exception:              # noqa: BLE001
                        continue
                if moved:
                    err = "%d 份读不出正文, 已跳过" % moved
                break
            rec, idx, chunk, total = pick
            prior = "\n".join(learn.note_points_for(app_dir, rec["name"], cfg))
            prompt = self._study_safe(learn.study_prompt(rec["name"], idx, total, chunk, prior))
            plans = [self._study_payload(prompt, model)]
            alt = dict(plans[0])
            alt.pop("chat_template_kwargs", None)
            if "chat_template_kwargs" in plans[0]:
                plans.append(alt)
            text = ""
            for plan in plans:
                try:
                    txt, why, _u, _f = self._attempt(plan)
                except Exception as exc:           # noqa: BLE001
                    txt, why = "", repr(exc)
                if txt:
                    text = txt
                    break
                if why:
                    err = why
            if not text:
                break                              # 这段没读成 -> 不记进度, 下次重来
            try:
                learn.append_note_points(app_dir, rec["name"], learn._clean_points(text), cfg)
                learn.mark_chunk(app_dir, cfg, rec["key"], idx, total, rec["size"], rec["mts"])
            except Exception:                      # noqa: BLE001
                pass
            read += 1
            with self._lock:
                self._study_status = "在读教材… 本轮已读 %d 段" % read
                self._study_rev += 1
        with self._lock:
            self._study_state = STATE_IDLE
            self._study_done += read
            self._study_status = ""
            self._study_error = err if (read == 0 and err) else ""
        if read:
            try:
                self.learn_rev += 1                # 让桌宠的气泡/播报刷新一次
            except Exception:                      # noqa: BLE001
                pass

    def _study_safe(self, text: str) -> str:
        """研读材料走和学习素材同一套出门前脱敏(密钥铁闸 + 合规), 复用 _learn_safe。"""
        try:
            return self._learn_safe(text)
        except Exception:                          # noqa: BLE001
            return text or ""

    def study_snapshot(self) -> dict:
        app_dir = self._app_dir()
        dp = {}
        try:
            dp = learn.doc_progress(app_dir, self._learn_cfg)
        except Exception:                          # noqa: BLE001
            dp = {}
        with self._lock:
            return {"state": self._study_state, "status": self._study_status,
                    "error": self._study_error, "rev": self._study_rev,
                    "done": int(dp.get("done") or 0), "total": int(dp.get("total") or 0),
                    "pending_docs": int(dp.get("pending_docs") or 0),
                    "finished": bool(dp.get("finished")), "enabled": bool(dp.get("enabled")),
                    "docs": dp.get("docs") or []}

    def study_status_line(self) -> str:
        s = self.study_snapshot()
        if not s.get("enabled"):
            return "OFF 研读教材开关关着"
        if s.get("state") == STATE_THINKING:
            return "THINKING %s 进度 %d/%d 段" % (
                s.get("status") or "在读教材…", s.get("done") or 0, s.get("total") or 0)
        if s.get("state") == STATE_ERROR:
            return "ERR %s" % (s.get("error") or "研读失败")
        if s.get("pending_docs"):
            return ("OK 待读 %d 份, 已读 %d/%d 段 (点「研读教材」继续)"
                    % (s.get("pending_docs") or 0, s.get("done") or 0, s.get("total") or 0))
        if s.get("total"):
            return "DONE 教材已读完 (%d 段)" % (s.get("total") or 0)
        return "EMPTY 学习文件夹里没有待读的成文教材"
    def learn_snapshot(self) -> dict:
        with self._lock:
            out = {"state": self.learn_state, "status": self.learn_status,
                   "error": self.learn_error, "rev": self.learn_rev,
                   "at": self.learn_at,
                   "pending": max(0, len(self.messages) - self._learn_seen),
                   "machine": self._prof_machine}
        out["due"] = bool(self.learn_due())
        return out

    def clear(self, archive: bool = True) -> str:
        """忘掉全部对话。默认先把 TXT 备份成 .备份-时间.txt, 返回备份文件名。"""
        backup = ""
        if self.log_usable() and archive:
            try:
                dst = chatlog.archive_and_reset(self.log_path, self.name)
                if dst:
                    backup = str(dst.name)
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            self.messages = []
            self.state = STATE_IDLE
            self.status = ""
            self.last_error = ""
            self._learn_seen = 0
            self.rev += 1
        self._log_seen = chatlog.stat(self.log_path) if self.log_usable() else (0, 0)
        self._log_pending = None
        self.save_history()
        return backup

    # ------------------------------------------------------------ 模型
    def list_models(self, force: bool = False) -> list:
        """[(name, display)], 带 60 秒缓存; 拉不到就用兜底列表。"""
        names, stamp = self._models_cache
        if not force and names and (time.time() - stamp) < 60:
            return names
        try:
            js = http_json(self.base + MODELS_PATH, None, timeout=4.0,
                           headers=self.headers)
            found = extract_models(js)
        except Exception:  # noqa: BLE001 - 代理没起是常态, 不打断对话
            found = []
        out = found or [(m, m) for m in FALLBACK_MODELS]
        self._models_cache = (out, time.time())
        return out

    def resolve_model(self) -> str:
        """没显式指定模型就用代理给的第一个(按 priority 排过序)。"""
        if self.model:
            return self.model
        try:
            names = self.list_models()
            if names:
                return names[0][0]
        except Exception:  # noqa: BLE001
            pass
        return FALLBACK_MODELS[0]

    def cycle_model(self) -> str:
        """菜单里点一下换一个模型, 返回新的模型名。"""
        names = [n for n, _d in self.list_models(force=True)]
        if not names:
            names = list(FALLBACK_MODELS)
        cur = self.model or self.resolve_model()
        try:
            nxt = names[(names.index(cur) + 1) % len(names)]
        except ValueError:
            nxt = names[0]
        self.model = nxt
        return nxt

    def model_label(self) -> str:
        if self.model:
            return self.model
        try:
            return self.resolve_model()
        except Exception:  # noqa: BLE001
            return "自动"

    def _emit_refusal(self, msg: str) -> None:
        """RXH@2026: 拒绝话术走正常发布通道(气泡/对话窗看得到), 但绝不发出网络请求。

        只进内存 messages 和 _refusals, 不写 TXT 对话日志、不进 snapshot 的
        训练素材 —— 免得把这些句子当成"你们聊过的话"或"他教过我的事"。
        """
        text = tidy(msg or sec_refusal_text(), 420)
        try:
            with self._lock:
                if not hasattr(self, "_refusals"):
                    self._refusals = []
                self._refusals.append({"role": "assistant", "content": text,
                                       "ts": time.time(), "refused": True})
                self._refusals = self._refusals[-8:]
                self.pro_text = text
                self.pro_state = STATE_IDLE
                self.pro_status = ""
                self.pro_error = ""
                self.pro_active = False
                self.pro_rev += 1
                self.pro_at = time.time()
        except Exception:                           # noqa: BLE001
            pass
        try:
            if self.on_done:
                self.on_done(dict(self.snapshot()))
        except Exception:                           # noqa: BLE001
            pass

    # ------------------------------------------------------------ 提问
    def ask(self, text: str) -> bool:
        """发起一次提问。已在思考中则拒绝, 返回 False。"""
        text = (text or "").strip()
        if not text:
            return False
        # RXH@2026 安全铁闸: 密钥/密码/凭据类请求一律不发出去 —— 命中就地拒绝。
        # 不建线程、不碰网络、不进对话历史、不进学习素材; 写死, 面板里没有开关能关。
        try:
            _ok, _msg = _guard_text(text)
        except Exception:                           # noqa: BLE001
            _ok, _msg = False, sec_refusal_text()
        if not _ok:
            with self._lock:
                self.messages.append({"role": "user", "content": text,
                                      "ts": time.time()})
                self.messages = self.messages[-chatlog.RAM_LIMIT:]
                self.state = STATE_ERROR
                self.status = "这个我不做"
                self.last_error = "安全铁闸: 涉及密钥/凭据的请求不予执行"
                self.rev += 1
            self._emit_refusal(_msg or sec_refusal_text())
            return True
        if not self.enabled:
            return False            # settings 里 chat_enabled=false -> 退回纯用量桌宠
        with self._lock:
            if self.state == STATE_THINKING:
                return False
            self.messages.append({"role": "user", "content": text, "ts": time.time()})
            self.messages = self.messages[-chatlog.RAM_LIMIT:]
            self.state = STATE_THINKING
            self.status = "思考中…"
            self.last_error = ""
            self.rev += 1
        # 问出去的话先抄进 TXT —— 后面代理挂了、回复失败, 也不能让这句话凭空消失
        self.write_log("user", text)
        threading.Thread(target=self._run, args=(text,), daemon=True).start()
        return True

    # --------------------------------------------------------- 主动搭话
    def _pro_plans(self, topic) -> list:
        """搭话那一趟的参数, 口径全在条子上(见模块级 pro_plans)。

        传一串导向语也行(v14 的自检就这么调), 那种情况按默认口径走:
        带 system、带对话窗口、温度 0.95、两发兜底。
        bare=True 的条子不占对话窗口 —— 免得把"她自言自语"记成"你们说过话"。
        """
        if isinstance(topic, str):
            topic = {"guide": topic}
        topic = topic or {}
        window = [] if topic.get("bare") else self._window()
        # 条子自己带了 system(戳一戳那种)就不必再拼一遍: 那一趟要读记忆库和学习
        # 档案, 拼完整个丢掉 —— 白碰两次磁盘。没带才用 Chat 这一份(含长期记忆/心情)。
        sys_txt = str(topic.get("system") or "")
        return pro_plans(topic, system=sys_txt or self.system_text(), window=window,
                         max_tokens=self.pro_tokens, thinking=self.thinking,
                         reasoning=self.reasoning)

    def proactive(self, topic: dict) -> bool:
        """她想搭话了 —— 全项目只有这一张嘴会替她开口说话。

        topic 是一张"条子"(dict): 平时由 proactive.py 备好(kind/material/guide/fallback),
        戳一戳那种由 pokeai.poke_topic 备好。条子上的四个开关决定这一趟的口径:

          allow=True    不吃 chat_enabled / proactive_enabled 这两个总开关;
          bare=True     不占对话状态机、不带对话窗口(他戳完立刻提问不会被告知在忙);
          record=False  不 append 进 messages、不抄进对话日志、不计入搭话次数;
          tight=True    落地时收成"一句话"(见 one_sentence), 而不是 tidy 过的一段。

        和 ask() 的区别不变: 那句"内心提示"不是用户说的话, 绝不能落进记忆 TXT;
        只有她最终说出口的那一句才进 messages 并抄进日志(那是 record=True 那一路)。
        """
        topic = topic or {}
        guide = str(topic.get("guide") or "").strip()
        if not guide:
            return False
        # allow=True 的条子(戳一戳)不吃那两个总开关: 他伸手戳一下她总得应一声,
        # 不然 chat_enabled=false 就把"戳一戳"这个动作变成哑巴了。
        if not (topic.get("allow") or (self.enabled and self.pro_on)):
            return False
        hold = not topic.get("bare")        # 这一趟要不要占用对话状态机
        if self.pro_active or (hold and self.state == STATE_THINKING):
            return False                    # 他正在问 / 她正在想: 不插队
        try:    # system_text() 会再抢 self._lock, 所以必须在拿锁之前把 payload 备好
            plans = self._pro_plans(topic)
        except Exception as exc:  # noqa: BLE001
            self.pro_state = STATE_ERROR
            self.pro_error = repr(exc)[:120]
            self.pro_rev += 1
            return False
        with self._lock:
            if self.pro_active or (hold and self.state == STATE_THINKING):
                return False
            self.pro_active = True
            self.pro_state = STATE_THINKING
            self.pro_status = "在想怎么开口"
            self.pro_error = ""
            self.pro_kind = str(topic.get("kind") or "")
            self.pro_rev += 1
            if hold:
                # 搭话和问答共用一个状态机: 期间他提问会被告知在忙。
                # bare 的条子不占 —— 戳一下只是她自言自语, 不该把他的提问挡在门外。
                self.state = STATE_THINKING
                self.status = "看到点事, 想了想怎么说"
        threading.Thread(target=self._pro_run, args=(plans, topic), daemon=True).start()
        return True

    def _pro_run(self, plans: list, topic: dict) -> None:
        topic = topic or {}
        hold = not topic.get("bare")                # 落地时要不要归还对话状态机
        record = bool(topic.get("record", True))    # 要不要进 messages/对话日志/次数
        limit = int(topic.get("max_chars") or self.pro_max_chars)
        timeout = float(topic.get("timeout") or self.pro_timeout)
        reply, usage, errors = "", {}, []
        try:
            model = self.resolve_model()
        except Exception:  # noqa: BLE001
            model = self.model or ""
        for plan in plans:
            txt, why, u, fin = self._attempt(dict(plan, model=model), timeout=timeout)
            if txt:
                if fin == "length" and len(txt) < 8:
                    errors.append("正文被思考截断了")
                    continue
                reply, usage = txt, u
                break
            if why:
                errors.append(why)
                if "连不上" in why:
                    break                   # 代理没起, 再试只是干等
        why = errors[0] if errors else "模型没给话"
        logged = ""
        with self._lock:
            self.pro_active = False
            self.pro_usage = usage or {}
            self.pro_at = time.time()
            if hold:
                self.state = STATE_IDLE
                self.status = ""
            self.pro_rev += 1
            if reply:
                # tight 的条子(戳一戳)只要一句: 气泡只装得下一句, 长了会把画布撑大、
                # 把她推得挪位。其余一路沿用老口径(tidy 到 pro_max_chars)。
                text = (one_sentence(reply, limit) if topic.get("tight")
                        else tidy(reply, limit))
                self.pro_text = text
                self.pro_state = STATE_IDLE
                self.pro_status = ""
                self.pro_error = ""
                if record:
                    self.messages.append({"role": "assistant", "content": text,
                                          "ts": time.time(), "proactive": True})
                    self.messages = self.messages[-chatlog.RAM_LIMIT:]
                    logged = text
                    self.pro_told += 1
            else:
                # 搭话失败不去动 self.last_error: 那是"他问的问题"的错误栏
                self.pro_state = STATE_ERROR
                self.pro_status = "没说出来"
                self.pro_error = why
        if logged:
            self.write_log("assistant", logged)
            self.provenance("assistant", logged)
        if record:
            # 不记的那一路连 chat_history.json 都不碰: 那句自言自语不该进你们的对话史
            self.save_history()
        if logged:
            self.maybe_auto_learn()

    def proactive_snapshot(self) -> dict:
        with self._lock:
            return {"state": self.pro_state, "status": self.pro_status,
                    "error": self.pro_error, "rev": self.pro_rev, "at": self.pro_at,
                    "kind": self.pro_kind, "text": self.pro_text,
                    "active": self.pro_active, "usage": dict(self.pro_usage or {}),
                    "told": self.pro_told}

    def proactive_status_line(self) -> str:
        s = self.proactive_snapshot()
        if s.get("active") or s.get("state") == STATE_THINKING:
            return "THINKING kind=%s" % (s.get("kind") or "-")
        if s.get("state") == STATE_ERROR:
            return "ERR rev=%d %s" % (int(s.get("rev") or 0), s.get("error") or "")
        return ("IDLE rev=%d told=%d at=%s last=%s" % (
            int(s.get("rev") or 0), int(s.get("told") or 0),
            time.strftime("%H:%M:%S", time.localtime(s.get("at") or 0.0)),
            (s.get("text") or "")[:18].replace("\n", " ")))

    def _window(self) -> list:
        with self._lock:
            tail = self.messages[-(self.turns * 2):]
        return [{"role": m["role"], "content": m["content"]} for m in tail]

    def _plans(self, extra: str = "") -> list:
        """日常问答那一趟的请求参数; "先发带扩展字段的、再发裸的"这套两发口径
        以前在 _plans / _pro_plans / pokeai.plans 里各写了一遍, 现在只在 two_shots() 里。
        """
        base = {
            "messages": [{"role": "system", "content": self.system_text(extra)}]
                         + self._window(),
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": False,
        }
        return two_shots(base, self.thinking, self.reasoning)

    def _attempt(self, payload: dict, timeout: float | None = None) -> tuple:
        """发一次请求, 把各种异常统一压成(正文, 错误说明, usage, finish_reason)。"""
        blocked = self.gate_block()
        if blocked:
            return "", blocked, {}, ""
        return send_once(payload, self.base, self.headers, timeout or self.timeout)

    def _run(self, user_text: str) -> None:
        # RXH@2026 安全铁闸(第二层兜底): _run 不只有 ask() 这一个入口(重发、
        # IPC 转提问、自检打桩都可能直接捅进来)。进门先再过一遍闸 ——
        # 命中就地收工, 翻文件/搜网页/发请求统统不发生。
        try:
            _rok, _rmsg = _guard_text(user_text)
        except Exception:                           # noqa: BLE001
            _rok, _rmsg = False, sec_refusal_text()
        if not _rok:
            self._emit_refusal(_rmsg or sec_refusal_text())
            return
        reply, usage, errors = "", {}, []
        # 只读眼睛: 他问的是文件, 她先去看一眼再答(在后台线程里, 不卡消息循环)
        ctx = self.file_block(user_text)
        if ctx:
            with self._lock:
                if self.state == STATE_THINKING:
                    self.status = "翻翻你的文件…"
                    self.rev += 1
        mem = self.recall_block(user_text)
        if mem:
            ctx = (ctx + "\n\n" + mem).strip()
        # RXH@2026 v20: 联网两条腿 —— 百炼/DashScope 走模型原生搜索, 其余路由退回抓取
        web_sources = []
        native, _nq = self._native_web(user_text)
        if native:
            ctx = (ctx + "\n\n" + native).strip()
        else:
            # RXH@2026 v19: 联网查询 —— 「帮我查查」话术先搜后答; 搜到的只进本轮 extra
            web = self.web_block(user_text)
            if web:
                ctx = (ctx + "\n\n" + web).strip()
                try:  # RXH@2026 v20: 记下本轮来源, 只进 snapshot, 绝不进训练数据
                    web_sources = websearch.last_sources() if websearch else []
                except Exception:  # noqa: BLE001
                    web_sources = []
        plans = self._plans(ctx)
        if native:  # RXH@2026 v20: 两发 plan 都带上; provider 不认这字段也只是普通回答
            plans = [dict(p, enable_search=True) for p in plans]
        model = self.resolve_model()
        for i, plan in enumerate(plans):
            txt, why, u, fin = self._attempt(dict(plan, model=model))
            if txt:
                # 思考把额度烧光导致正文只剩一个字 -> 换下一组参数再打一次
                if fin == "length" and len(txt) < 12 and i + 1 < len(plans):
                    errors.append("正文被截断了(思考占满了 max_tokens)")
                    continue
                reply, usage = txt, u
                break
            if why:
                errors.append(why)
            if "连不上" in why:
                break                       # 代理根本没起, 再试一次也只是干等
        why = errors[0] if errors else "未知错误"

        logged = ""
        with self._lock:
            if reply:
                item = {"role": "assistant", "content": tidy(reply), "ts": time.time()}
                self.messages.append(item)
                self.messages = self.messages[-chatlog.RAM_LIMIT:]
                logged = item["content"]
                self.state = STATE_IDLE
                self.status = ""
                self.last_error = ""
                self.last_usage = usage or {}
                self._web_sources = web_sources  # RXH@2026 v20: 本轮联网来源: 由 petevents.py 经 websearch.format_sources 渲染到对话卡片末尾(开关 web_show_sources, 默认 True)
            else:
                self.state = STATE_ERROR
                self.status = "刚才没接上话"
                self.last_error = why
            self.rev += 1
        if logged:
            self.write_log("assistant", logged)
        self.save_history()
        # 聊完顺手看看该不该更新学习档案（仍在后台线程里, 不碰主线程）。
        self.maybe_auto_learn()

    # ------------------------------------------------------------ 快照
    def snapshot(self) -> dict:
        """给渲染线程读的一份只读拷贝, 不做深拷贝以省 CPU。"""
        with self._lock:
            tail = self.messages[-(self.show_turns * 2):]
            return {
                "rev": self.rev,
                "state": self.state,
                "status": self.status,
                "error": self.last_error,
                "rows": [(m["role"], m["content"], m["ts"]) for m in tail],
                "count": len(self.messages),
                "usage": dict(self.last_usage or {}),
                # RXH@2026 v20: 本轮联网查到的来源条目(仅数据管道, UI 后续再接)
                "web_sources": list(getattr(self, "_web_sources", []) or []),
            }

    def is_busy(self) -> bool:
        with self._lock:
            return self.state == STATE_THINKING


def _brief_body(body: str) -> str:
    """把代理吐的错误 JSON 压成一行, 顺便掐掉可能混进来的敏感串。"""
    s = re.sub(r"\s+", " ", body).strip()
    try:
        js = json.loads(s)
        e = js.get("error") if isinstance(js, dict) else None
        if isinstance(e, dict):
            s = str(e.get("message") or e.get("code") or s)
        elif isinstance(e, str):
            s = e
    except ValueError:
        pass
    s = re.sub(r"(sk-|Bearer\s+)[A-Za-z0-9_\-]{6,}", r"\1***", s)
    return s[:160]
