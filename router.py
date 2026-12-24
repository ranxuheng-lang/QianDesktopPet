# -*- coding: utf-8 -*-
# RXH@2026
"""路由与模式(v17) —— 她只**看** CC Switch 现在连着谁, 永远不改它。

需求书 §1~§3 的落地口径:

  * 日常对话走公用 AI, 学习走 U 盘本地模型 —— 两边的切换**由用户在 CC Switch
    里手动做**, 桌宠不写 CC Switch 的库(那是用户的账单和路由, 越界了),
    它只做三件事: 认出现在的 provider 是谁 / 探一条路由通不通 / 该拦的时候拦住。
  * "U 盘里只有模型" —— 桌宠既不启动推理服务, 也不认盘符和目录结构。
    要问本地通不通, 它问的是 **CC Switch 里那条路由**(provider 的 base_url),
    不是"F 盘在不在"。U 盘拔了, 那条 base_url 自然探不通, 提示语照实说。
  * 三种模式:
      daily 日常   —— 路由该指向公用 AI; 公用 AI 是唯一出口
      study 学习   —— 默认允许走公用 AI(study_allow_public, RXH@2026 起的实时学习),
                     素材范围闸门在 learn/study 模块; 关掉它则回到 v17 的本地专属口径
      temp  临时   —— 用户点名让公用 AI 处理一条数据, 用完立刻回到原模式

三种模式的"该指向谁"用配置里的 provider 名字比对(local_provider_name /
public_provider_names), 比 CC Switch 的 id/uuid 稳定, 用户改名字面板里跟着改就行。

所有对 cc-switch.db 的访问一律 mode=ro, 探测用 GET /v1/models, 超时即失败。

RXH@2026: 学习模式放行公用路由(配合范围闸门), 本地路由仍是首选。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

MODE_DAILY = "daily"
MODE_STUDY = "study"
MODE_TEMP = "temp"

MODE_CN = {MODE_DAILY: "日常", MODE_STUDY: "学习", MODE_TEMP: "临时处理"}
KIND_CN = {"public": "公用 AI", "local": "本地(U盘)", "unknown": "没认出来"}

_BASE_RE = re.compile(r'base_url\s*=\s*"([^"]+)"')
_CACHE = {}                     # (缓存 key) -> (时间戳, 结果)
_CACHE_TTL = 5.0                # 这么新以内: 直接用
_CACHE_SWR = 120.0              # 过了 TTL 但没超过这么久: 旧值先顶着, 后台补探一次
_REFRESHING = set()             # 同一个 key 只许一根线在补, 别排着队一起探
_REFRESH_LOCK = threading.Lock()
DEFAULT_LOCAL = "local-model"
DEFAULT_PUBLIC = ["Bailian", "OpenAI Official"]


# ------------------------------------------------------------------ 小工具
def _int_cfg(cfg, key, default, lo, hi):
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return max(lo, min(hi, default))
    return max(lo, min(hi, v))


def _list_cfg(cfg, key, default):
    """名单类配置: 字符串按逗号/分号/顿号/空白拆, 空 = 用默认值。统一小写比对。

    和 quota.list_cfg 口径**不同**: 那边「配成空串」= 一个都不带, 这边算没配 -> 回默认 —— 勿合并。
    """
    raw = (cfg or {}).get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = default
    if isinstance(raw, str):
        raw = re.split(r"[,;、\s]+", raw)
    out = [str(x).strip().casefold() for x in (raw or []) if str(x).strip()]
    return out or [str(x).strip().casefold() for x in (default or [])]


def db_path(cfg, app_dir=None):
    raw = str((cfg or {}).get("db_path") or "").strip()
    if not raw:
        raw = str(Path.home() / ".cc-switch" / "cc-switch.db")
    return Path(raw)


def _norm_url(u: str) -> str:
    u = str(u or "").strip().rstrip("/")
    if not u:
        return ""
    if not u.lower().startswith(("http://", "https://")):
        u = "http://" + u
    for tail in ("/chat/completions", "/v1/chat/completions", "/models", "/v1/models", "/v1"):
        if u.lower().endswith(tail):
            u = u[: -len(tail)].rstrip("/")
            break
    return u


# ------------------------------------------------------------- CC Switch 库
def providers(cfg, app_dir=None, app_type: str = "codex") -> tuple:
    """只读地列出 CC Switch 里某一家的 provider。返回 (清单, 错误说明)。

    清单每项 = {id, name, current, base_url, model, kind}。kind 按配置里
    两个名字表判定 public / local / unknown。库打不开(没装/被锁)只回错误串,
    绝不抛出去。
    """
    p = db_path(cfg, app_dir)
    if not p.exists():
        return [], ("找不到 CC Switch 数据库: %s" % p)
    uri = "file:" + str(p).replace("\\", "/") + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error as exc:
        return [], ("打不开 CC Switch 数据库: %s" % exc)
    local = str((cfg or {}).get("local_provider_name") or DEFAULT_LOCAL).strip().casefold()
    public = set(_list_cfg(cfg, "public_provider_names", DEFAULT_PUBLIC))
    out = []
    try:
        conn.execute("pragma busy_timeout=1500")
        rows = list(conn.execute(
            "select id, name, is_current, settings_config from providers where app_type = ?",
            (app_type,)))
    except sqlite3.Error as exc:
        conn.close()
        return [], ("读 providers 表失败: %s" % exc)
    conn.close()
    for pid, name, cur, conf in rows:
        base, model = "", ""
        try:
            js = json.loads(conf or "{}")
            toml = str(js.get("config") or "")
            m = _BASE_RE.search(toml)
            base = _norm_url(m.group(1)) if m else ""
            mm = re.search(r'^\s*model\s*=\s*"([^"]+)"', toml, re.M)
            model = mm.group(1) if mm else ""
        except (ValueError, TypeError):
            pass
        low = str(name or "").strip().casefold()
        kind = "unknown"
        if local and low == local:
            kind = "local"
        elif low in public:
            kind = "public"
        out.append({"id": str(pid), "name": str(name or ""), "current": bool(cur),
                    "base_url": base, "model": model, "kind": kind})
    return out, ""


def current_provider(cfg, plist=None) -> dict:
    plist = plist if plist is not None else providers(cfg)[0]
    for it in plist:
        if it.get("current"):
            return it
    return {}


# --------------------------------------------- RXH@2026 v21: 只读路由变更侦测
def _stamp_db_path(cfg, app_dir):
    """RXH@2026 v21: 在 app_dir 语境里找 CC Switch 库 -> Path / None(找不到也不建)。

    顺序: cfg["db_path"](调用方显式指定, 但仍须真存在) -> <app_dir>/.cc-switch/cc-switch.db
    -> <app_dir>/cc-switch.db。全程只做 exists() 判断, 绝不创建文件/目录, 也**绝不回落**
    Path.home() 那个默认库 —— 回落只允许发生在 app_dir 缺省的时候。
    """
    try:
        raw = str((cfg or {}).get("db_path") or "").strip() if isinstance(cfg, dict) else ""
    except Exception:                        # noqa: BLE001 - cfg 是垃圾就当没配 db_path
        raw = ""
    if raw:
        try:
            p = Path(raw)
            return p if p.exists() else None
        except Exception:                    # noqa: BLE001 - 非法路径串: 视为找不到
            return None
    try:
        base = Path(str(app_dir))
    except Exception:                        # noqa: BLE001
        return None
    for cand in (base / ".cc-switch" / "cc-switch.db", base / "cc-switch.db"):
        try:
            if cand.exists():                # RXH@2026 v21: 只探测, 不 mkdir, 不 open
                return cand
        except Exception:                    # noqa: BLE001 - 路径炸了也只算"不在"
            continue
    return None


def active_stamp(cfg, mode=None, app_dir=None) -> tuple:
    """当前生效路由的身份指纹 -> (标识, 中文标签, base_url_norm); 任何异常一律回 ()。

    纯只读、零副作用: 只复用 providers() / current_provider()(库仍以 mode=ro 打开),
    不进 _CACHE、不起后台补探线、不探活、不建缓存文件、不写任何盘 —— 桌宠照旧"只看不动",
    切路由永远是用户在 CC Switch 里自己做的事, 本模块连碰都不碰。
    标识优先取 provider 的 id(用户改名不影响侦测), id 空才退 name; 标签给人看,
    名字空了退 KIND_CN; base_url 走 _norm_url 归一化。mode 仅为与 status()/gate() 调用点同形,
    指纹和模式无关(现在指向谁就是谁)。
    app_dir 契约(RXH@2026 v21 修正): 调用方**显式**给了 app_dir, 库就只在该语境里找
    (cfg.db_path -> app_dir/.cc-switch/ -> app_dir/), 一个都不存在 -> 直接回 ();
    绝不悄悄回落到 ~/.cc-switch 的默认库 —— 否则"不存在的临时目录"会被读成"真机当前路由"。
    app_dir 省略时(生产调用即如此, 见 pet.pump_route_watch)语义照旧走 db_path() 的默认。
    """
    try:
        eff = cfg
        if app_dir is not None and str(app_dir).strip():
            p = _stamp_db_path(cfg, app_dir)   # RXH@2026 v21: 严格语境, 解析不到就 ()
            if p is None:
                return ()
            eff = dict(cfg) if isinstance(cfg, dict) else {}
            eff["db_path"] = str(p)
        plist, _err = providers(eff, app_dir)
        cur = current_provider(eff, plist)          # 把清单递进去, 免得它再读一遍库
        if not cur:
            return ()
        ident = str(cur.get("id") or "").strip()
        if ident in ("", "None"):                   # RXH@2026 v21: id 缺失/NULL 退名字
            ident = str(cur.get("name") or "").strip()
        if not ident:
            return ()
        label = str(cur.get("name") or "").strip() or \
            KIND_CN.get(str(cur.get("kind") or "unknown"), "没认出来")
        return (ident, label, _norm_url(cur.get("base_url", "")))
    except Exception:                        # noqa: BLE001 - 侦测助手不许把调用方带下水
        return ()


def watch_diff(prev, cur) -> str | None:
    """比两次 active_stamp() 的指纹 -> 变化提示语 / None。纯比较, 零 IO, 绝不抛。

    prev 为空(还没基线) 或 cur 为空(这一轮没读到路由) -> None, 不瞎报;
    两边标识相同 -> None; 不同 -> "换路由啦: 现在是 X"(标签超长就截, 整句尽量短)。
    """
    try:
        if not prev or not cur:
            return None
        if len(prev) < 1 or len(cur) < 1 or not prev[0] or not cur[0]:
            return None
        if str(prev[0]) == str(cur[0]):
            return None
        label = str(cur[1]).strip() if len(cur) > 1 and cur[1] else "另一个路由"
        if len(label) > 12:                  # RXH@2026 v21: 气泡里要说短句, 长名字截断
            label = label[:11] + "…"
        return "换路由啦: 现在是 %s" % label
    except Exception:                        # noqa: BLE001 - 话拼不出来就当没变化
        return None


# ------------------------------------------------------------------ 探活
def probe(base_url: str, timeout: float = 3.0, headers=None) -> tuple:
    """GET <base>/v1/models —— 通则 (True, 模型名/一句说明), 不通则 (False, 理由)。"""
    u = _norm_url(base_url)
    if not u:
        return False, "路由地址是空的"
    try:
        req = urllib.request.Request(u + "/v1/models")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "QianPet/1.0 (route-probe)")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        return False, "HTTP %s" % exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, "连不上(%s)" % (getattr(exc, "reason", None) or exc.__class__.__name__)
    except Exception as exc:                       # noqa: BLE001 - 探活不许闹出异常
        return False, repr(exc)[:80]
    names = []
    try:
        js = json.loads(raw.decode("utf-8", "replace"))
        items = js.get("models") or js.get("data") or []
        for m in items:
            if isinstance(m, dict):
                names.append(str(m.get("slug") or m.get("id") or m.get("name") or ""))
            elif isinstance(m, str):
                names.append(m)
    except (ValueError, TypeError):
        pass
    names = [n for n in names if n]
    return True, (names[0] if names else "通了(没报模型名)")


def _refresh_later(key, fn) -> bool:
    """另起一根后台线把这一项补上; 同一项只允许一个在补。补不上就算了, 下轮再来。"""
    with _REFRESH_LOCK:
        if key in _REFRESHING:
            return False
        _REFRESHING.add(key)

    def work():
        try:
            _CACHE[key] = (time.time(), fn())
        except Exception:                       # noqa: BLE001 - 后台线不许闹出事
            pass
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=work, name="qian-route-probe", daemon=True).start()
    return True


def _cached(key, fn, force: bool = False):
    """读缓存: 新鲜的直接用; 过得很旧才当场算; 中间这段先给旧值, 顺手后台补探。

    探活在这台机器上一次要 2 秒上下(端口没人听, Windows 要磨满这么久才回"积极拒绝")。
    主线程要是就地等满这两秒, 桌宠就僵住, IPC 客户端也超时收不到答 —— 所以旧值先顶着,
    真探活交给后台线; 只有 force(面板上点了"重新探活")才当场重探一次。
    """
    now = time.time()
    if not force:
        hit = _CACHE.get(key)
        if hit:
            age = now - hit[0]
            if age < _CACHE_TTL:
                return hit[1]
            if age < _CACHE_SWR:
                # 还在"旧值顶得住"的窗口里: 一律先给旧值。补探的线有就复用, 没有就起一根,
                # 千万别因为"已经有人在补"就退化成当场自己探 —— 那又把主线程冻住 2 秒。
                _refresh_later(key, fn)
                return hit[1]
    val = fn()
    _CACHE[key] = (now, val)
    return val


# ---------------------------------------------------------------- 路由状态
def status(cfg, mode: str = MODE_DAILY, force: bool = False) -> dict:
    """一眼看懂现在的路由: 当前 provider / 该是谁 / 探测结果 / 缺什么。"""
    cfg = cfg or {}
    key = ("status", mode, str(cfg.get("db_path")),
           str(cfg.get("local_provider_name")),
           # RXH@2026: 放行开关进了缓存 key —— 面板上翻一下下一轮就生效, 不用干等缓存过期
           str(cfg.get("study_allow_public")),
           str(cfg.get("public_provider_names")))
    if force:                                # 用户点名要新鲜: 外层/供应商表/探活一起作废
        _CACHE.pop(key, None)
        _CACHE.pop(("providers", str((cfg or {}).get("db_path"))), None)

    def build():
        timeout = float(_int_cfg(cfg, "route_probe_timeout_sec", 3, 1, 20))
        plist, err = _cached(("providers", str((cfg or {}).get("db_path"))),
                             lambda: providers(cfg), force=force)
        cur = current_provider(cfg, plist)
        local = next((it for it in plist if it["kind"] == "local"), None)
        pub = next((it for it in plist if it["kind"] == "public"), None)
        out = {"mode": mode, "providers": plist, "current": cur,
               "db_error": err, "current_kind": cur.get("kind", "unknown"),
               "local_name": (local or {}).get("name", ""),
               # RXH@2026: 学习是否允许公用路由, 一并抄进状态里给 gate/want_route/describe 用
               "study_allow_public": bool((cfg or {}).get("study_allow_public", True)),
               "local_ok": False, "local_detail": "",
               "public_name": (pub or {}).get("name", ""),
               "public_ok": False, "public_detail": "",
               "checks": []}
        if local:
            ok, detail = _cached(("probe", local.get("base_url", "")),
                                 lambda: probe(local.get("base_url", ""), timeout),
                                 force=force)
            out["local_ok"], out["local_detail"] = ok, detail
            out["checks"].append("本地供应商 %s: %s" % (
                local.get("name") or "?", detail if ok else "不通 —— " + detail))
        else:
            out["checks"].append("CC Switch 里没找到名为「%s」的本地供应商"
                                 % str(cfg.get("local_provider_name") or ""))
        if pub:
            out["public_ok"], out["public_detail"] = True, "按当前路由走"
        return out

    st = _cached(key, build)
    st = dict(st)
    st["providers"] = list(st.get("providers") or [])
    return st


def want_route(st: dict, mode: str) -> tuple:
    """这一模式该指向谁 -> (期望的 kind, 该在 CC Switch 里点谁的名字, 一句话理由)。"""
    if mode == MODE_STUDY:
        if st.get("study_allow_public"):     # RXH@2026: 本地仍是首选, 公用不再是禁区
            return "local", st.get("local_name") or "(配置里的本地供应商名)", \
                "优先 U 盘本地模型; 实时学习已允许公用 AI(素材只认对话+学习文件夹)"
        return "local", st.get("local_name") or "(配置里的本地供应商名)", \
            "学习全程只用 U 盘上的本地模型, 公用 AI 必须断开"
    if mode == MODE_TEMP:
        return "public", st.get("public_name") or "公用 AI 供应商", \
            "临时处理就是要把这一条发给公用 AI"
    return "public", st.get("public_name") or "公用 AI 供应商", \
        "日常对话由公用 AI 承担"


def gate(cfg, mode: str = MODE_DAILY, force: bool = False) -> tuple:
    """请求前的闸门。返回 (可以发吗, 不可以的理由/提示)。

    study 模式(RXH@2026): 默认**放行**公用 AI —— 路由指着本地就走本地(仍要探活通过),
               指着公用 AI 也照常学, 素材范围由 learn/study 的闸门收成「对话内容 +
               学习文件夹」; study_allow_public 关掉则退回 v17 的严格口径(下面那段)。
    daily/temp : 需要公用可用; 若当前 provider 是本地那家(用户忘了切回来),
               提示他切回去而不是硬拦(日常对话不能因为路由卡住就哑掉)。
    """
    if not bool((cfg or {}).get("route_gate_enabled", True)):
        return True, ""
    st = status(cfg, mode, force=force)
    if st.get("db_error"):
        # RXH@2026: 学习放行公用路由时读不到库也不拦, 提示语照旧带回去
        return ((mode != MODE_STUDY) or bool((cfg or {}).get("study_allow_public", True))), \
            ("读不到 CC Switch 的供应商表: %s" % st["db_error"])
    expect, target, why_want = want_route(st, mode)
    kind = st.get("current_kind", "unknown")
    if mode == MODE_STUDY:
        if st.get("study_allow_public"):
            # RXH@2026: 学习放行公用路由 —— 拦人的活儿交给 learn/study 的范围闸门
            if kind == "local":
                # 本地路由: 仍要探活, 不通就说清楚(别拿死路由当本地用)
                if not st.get("local_ok"):
                    return False, ("路由指着本地模型「%s」但探活不通: %s —— 要么修好U盘那一路, "
                                   "要么在 CC Switch 里切到公用 AI"
                                   % (st.get("local_name") or "?",
                                      st.get("local_detail") or "没这条路由"))
                return True, ""
            if kind == "public":
                return True, ("学习走公用 AI(RXH@2026 实时学习): 素材范围已限定对话+学习文件夹")
            return True, ("认不出当前路由是谁(%s), 按放行走; 学习素材只取对话+学习文件夹"
                          % (st.get("current", {}).get("name") or "?"))
        # study_allow_public 关掉 -> 回到 v17 严格本地口径(原逻辑原样保留)
        if kind != "local":
            return False, ("学习得先在 CC Switch 里把路由切到「%s」(%s)。现在指向的是「%s」。"
                           % (st.get("local_name") or "?", why_want,
                              st.get("current", {}).get("name") or "?"))
        if not st.get("local_ok"):
            return False, ("本地路由探活不通: %s —— 请检查U盘连接与 CC Switch 配置。"
                           % (st.get("local_detail") or "没这条路由"))
        return True, ""
    # daily / temp: 公用可达就行
    if kind == "local":
        return True, ("现在路由还指着本地模型「%s」, 建议切回公用 AI「%s」"
                      % (st.get("current", {}).get("name") or "?",
                         st.get("public_name") or "公用 AI 供应商"))
    return True, ""


def line(cfg, mode: str = MODE_DAILY) -> str:
    """给 IPC / 气泡用的一行状态。"""
    st = status(cfg, mode)
    if st.get("db_error"):
        return "ROUTE db=missing %s" % st["db_error"]
    cur = st.get("current") or {}
    return ("mode=%s current=%s kind=%s local=%s(%s) public=%s"
            % (MODE_CN.get(mode, mode), cur.get("name") or "?",
               KIND_CN.get(cur.get("kind", "unknown"), "未知"),
               "ok" if st.get("local_ok") else "down",
               st.get("local_detail") or "",
               st.get("public_name") or "?"))


def describe(cfg, mode: str = MODE_DAILY) -> str:
    """给人看的多行说明(面板/命令行里读)。"""
    st = status(cfg, mode)
    expect, target, _why = want_route(st, mode)
    rows = ["模式: %s(该指向 %s)" % (MODE_CN.get(mode, mode), KIND_CN.get(expect, expect))]
    cur = st.get("current") or {}
    rows.append("CC Switch 当前: %s [%s]" % (cur.get("name") or "?",
                                             KIND_CN.get(cur.get("kind", "unknown"), "未知")))
    if st.get("db_error"):
        rows.append("数据库: " + st["db_error"])
    rows.append("本地供应商: %s -> %s" % (st.get("local_name") or "(没配)",
                                          st.get("local_detail") or "未探活"))
    rows.append("公用 AI: %s" % (st.get("public_name") or "(没认出来)"))
    # RXH@2026: 学习 + 公用路由时交代一句 —— 真正拦杂料的是范围闸门
    if mode == MODE_STUDY and st.get("study_allow_public") and cur.get("kind") == "public":
        rows.append("实时学习走公用路由(范围闸门: 对话+学习文件夹)")
    if cur and cur.get("kind") != expect:
        rows.append("提示: 去 CC Switch 里点「%s」(桌宠不替你改路由)" % target)
    for c in st.get("checks") or []:
        rows.append("- " + c)
    return "\n".join(rows)


if __name__ == "__main__":
    import launcher as L
    cfg = L.load_settings()
    print(describe(cfg, MODE_DAILY))
    print(gate(cfg, MODE_STUDY))