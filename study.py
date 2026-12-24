# -*- coding: utf-8 -*-
# RXH@2026
r"""定期统一学习(v17) —— 一台从"启动条件"跑到"收回适配器"的状态机。

用户口径(2026-11-09):
  · U 盘里**只有模型**; 训练要用的代码放在 U 盘上的工作区(默认 `X:\QianWorkspace`),
    这样桌宠文件夹那 300MB 额度不会被训练脚本吃掉 —— 需求书 §2 的体积约束和
    "训练得有个地方跑"这两件事就这么同时成立了;
  · 但**程序互相调用必须连贯**: 桌宠 <-> 训练侧只靠四个契约说话 ——
        <WS>\bridge.json      桌宠写给训练侧的路标(桌宠在哪 / IPC 端口 / 额度)
        <WS>\jobs\<作业号>\    桌宠放 request.json + dataset.jsonl
        <WS>\out\<作业号>\     训练侧放 status.json + 适配器
        "STUDY import <作业号>" 训练侧跑完回调桌宠(端口写在 bridge.json 里)
    桌宠自己不去猜训练环境, 也不把训练脚本塞进 300MB 里;
  · 对话记录**先人工审核**, 只有"审过且保留"的那些才进数据集 —— 没保留的早就被
    删干净了(见 review.py)。水位为 0 = 一句都没审过 -> 数据集里的对话部分就是空的,
    这一条照实报, 不拿没审过的话去练她。

状态机(需求书 §5):

    idle -> preflight -> scan -> dataset -> pack -> await_train -> import -> done
    任一阶段出错/被取消 -> error / cancelled

只读硬约束(§5 / §8):
  * 扫描只 os.scandir + stat + 以 "rb" 读摘要; 不写、不移、不删、不改名、不提权;
    打不开就跳过并记进 study\conf\只读跳过.txt。
  * 排除应用程序本身: study_exclude_dirs(目录名) + study_exclude_ext(后缀) 先挡,
    fileview 的 HARD_DENY_NAMES / HARD_DENY_EXT 再兜一层(密钥凭据类一律不碰)。
  * 中间产物/索引/zip 全写桌宠下级的 study\, 训练脚本与工作区在 U 盘, 不计 300MB。

v18 训练范围闸门(RXH@2026):
  * 从此只学两样: ① 审过且保留的对话, ② 桌宠目录下「学习文件\」里的教材 —— 用户自己
    往那儿丢文本, 她只读不写(顶多 makedirs 把文件夹建出来, 说明文件归 learn.py 写);
  * 全盘扫描(study_scan_roots: D:\ / 桌面)从此只在**手动把闸门关掉**之后才存在 ——
    共享配置契约 learn_scope_limited(bool, 默认 True) / learn_inbox_dir(str, 默认
    "学习文件"), 键名与 launcher.DEFAULTS、learn.py 逐字一致;
  * 闸门开着时旧的全盘索引残行也进不了数据集: local_new_rows 再兜一层"必须落在
    学习文件夹底下"的大小写不敏感前缀过滤, stat/describe 的扫描范围读数改报
    「学习文件夹(范围闸门)」而不是全盘 roots。
"""
from __future__ import annotations

import contextlib
import configparser
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import chatlog
import compliance
import fileview
import quota
import review
import router
import trainerkit

STATE_NAME = "study_state.json"
HISTORY_NAME = "学习历史.json"
INDEX_DB = "本地索引.db"
SKIP_DEFAULT = "只读跳过.txt"
ADAPTER_NAMES = ("adapter.gguf", "adapter.safetensors", "adapter.bin", "adapter.LORA")
PHASES = ("idle", "preflight", "scan", "dataset", "pack", "await_train",
          "import", "done", "error", "cancelled")
PHASE_CN = {"idle": "没在学", "preflight": "先看看条件", "scan": "只读盘里新增了什么",
            "dataset": "把要学的东西备好", "pack": "打包",
            "await_train": "等 U 盘那边练", "import": "收适配器",
            "done": "学完了", "error": "出问题了", "cancelled": "被你中止了"}

_LOCK = threading.Lock()                 # 只护 _CURRENT / 状态文件
_CANCEL = threading.Event()              # 取消牌子(分片之间检查)
_CURRENT = {"job": "", "thread": None, "phase": "idle", "detail": ""}


def _int_cfg(cfg, key, default, lo, hi):
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _float_cfg(cfg, key, default, lo, hi):
    try:
        v = float((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _list_cfg(cfg, key, default):
    """名单类配置: 逐字相同的这几份从 v18.2 起只留一份实现, 口径见 quota.list_cfg。"""
    return quota.list_cfg(cfg, key, default)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------- 路径
def conf_dir(app_dir) -> Path:
    return quota.pool_dir(app_dir, "conf")


def state_path(app_dir) -> Path:
    return conf_dir(app_dir) / STATE_NAME


def history_path(app_dir) -> Path:
    return conf_dir(app_dir) / HISTORY_NAME


def index_db_path(app_dir) -> Path:
    return quota.pool_dir(app_dir, "rawdb") / INDEX_DB


def skip_log_path(app_dir, cfg=None) -> Path:
    name = str((cfg or {}).get("study_skip_log_name") or SKIP_DEFAULT)
    return conf_dir(app_dir) / re.sub(r'[\\/:*?"<>|]', "_", name) or SKIP_DEFAULT


def packs_root(app_dir, cfg=None) -> Path:
    """打包输出去哪儿 —— 口径只在 quota.packs_dir 一处(quota 挑候选也走那儿)。"""
    return quota.packs_dir(app_dir, cfg)


def models_root(app_dir) -> Path:
    return quota.pool_dir(app_dir, "models")


# ------------------------------------------------------------------ 状态文件
def read_state(app_dir) -> dict:
    try:
        with open(state_path(app_dir), encoding="utf-8-sig") as fh:
            st = json.load(fh)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(app_dir, body: dict) -> None:
    """状态文件是"她还活着"的证据之一: 原子替换, 写不动就算了, 绝不抛。"""
    p = state_path(app_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def _beat(app_dir, job_id, phase, detail, **extra) -> dict:
    """每片都记一笔: 序号 + 心跳时间 + 阶段。看门狗/面板/CLI 都读这个。"""
    old = read_state(app_dir)
    seq = int(old.get("seq") or 0) + 1
    body = {"seq": seq, "last_at": _now(), "last_beat": time.time(),
            "job": job_id, "phase": phase if phase in PHASES else "error",
            "detail": str(detail or "")[:400],
            "alive": phase not in ("done", "error", "cancelled")}
    body.update(extra or {})
    with _LOCK:
        _CURRENT["phase"] = body["phase"]
        _CURRENT["detail"] = body["detail"]
        _CURRENT["job"] = body["job"]
        _write_state(app_dir, body)
    return body


def running(app_dir) -> bool:
    with _LOCK:
        th = _CURRENT.get("thread")
        if th is not None and th.is_alive():
            return True
    st = read_state(app_dir)
    if not st.get("alive"):
        return False
    # 进程被强杀过也没把 alive 抹掉: 心跳超过 3 分钟就当它已经不在了
    return time.time() - float(st.get("last_beat") or 0.0) < 180.0


# ------------------------------------------------------------------ 工作区
def _removable_dirs(name_hint: str) -> list:
    """U 盘没固定盘符时的兜底: 在所有可移动盘上找同名目录。"""
    out = []
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        drives = []
        mask = kernel.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                letter = chr(ord("A") + i) + ":\\"
                try:
                    if kernel.GetDriveTypeW(letter) == 2:   # DRIVE_REMOVABLE
                        drives.append(letter)
                except OSError:
                    continue
    except Exception:  # noqa: BLE001 - 没 ctypes 就当没有可移动盘
        drives = []
    hint = (name_hint or "桌宠训练专用").strip("\\/")
    for root in drives:
        cand = os.path.join(root, hint)
        if os.path.isdir(cand):
            out.append(cand)
    return out


def workspace(cfg) -> tuple:
    """解析训练工作区(在 U 盘, 不计 300MB)。返回 (路径, 说明) 或 ("", 理由)。"""
    raw = str((cfg or {}).get("study_workspace_root") or "X:\\QianWorkspace").strip()
    if os.path.isdir(raw):
        return raw, "按配置指到 %s" % raw
    hint = os.path.basename(raw.rstrip("\\/")) or "桌宠训练专用"
    found = _removable_dirs(hint)
    if found:
        return found[0], "配置里的 %s 不在, 在可移动盘上找到了同名的 %s" % (raw, found[0])
    return "", ("训练工作区 %s 现在不在(是不是 U 盘没插? 插好再启动学习; "
                "学习代码本来就不占桌宠的 300MB)" % raw)


def base_model_of(ws_dir) -> str:
    """U 盘那边打算练哪个底座 —— 读工作区自己的 trainer.ini, 桌宠不猜。"""
    cp = configparser.ConfigParser(interpolation=None)   # 同上: 值里带 % 不该炸
    try:
        cp.read(os.path.join(ws_dir, "trainer", "trainer.ini"), encoding="utf-8-sig")
        return (cp.get("train", "base_model", fallback="") or "").strip()
    except (OSError, configparser.Error):
        return ""


def ensure_workspace(app_dir, cfg) -> dict:
    """工作区在不在、训练脚本铺没铺、路标写了没 —— 三件事一趟办完。"""
    ws, why = workspace(cfg)
    if not ws:
        return {"ok": False, "error": why}
    dep = trainerkit.deploy(ws)
    if not dep.get("ok"):
        return {"ok": False, "error": "训练脚本铺不进 %s: %s" % (ws, dep.get("error")),
                "workspace": ws}
    import launcher as L
    info = {
        "pet_dir": str(app_dir),
        "ipc_port": int(getattr(L, "LOCK_PORT", 47843)),
        "trainer_version": trainerkit.TRAINER_VERSION,
        "study_side": "desk-pet v17",
        "mode": (cfg or {}).get("route_mode", router.MODE_DAILY),
        "local_provider": (cfg or {}).get("local_provider_name", router.DEFAULT_LOCAL),
        "public_provider": (cfg or {}).get("public_provider_names", ""),
        "base_model": base_model_of(ws),
        "callback_verb": "STUDY import <job>",
        "adapter_pool": str(models_root(app_dir)),
        "quota": quota.limits(cfg),
    }
    br = trainerkit.write_bridge(ws, info)
    if not br.get("ok"):
        return {"ok": False, "error": "路标 bridge.json 写不下去: %s" % br.get("error"),
                "workspace": ws}
    return {"ok": True, "workspace": ws, "written": dep.get("written") or [],
            "skipped": dep.get("skipped") or "", "bridge": br.get("path"),
            "note": why, "version": trainerkit.TRAINER_VERSION}

# -------------------------------------- 训练范围闸门 / 学习文件夹 (RXH@2026 v18)
#   共享配置契约(键名与 launcher.DEFAULTS 逐字一致, 默认值也在那儿):
#     learn_scope_limited (bool, 默认 True)  —— 关掉才回到全盘 study_scan_roots
#     learn_inbox_dir     (str,  默认 学习文件) —— app_dir 下的相对目录名
_INBOX_FALLBACK = "学习文件"
_INBOX_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')


def scope_limited(cfg) -> bool:
    """闸门开着没? 配置里没这个键时按 True 处理(v18 起默认只学对话 + 学习文件夹)。"""
    return bool((cfg or {}).get("learn_scope_limited", True))


def _inbox_rel(cfg) -> str:
    """学习文件夹相对 app_dir 的那一截: 洗非法字符、不许 .. 往上跳、不许写绝对路径。"""
    raw = str((cfg or {}).get("learn_inbox_dir") or "").strip().strip('"')
    if re.match(r"^[A-Za-z]:", raw) or raw.startswith(("/", "\\")):
        raw = re.sub(r"^[A-Za-z]:", "", raw)   # 写了盘符/根: 只取它在 app_dir 底下的一截
    segs = []
    for seg in re.split(r"[\\/]+", raw):
        seg = _INBOX_BAD_CHARS.sub("", seg).strip().rstrip(".")
        if seg and seg not in (".", ".."):
            segs.append(seg)
    return os.path.join(*segs) if segs else _INBOX_FALLBACK


def inbox_dir(app_dir, cfg) -> Path:
    r"""v18 里她唯一肯当教材的那个文件夹: <app_dir>\学习文件(名儿可由 learn_inbox_dir 改)。"""
    base = str(app_dir or "").strip().rstrip("\\/")
    rel = _inbox_rel(cfg)
    return Path(base) / rel if base else Path(rel)


def inbox_ensure(app_dir, cfg) -> Path:
    """扫描前先把学习文件夹建出来 —— 只做 makedirs, 不写说明文件(那是 learn.py 的活)。"""
    p = inbox_dir(app_dir, cfg)
    with contextlib.suppress(OSError):
        os.makedirs(str(p), exist_ok=True)
    return p


def _path_key(p) -> str:
    """前缀比对用的归一形态: 绝对 + realpath + 反斜杠 + 去尾分隔符 + 全小写。"""
    try:
        got = os.path.realpath(os.path.abspath(str(p)))
    except OSError:
        got = str(p or "")
    return got.replace("/", "\\").rstrip("\\").casefold()


def _under_prefix(low: str, base: str) -> bool:
    """大小写不敏感: low 这条路径是否落在 base 目录下(含 base 自身)。"""
    if not base:
        return False
    a = str(low or "").replace("/", "\\").rstrip("\\").casefold()
    b = str(base or "").replace("/", "\\").rstrip("\\").casefold()
    return a == b or a.startswith(b + "\\")


def scope_line(cfg, app_dir=None) -> str:
    """给 stat / describe 的一行「扫描范围」读数 —— 闸门开着就不报全盘 roots。"""
    if scope_limited(cfg):
        return "学习文件夹(范围闸门) %s" % inbox_dir(app_dir or "", cfg)
    rs = scan_starts(cfg)              # 不传 app_dir: 纯读数, 一个目录都不建
    return "全盘扫描 %s" % (" / ".join(rs) if rs else "(空的)")


# ------------------------------------------------------------------ 扫描范围
def scan_starts(cfg, app_dir=None) -> list:
    r"""把扫描范围洗成真正能走的绝对路径(desktop 是别名)。

    v18 口径(RXH@2026): 闸门开着(learn_scope_limited, 缺键按 True)且调用方给了
    app_dir -> 只返回「学习文件夹」的 realpath, study_scan_roots 整个忽略(缺了就先
    makedirs 建一个, 只建目录不写文件); 只有用户手动关掉闸门才回到全盘 roots 那套
    老逻辑(绝对路径化 / desktop 别名 / 只留真存在的目录 / 去重)。
    app_dir 省略(None)时与 v17 一字不变 —— 老调用点向后兼容。
    """
    out = []
    if app_dir and scope_limited(cfg):
        raws = [str(inbox_ensure(app_dir, cfg))]    # 闸门模式: 学习文件夹就是唯一的根
    else:
        raws = _list_cfg(cfg, "study_scan_roots", ["D:\\", "desktop"])
    for raw in raws:
        t = str(raw).strip().strip('"').rstrip("\\/")
        if not t:
            continue
        if t.casefold() in ("desktop", "桌面"):
            p = fileview.desktop_dir()
        elif re.match(r"^[A-Za-z]:", t):
            p = os.path.abspath(t + (os.sep if re.match(r"^[A-Za-z]:$", t) else ""))
        else:
            p = os.path.abspath(os.path.expanduser(t))
        try:
            real = os.path.realpath(p)
        except OSError:
            continue
        if os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def _norm_ext(raw: str) -> str:
    e = str(raw or "").strip().casefold()
    if not e:
        return ""
    return e if e.startswith(".") else "." + e


def _ext_table(cfg, key, default):
    return {_norm_ext(x) for x in _list_cfg(cfg, key, default) if _norm_ext(x)}


def _own_roots(app_dir, cfg) -> list:
    """她自己的文件夹 + 训练工作区: 这两个不去索引(她不该把自己和 U 盘脚本当"用户数据")。"""
    out = []
    for p in (str(app_dir), workspace(cfg)[0]):
        if p:
            try:
                out.append(os.path.realpath(os.path.abspath(p)).rstrip("\\/").casefold())
            except OSError:
                continue
    return out


class _Cancelled(Exception):
    """分片之间发现被取消了 —— 一路抛到状态机, 统一记 cancelled。"""


def _maybe_cancel(on_beat, app_dir, job_id, phase, detail, done_units):
    if _CANCEL.is_set():
        raise _Cancelled()
    if on_beat:
        on_beat(app_dir, job_id, phase, detail, done=done_units)


# ------------------------------------------------------------------ 跳过记录
def skip_append(app_dir, cfg, rows) -> int:
    """只读打不开/被规则挡掉的, 照实记一笔(需求书 §7 的"只读跳过记录路径")。"""
    rows = [r for r in (rows or []) if r]
    if not rows:
        return 0
    p = skip_log_path(app_dir, cfg)
    stamp = _now()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > 400_000:
            body = p.read_text(encoding="utf-8", errors="replace")
            p.write_text("[上一段太长, 只留了后半] " + body[-100000:], encoding="utf-8")
        with open(p, "a", encoding="utf-8") as fh:
            for reason, path in rows:
                fh.write("[%s] %s | %s\n" % (stamp, reason, str(path)[:400]))
        return len(rows)
    except OSError:
        return 0


def skip_tail(app_dir, cfg, lines: int = 6) -> list:
    try:
        with open(skip_log_path(app_dir, cfg), encoding="utf-8-sig") as fh:
            body = [ln.rstrip("\n") for ln in fh if ln.strip()]
        return body[-lines:]
    except OSError:
        return []


# -------------------------------------------------------------------- 索引库
SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, ext TEXT, size INTEGER, mtime REAL, kind TEXT,
  first_seen REAL, last_seen REAL, summary TEXT, learned INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS files_learned ON files(learned);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def _open_index(app_dir) -> sqlite3.Connection:
    quota.ensure(app_dir)
    conn = sqlite3.connect(str(index_db_path(app_dir)), timeout=5.0)
    conn.executescript(SCHEMA)
    return conn


def index_stat(app_dir) -> dict:
    try:
        conn = _open_index(app_dir)
    except sqlite3.Error:
        return {"rows": 0, "new": 0, "bytes": 0}
    try:
        rows = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        new = conn.execute("SELECT COUNT(*) FROM files WHERE learned=0").fetchone()[0]
        size = index_db_path(app_dir).stat().st_size if index_db_path(app_dir).exists() else 0
        return {"rows": int(rows), "new": int(new), "bytes": int(size)}
    except sqlite3.Error:
        return {"rows": 0, "new": 0, "bytes": 0}
    finally:
        conn.close()


def mark_learned(app_dir, paths) -> int:
    """这一批已经进过数据集了 -> 打上 learned=1, 下次只学新增的。"""
    if not paths:
        return 0
    try:
        conn = _open_index(app_dir)
    except sqlite3.Error:
        return 0
    try:
        cur = conn.executemany("UPDATE files SET learned=1 WHERE path=?",
                               [(str(p),) for p in paths])
        conn.commit()
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(list(paths))
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


# ------------------------------------------------------------------ 一次只读扫描
def _summarize(path, cfg, excerpt_chars: int) -> tuple:
    """读正文 -> 打码 -> 脱敏 -> 按档位抽象。返回 (摘要, 跳过理由)。

    只走 fileview.read_excerpt(它内部只 open(...,"rb")), 这里一个写接口都没有。

    RXH@2026 v18 核对: fileview 的硬拒是**按名字/后缀**挡的(HARD_DENY_NAMES、
    HARD_DENY_EXT, 以及她自己那几份 settings.json / chat_history.json / pet.log 和
    .bak), 并没有"app_dir 内部一律不许读"这条 —— 所以「学习文件\」底下的教材本来
    就能摘要, 不用为它开口子; 真撞上凭据名的文件照旧挡掉并记进只读跳过名单。
    """
    text, note = fileview.read_excerpt(path, cfg, chars=excerpt_chars)
    if not text:
        return "", note or "读不出内容"
    clean, _hits = compliance.sanitize(text, cfg)
    level = compliance.level_of(cfg)
    if level == "原话":
        body = clean[:excerpt_chars]
    else:
        body = compliance.abstract(clean, cfg, limit=excerpt_chars)
    if compliance.enabled(cfg):
        ok, leaks = compliance.anonymity_check(body, cfg)
        if not ok:
            return "", "抽象化后仍能认出是谁(%s), 这条不带走" % ",".join(leaks[:3])
    return body, ""


def scan_new(app_dir, cfg, job_id="", on_beat=None) -> dict:
    """只读走一遍扫描范围, 把"上次以后新增/改过的"记进本地索引。

    分片让路: 每 study_scan_slice_ms 毫秒就提交一次、心跳一次、睡 40ms,
    好让桌宠主线程照常画她的气泡、照常答应答看门狗。
    """
    starts = scan_starts(cfg, app_dir)      # RXH@2026 v18: 闸门下只走学习文件夹
    gate = scope_limited(cfg)
    inbox = inbox_dir(app_dir, cfg)
    inbox_key = _path_key(inbox) if gate else ""
    # RXH@2026 v18: 学习文件夹里的《放这里.md》是使用说明, 不当教材 ——
    # 口径与 learn.py 的 INBOX_GUIDE_NAME 对齐(懒 import, learn 只依赖标准库)
    try:
        import learn as _learn
        guide_low = str(getattr(_learn, "INBOX_GUIDE_NAME", "放这里.md")).casefold()
    except Exception:
        guide_low = "放这里.md"
    out = {"roots": starts, "entries": 0, "new": 0, "changed": 0, "excerpts": 0,
           "skipped": {}, "skip_rows": [], "stopped": "", "seconds": 0.0,
           "scope_gate": bool(gate), "inbox": str(inbox) if gate else ""}
    if not starts:
        if gate:
            out["error"] = ("学习文件夹不存在且建不出来: %s —— 闸门开着时她只学这一个"
                            "文件夹, 往里放文本教材, 或到设置里改 learn_inbox_dir / "
                            "关掉 learn_scope_limited" % out["inbox"])
        else:
            out["error"] = "扫描范围是空的(settings 里 study_scan_roots), 她没地方可看"
        return out
    own = _own_roots(app_dir, cfg)
    excl_dirs = {d.casefold() for d in _list_cfg(
        cfg, "study_exclude_dirs", ["Windows", "Program Files", "AppData"]) if d}
    excl_ext = _ext_table(cfg, "study_exclude_ext", [".exe", ".dll"])
    incl_ext = _ext_table(cfg, "study_include_ext", [])
    budget = fileview._Budget(3_600_000.0,
                              _int_cfg(cfg, "study_max_entries", 20000, 200, 200_000))
    max_depth = _int_cfg(cfg, "study_max_depth", 6, 1, 12)
    slice_s = _int_cfg(cfg, "study_scan_slice_ms", 120, 30, 2000) / 1000.0
    excerpt_chars = _int_cfg(cfg, "study_excerpt_chars", 400, 60, 4000)
    max_excerpt = _int_cfg(cfg, "study_excerpts_per_job", 300, 0, 5000)
    t0 = time.time()
    conn = _open_index(app_dir)
    try:
        known = {}
        for p, mt, sz in conn.execute("SELECT path, mtime, size FROM files"):
            known[p] = (float(mt or 0.0), int(sz or 0))
        now = time.time()
        rows, skips = [], []

        def flush():
            if rows:
                conn.executemany(
                    "INSERT INTO files(path,ext,size,mtime,kind,first_seen,last_seen,"
                    "summary,learned) VALUES(?,?,?,?,?,?,?,?,0) "
                    "ON CONFLICT(path) DO UPDATE SET ext=excluded.ext, size=excluded.size,"
                    " mtime=excluded.mtime, kind=excluded.kind, last_seen=excluded.last_seen,"
                    " summary=excluded.summary, learned=0", rows)
                conn.commit()
                del rows[:]
            if skips:
                out["skip_rows"].extend(skips)
                del skips[:]

        def bump(reason):
            out["skipped"][reason] = out["skipped"].get(reason, 0) + 1

        slice_deadline = time.monotonic() + slice_s
        for path, is_dir, entry in fileview.walk(starts, budget, max_depth, True):
            out["entries"] += 1
            low = os.path.basename(path).casefold()
            if low in excl_dirs or low in fileview.HARD_DENY_NAMES:
                bump("排除的目录")
                continue
            if is_dir:
                continue
            if gate and low == guide_low:   # RXH@2026 v18: 说明文件不是教材
                bump("说明文件")
                continue
            real_case = os.path.realpath(path).rstrip("\\/").casefold()
            # RXH@2026 v18: 学习文件夹就在 app_dir 底下, 闸门开着时它是"她自己的文件夹"
            # 唯一例外 —— 命中 own 前缀但仍在 inbox 底下的, 照常索引; 闸门关掉行为一字不变
            if any(real_case.startswith(o) for o in own) and not _under_prefix(
                    real_case, inbox_key):
                bump("她自己的文件夹")
                continue
            ext = _norm_ext(os.path.splitext(path)[1])
            if ext in excl_ext or ext in fileview.HARD_DENY_EXT:
                bump("排除/凭据后缀")
                continue
            if incl_ext and ext not in incl_ext:
                bump("不在白名单后缀")
                continue
            try:
                st = entry.stat(follow_symlinks=False)
                size, mtime = int(st.st_size), float(st.st_mtime)
            except OSError as exc:
                bump("stat 失败")
                skips.append(("stat 读不到(%s)" % exc.__class__.__name__, path))
                continue
            old = known.get(path)
            if old and abs(old[0] - mtime) < 2.0 and old[1] == size:
                continue                          # 没变, 一行都不多写
            out["new" if old is None else "changed"] += 1
            kind = "文本" if ext in fileview.TEXT_EXT else "名字"
            summary = ""
            if (kind == "文本" and 0 < size <= _int_cfg(
                    cfg, "file_view_max_bytes", 200000, 1024, 4_000_000)
                    and out["excerpts"] < max_excerpt):
                body, why = _summarize(path, cfg, excerpt_chars)
                if why:
                    bump("只读打不开/不可抽象")
                    skips.append((why, path))
                    continue
                summary = body
                out["excerpts"] += 1
            rows.append((path, ext, size, mtime, kind,
                         now, now, summary))
            known[path] = (mtime, size)
            if time.monotonic() >= slice_deadline:
                flush()
                _maybe_cancel(on_beat, app_dir, job_id, "scan",
                              "已看 %d 个条目, 新增 %d" % (out["entries"], out["new"] + out["changed"]),
                              out["entries"])
                time.sleep(0.04)
                slice_deadline = time.monotonic() + slice_s
        flush()
        conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('last_scan',?)",
                     (json.dumps({"at": _now(), "roots": starts,
                                  "scope_gate": bool(gate),
                                  "entries": out["entries"],
                                  "new": out["new"] + out["changed"]},
                                 ensure_ascii=False),))
        conn.commit()
        out["stopped"] = budget.stopped or ""
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()
    out["seconds"] = round(time.time() - t0, 1)
    out["skipped_total"] = sum(out["skipped"].values())
    skip_append(app_dir, cfg, out["skip_rows"])
    return out

# ------------------------------------------------------------------ 学习历史
def history(app_dir) -> list:
    try:
        with open(history_path(app_dir), encoding="utf-8-sig") as fh:
            body = json.load(fh)
        return body if isinstance(body, list) else []
    except (OSError, ValueError):
        return []


def history_append(app_dir, entry: dict) -> dict:
    body = history(app_dir)
    body.append(entry)
    body = body[-40:]
    p = history_path(app_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        return {"ok": True, "count": len(body)}
    except OSError as exc:
        return {"ok": False, "error": repr(exc)}


def times_studied(app_dir) -> int:
    return len(history(app_dir))


def last_dialog_until(app_dir) -> float:
    r"""上次学到哪一刻的对话 —— 第二次起只带"这之后新攒的"。

    老写法在反序的第一条上就 return: 只要最新那条历史不带 dialog_until
    (awaiting-toolkit / 收包失败 / 老版本留下的记录都不带), 水位就掉回 0.0,
    于是每一趟都把审过的对话从头再打一遍 —— raw 只涨不落, 越过 pack_max_mb 就永久失败。
    改成取所有条目的最大值: 缺键的条目被 0.0 自然忽略, 水位只进不退;
    想回退就删掉 dialog_until 或整个学习历史.json —— 退回全量重打, 不会漏数据。
    """
    best = 0.0
    for h in history(app_dir):
        try:
            best = max(best, float(h.get("dialog_until") or 0.0))
        except (TypeError, ValueError, AttributeError):
            continue
    return best


def scope_for(app_dir, cfg) -> str:
    """第一次只打包对话; 第二次起 = 对话 + 本地新增(需求书 §5 的打包规则)。"""
    key = "pack_first_scope" if times_studied(app_dir) == 0 else "pack_later_scope"
    val = str((cfg or {}).get(key) or "").strip().casefold()
    if val in ("dialog", "dialog_new", "new"):
        return val
    return "dialog" if key == "pack_first_scope" else "dialog_new"


# -------------------------------------------------------------------- 数据集
def dialog_pairs(app_dir, cfg, newer_than: float = 0.0) -> tuple:
    """审过且保留的对话 -> (输入, 输出) 对。

    输入侧按 abstraction_level 抽象化(需求书 §6: 本地只记抽象化后的输入-输出对),
    输出侧保留脱敏后的原话 —— 不然练出来的她连自己说过什么都记不住。
    没审过的(水位之后)一句都不用。
    """
    name = str((cfg or {}).get("name") or "千小姐")
    try:
        msgs = chatlog.parse(chatlog.path_for(app_dir, cfg), name)
    except OSError:
        msgs = []
    until = review.watermark(app_dir)
    kept = [m for m in msgs if m.get("role") in ("user", "assistant")
            and float(m.get("ts") or 0.0) <= until]
    rows = []
    for i in range(len(kept) - 1):
        a, b = kept[i], kept[i + 1]
        if a.get("role") != "user" or b.get("role") != "assistant":
            continue
        ts = float(b.get("ts") or 0.0)
        if ts <= newer_than:
            continue
        q_clean, _ = compliance.sanitize(str(a.get("content") or ""), cfg)
        a_clean, _ = compliance.sanitize(str(b.get("content") or ""), cfg)
        if not q_clean.strip() or not a_clean.strip():
            continue
        q_show = (q_clean if compliance.level_of(cfg) == "原话"
                  else compliance.abstract(q_clean, cfg, limit=160))
        rows.append({"instruction": "用千小姐的口吻回应他刚才说的这句",
                     "input": q_show, "output": a_clean[:600],
                     "meta": {"kind": "dialog", "ts": ts,
                              "head": re.sub(r"\s+", " ", a_clean)[:60]}})
    return rows, {"total": len(msgs), "kept": len(kept), "watermark": until,
                  "newer_than": newer_than}


def local_new_rows(app_dir, cfg, limit: int = 500) -> tuple:
    """本地盘自上次以来新增/改过的东西 —— 只带抽象化摘要, 不带正文。

    RXH@2026 v18: 闸门开着(默认)时只认「学习文件夹」底下的行 —— 早先全盘扫描留在
    索引里的残行一条都不许进数据集(大小写不敏感的前缀比对, 见 _under_prefix)。
    """
    try:
        conn = _open_index(app_dir)
    except sqlite3.Error:
        return [], []
    try:
        got = conn.execute(
            "SELECT path, summary FROM files WHERE learned=0 AND summary<>'' "
            "ORDER BY last_seen DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
    except sqlite3.Error:
        return [], []
    finally:
        conn.close()
    rows, paths = [], []
    gate = scope_limited(cfg)                          # RXH@2026 v18
    inbox_key = _path_key(inbox_dir(app_dir, cfg)) if gate else ""
    guide_low = "放这里.md" if gate else ""      # RXH@2026: 与 learn.INBOX_GUIDE_NAME 同名兜底
    for path, summary in got:
        summary = str(summary or "").strip()
        if not summary:
            continue
        if gate and not _under_prefix(_path_key(path), inbox_key):
            continue          # 闸门: 学习文件夹以外的(含旧全盘索引残行)一律不进数据集
        if guide_low and os.path.basename(str(path)).casefold() == guide_low:
            continue      # RXH@2026: 说明文件旧残行也不进数据集
        shown, _ = compliance.sanitize(os.path.basename(str(path)) or "(名字读不出)", cfg)
        rows.append({"instruction": "把这份材料里对他有用的信息讲给他听",
                     "input": ("他放进学习文件夹的 %s" if gate else "他文件夹里有一份 %s")
                              % (shown or "材料"),
                     "output": summary,
                     "meta": {"kind": "inbox" if gate else "local", "where": shown}})
        paths.append(str(path))
    return rows, paths


def replay_rows(app_dir, cfg, pairs: list, want: int) -> list:
    """二次学习的防遗忘回放: 只挑公用 AI 干净处理过的那些(需求书 §5 末段)。

    来源标记来自 review.provenance —— 本地模型/U 盘模型自己说过的话一律不进回放。
    """
    if want <= 0 or not pairs:
        return []
    clean = {s.get("content", "")[:60] for s in review.clean_public_samples(
        app_dir, cfg, limit=2000)}
    if not clean:
        return []
    pool = [r for r in pairs if r["meta"].get("head") in clean]
    if not pool:
        return []
    rng = random.Random(int(time.time() * 1000))
    rng.shuffle(pool)
    out = []
    for r in pool[:max(1, int(want))]:
        it = dict(r)
        it["meta"] = dict(r["meta"], kind="replay", source="public")
        out.append(it)
    return out


def build_dataset(app_dir, cfg, job_id, ws, scope=None, on_beat=None,
                  include_local: bool = True) -> dict:
    """把要学的东西写成 U 盘工作区里的 dataset.jsonl + request.json。

    RXH@2026 v18: 本地那一半早在 local_new_rows 里就被「学习文件夹」闸住了, 这里不
    改取数逻辑, 只在 request.json 和返回值上多带一个 scope_gate 标记, 让训练侧和
    播报都看得出这轮数据集是闸门口径(只学审过的对话 + 学习文件夹)。
    """
    scope = scope or scope_for(app_dir, cfg)
    gate = scope_limited(cfg)          # RXH@2026 v18: 训练范围闸门
    base = scope in ("dialog", "dialog_new")
    fresh = scope == "dialog_new" and include_local
    cut = last_dialog_until(app_dir) if times_studied(app_dir) else 0.0
    pairs, note = dialog_pairs(app_dir, cfg, newer_than=cut if base else 0.0)
    rows = list(pairs)          # 第一次 cut=0 -> 审过的对话全带; 之后只带新增的
    paths = []
    local = []
    if fresh:
        local, paths = local_new_rows(app_dir, cfg)
        rows += local
    replay = []
    if times_studied(app_dir):
        pct = max(0, min(60, _int_cfg(cfg, "replay_mix_percent", 20, 0, 60)))
        want = int(round(len(rows) * pct / float(100 - pct))) if pct else 0
        replay = replay_rows(app_dir, cfg, dialog_pairs(app_dir, cfg)[0], want)
        rows += replay
    if on_beat:
        on_beat(app_dir, job_id, "dataset",
                "对话 %d + 本地 %d + 回放 %d" % (len(pairs), len(local), len(replay)))
    jdir = Path(ws) / "jobs" / str(job_id)
    if not rows:
        return {"ok": False, "error": "一条都没攒够: 对话(审过且保留)%d 条, 本地新增 %d 条"
                                        " —— 先去「审核对话」里把要留的勾了, 水位之后的不进数据集"
                                        % (note["kept"], len(local)),
                "counts": {"dialog": len(pairs), "local": len(local), "replay": len(replay)},
                "scope_gate": bool(gate)}
    try:
        jdir.mkdir(parents=True, exist_ok=True)
        with open(jdir / "dataset.jsonl", "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        req = {"job": str(job_id), "created_at": _now(), "scope": scope,
               # RXH@2026 v18: 只加新键(scope_gate / notes), 老键名一个没动
               "scope_gate": bool(gate),
               "notes": ("训练范围闸门开着: 只学审过的对话 + 学习文件夹" if gate
                         else "闸门已手动关掉: 审过的对话 + 全盘扫描新增"),
               "samples": len(rows), "counts": {"dialog": len(pairs),
                                                "dialog_newer_than": cut,
                                                "local_new": len(local),
                                                "replay_public": len(replay)},
               "dialog_kept": note["kept"], "watermark": note["watermark"],
               "dataset": "dataset.jsonl",
               "lora_rank": _int_cfg(cfg, "lora_rank", 8, 1, 128),
               "lora_alpha": _int_cfg(cfg, "lora_alpha", 16, 1, 256),
               "lora_lr": _float_cfg(cfg, "lora_lr", 0.0002, 1e-6, 1.0),
               "lora_epochs": _int_cfg(cfg, "lora_epochs", 3, 1, 50),
               "lora_batch": _int_cfg(cfg, "lora_batch", 2, 1, 64),
               "timeout_sec": _int_cfg(cfg, "chat_timeout", 45, 10, 3600) * 20,
               "base_model": base_model_of(ws),
               "pet_dir": str(app_dir), "trainer_version": trainerkit.TRAINER_VERSION,
               "read_only_note": "本地数据全部只读采集, 抽象化后入库; 桌宠不写用户盘"}
        (jdir / "request.json").write_text(json.dumps(req, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": "作业目录写不下去: %r" % (exc,), "dir": str(jdir)}
    size = sum(f.stat().st_size for f in jdir.iterdir() if f.is_file())
    return {"ok": True, "job_dir": str(jdir), "scope": scope, "samples": len(rows),
            "bytes": size, "local_paths": paths, "scope_gate": bool(gate),
            "counts": req["counts"], "dialog_note": note, "request": req}


# ---------------------------------------------------------------------- 打包
def _post_pack_cleanup(app_dir, scope, paths, staging_bytes: int) -> dict:
    """打包完成后的删除范围 —— 只碰桌宠自己生成的记录, 用户盘一个字都不动。

    none            什么都不删
    staging         只把"已学完"标记打上(暂存文件本来就在 U 盘, 由用户自行删)
    learned_index   再加上: 把已学完的本地索引条目的摘要正文清空, 只留路径与时间戳
    对话 TXT 是她的记忆本体(§8: 与原有功能冲突以原功能为准), 去留由审核流程说了算,
    这里绝不自动删。
    """
    res = {"marked": 0, "cleared": 0, "mode": scope}
    if paths:
        res["marked"] = mark_learned(app_dir, paths)
    if scope == "learned_index" and paths:
        try:
            conn = _open_index(app_dir)
            cur = conn.executemany("UPDATE files SET summary='' WHERE path=?",
                                   [(p,) for p in paths])
            conn.commit()
            res["cleared"] = max(0, cur.rowcount)
            conn.close()
        except sqlite3.Error:
            pass
    if scope in ("staging", "learned_index"):
        res["staging_bytes_left_on_usb"] = int(staging_bytes or 0)
    return res


def pack(app_dir, cfg, job_id, ws, staging_bytes: int = 0,
         local_paths=None, scope="staging") -> dict:
    """把作业打成 zip 放进结果库(额度不够就照实回绝)。"""
    jdir = Path(ws) / "jobs" / str(job_id)
    src = [p for p in (jdir / "dataset.jsonl", jdir / "request.json") if p.is_file()]
    if not src:
        return {"ok": False, "error": "作业目录 %s 里没有数据集" % jdir}
    raw = sum(p.stat().st_size for p in src)
    max_mb = _int_cfg(cfg, "pack_max_mb", 60, 1, 4096)
    if raw > max_mb * quota.MB:
        return {"ok": False, "error": "这一份 %s, 比配置的打包上限 %dMB 还大 —— "
                                      "先调 pack_max_mb 或清一清额度"
                % (quota.human(raw), max_mb)}
    ok, why = quota.can_write(app_dir, cfg, "result", raw // 3 + 4096)
    if not ok:
        return {"ok": False, "error": why}
    out_dir = packs_root(app_dir, cfg) / str(job_id)
    zip_path = out_dir / ("学习包-%s.zip" % job_id)
    req = {}
    with contextlib.suppress(OSError, ValueError):
        req = json.loads((jdir / "request.json").read_text(encoding="utf-8-sig"))
    manifest = {"job": str(job_id), "packed_at": _now(),
                "scope": req.get("scope") or scope_for(app_dir, cfg),
                "samples": req.get("samples"), "counts": req.get("counts"),
                "lora": {k: req.get(k) for k in ("lora_rank", "lora_alpha", "lora_lr",
                                                 "lora_epochs", "lora_batch")},
                "workspace": str(ws), "base_model": req.get("base_model") or "",
                "times_studied_before": times_studied(app_dir),
                "watermark": req.get("watermark"),
                "read_only": "本地数据只读采集, 未写/未删/未移任何用户盘文件",
                "delete_scope": scope,
                "delete_note": "只清理桌宠自己生成的记录; 对话 TXT 属记忆本体, 由人工审核决定去留"}
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        mpath = out_dir / "manifest.json"
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=_int_cfg(cfg, "compress_level", 9, 1, 9)) as zf:
            for p in src:
                zf.write(p, p.name)
            zf.write(mpath, "manifest.json")
        zf_size = zip_path.stat().st_size
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
        if bad:
            return {"ok": False, "error": "打好的 zip 校验不过(坏在 %s), 已按失败处理" % bad}
    except (OSError, zipfile.BadZipFile) as exc:
        with contextlib.suppress(OSError):
            zip_path.unlink()
        return {"ok": False, "error": "打包失败: %r" % (exc,)}
    h = hashlib.sha256()
    try:
        with open(zip_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        h.update(b"?")
    res = {"ok": True, "zip": str(zip_path), "bytes": int(zf_size),
           "raw_bytes": int(raw), "sha256": h.hexdigest()[:16],
           "manifest": manifest, "quota_note": why}
    res["cleanup"] = _post_pack_cleanup(app_dir, scope, local_paths or [],
                                        staging_bytes)
    if str((cfg or {}).get("backup_path") or "").strip():
        # 面板填了异地备份路径才动手: 境内自由, 境外必须先过匿名化, 都交给 backup_copy 判
        res["backup"] = compliance.backup_copy(
            app_dir, cfg, [str(zip_path), str(out_dir / "manifest.json")])
    ok2, why2 = quota.can_write(app_dir, cfg, "result", 0)   # 落完再看一眼水位
    if why2:
        res["quota_note"] = (res["quota_note"] + " · " + why2).strip(" ·")
    return res

# ------------------------------------------------------------------ 收回产物
_JOB_ID_RE = re.compile(r"\A[0-9]{8}-[0-9]{6}\Z")


def _safe_job_id(job_id) -> bool:
    r"""作业号只认 YYYYmmdd-HHMMSS —— 带 / \ .. 盘符 UNC 的一律拒绝。

    IPC 回调("STUDY import <作业号>")是唯一能把外部字符串塞进路径的入口,
    后面 out\<作业号>\ 的读、models\<作业号>\ 的写、还有 mkdir(parents=True)
    全拿它拼, 所以必须先过这道闸。故意不 strip(): 一 strip 就把尾随换行/空格
    藏掉, 正好绕过 \Z。
    """
    s = str(job_id if job_id is not None else "")
    if "\x00" in s or "/" in s or "\\" in s or ".." in s or ":" in s:
        return False
    return bool(_JOB_ID_RE.match(s))


def _inside(child, root) -> bool:
    """兜底: 真要落盘了, 解析后的位置必须还留在预期根目录里面。"""
    try:
        return Path(str(child)).resolve().is_relative_to(Path(str(root)).resolve())
    except (OSError, ValueError):
        return False


def out_status(ws, job_id) -> dict:
    if not _safe_job_id(job_id):   # 外部字符串, 先看闸再拼路径
        return {}
    try:
        with open(Path(ws) / "out" / str(job_id) / "status.json",
                  encoding="utf-8-sig") as fh:
            body = json.load(fh)
        return body if isinstance(body, dict) else {}
    except (OSError, ValueError):
        return {}


def newest_job(ws) -> str:
    """U 盘工作区里最近的作业号(回调只给了 "STUDY import" 时兜底用)。"""
    try:
        got = sorted(d.name for d in (Path(ws) / "jobs").iterdir()
                     if (d / "request.json").is_file())
        return got[-1] if got else ""
    except OSError:
        return ""


def rotate_adapters(app_dir, cfg) -> dict:
    """模型池里只留最近 adapters_keep 份, 旧的分包压成 .gz(压前压后都校验)。"""
    keep = _int_cfg(cfg, "adapters_keep", 3, 1, 20)
    root = models_root(app_dir)
    try:
        dirs = sorted((d for d in root.iterdir() if d.is_dir()),
                      key=lambda d: d.stat().st_mtime, reverse=True)
    except OSError:
        return {"kept": 0, "compressed": 0}
    gone = dirs[keep:]
    targets = _list_cfg(cfg, "compress_targets", ["old_adapters"])
    n = 0
    for d in gone:
        for f in sorted(d.rglob("*")):
            try:
                if not f.is_file() or f.name.endswith(".gz"):
                    continue
            except OSError:
                continue
            if "old_adapters" in targets and bool((cfg or {}).get("compress_enabled", True)):
                ok, _why, _saved = quota.compress_file(f, _int_cfg(cfg, "compress_level", 9, 1, 9))
                n += 1 if ok else 0
    return {"kept": min(keep, len(dirs)), "rotated": len(gone), "compressed": n}


_IMPORT_NOTE_BYTES = 512                    # 来源.txt 的体积预留(见 import_results)
_IMPORT_PROTOCOL_NAMES = ("status.json",)   # 训练侧路标: 是协议, 不是学习产物


def _safe_is_file(p) -> bool:
    try:
        return Path(str(p)).is_file()
    except OSError:
        return False


def _pat_hit(name, pat) -> bool:
    """同伴名单的匹配口径: 带通配符走 Path.match, 不带就按整名相同或前缀。"""
    if not pat:
        return False
    if any(ch in pat for ch in "*?["):
        try:
            return Path(name).match(pat)
        except (OSError, ValueError):
            return False
    return name == pat or name.startswith(pat)


def _dir_bytes(path, cap_entries: int = 4096) -> int:
    """目录占多少字节, 给 skipped 记账用; 数不过来回 -1(报告里写成没数清)。"""
    total = entries = 0
    try:
        for root, _dirs, names in os.walk(str(path)):
            for nm in names:
                entries += 1
                if entries > cap_entries:
                    return -1
                try:
                    total += os.path.getsize(os.path.join(root, nm))
                except OSError:
                    continue
    except OSError:
        return -1
    return total


def _import_plan(src_dir, cfg) -> tuple:
    r"""把 out\<作业号>\ 分成"搬"和"明确不搬(带理由)" —— 一个都不许悄悄消失。

    老写法只有一行 `files = names + [n for n in sidecars if n.startswith("adapter")]`:
    被 2MB 门限或被"adapter 前缀"筛掉的东西连招呼都不打, 桌宠事后自己都说不清
    U 盘上还留着什么(tokenizer.json 就是这么人间蒸发的) —— 这才是要修的洞。

    搬不搬的依据仍是那条契约本身: 训练侧只有名字落在 ADAPTER_NAMES 里的那份才算
    phase=trained(trainerkit.py 的 train_lora 就是这么判的), 所以这几份照旧永远搬、
    且不受单文件门限; adapter* 旁路小文件在门限内搬; 其余一律进 skipped 写清理由。
    想把 tokenizer 那类也归档, 就登记进 cfg["import_companion_names"]: 登记了同样
    不受门限, 池子放不下由 quota.can_write 照实回绝并按模型池额度记账, 不再静默少搬。
    全仓 31 个 .py 里没有任何加载器读过 tokenizer/vocab/merges/special_tokens 这类
    文件(grep 零命中), 所以默认名单是空的 —— 不登记就与改之前逐字节同口径。
    """
    cap_mb = _int_cfg(cfg, "import_max_file_mb", 2, 1, 4096)
    cap = cap_mb * quota.MB
    companions = [str(x) for x in _list_cfg(cfg, "import_companion_names", [])]
    wanted = [n for n in ADAPTER_NAMES if _safe_is_file(src_dir / n)]
    copy = set(wanted)
    skipped = []
    seen = 0
    try:
        entries = sorted(src_dir.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        return [], [{"name": "", "bytes": 0,
                     "reason": "打不开 %s: %r" % (src_dir, exc)}], 0
    for p in entries:
        name = p.name
        is_file = _safe_is_file(p)
        if is_file:
            try:
                size = p.stat().st_size
            except OSError:
                size = -1
        else:
            size = _dir_bytes(p)
        seen += 1
        shown = quota.human(size) if size >= 0 else "没数清"
        if not is_file:
            skipped.append({"name": name + "/", "bytes": max(size, 0),
                            "reason": "是个目录, 不是一份产物文件(里面 %s)" % shown})
            continue
        if name in _IMPORT_PROTOCOL_NAMES:
            skipped.append({"name": name, "bytes": max(size, 0),
                            "reason": "协议状态文件: 桌宠和训练侧互相看的路标, 不进模型池"})
            continue
        if name in wanted:
            continue      # 适配器本体: 永远搬, 不吃单文件门限
        if any(_pat_hit(name, pat) for pat in companions):
            copy.add(name)    # 用户点名要归档的同伴文件: 体积交给额度闸门判
            continue
        if name.startswith("adapter"):
            if 0 <= size <= cap:
                copy.add(name)
            else:
                skipped.append({
                    "name": name, "bytes": max(size, 0),
                    "reason": "适配器同名变体 %s 超过单文件门限 %dMB(import_max_file_mb)"
                              " —— 要收进池就登记进 import_companion_names, "
                              "体积按模型池额度记账, 不是偷偷不搬" % (shown, cap_mb)})
            continue
        skipped.append({
            "name": name, "bytes": max(size, 0),
            "reason": "不在适配器名单(%s), 也没登记进 import_companion_names —— 留在 U 盘"
                      % ", ".join(ADAPTER_NAMES)})
    ordered = ([n for n in ADAPTER_NAMES if n in copy]
               + sorted(copy - set(ADAPTER_NAMES)))
    return ordered, skipped, seen


def job_packed_until(app_dir, cfg, job_id, ws="") -> float:
    r"""这一包当初含到哪一刻的对话 —— 先看本地结果池的 manifest, 再看 U 盘 request.json。

    两处都是 build_dataset 当场写下的 watermark(= 当时的审核水位), 也就是这一包
    真正含盖到的对话上界。job_id 已由 import_results 的 _safe_job_id 过闸, 拼不出穿越。
    读不到就回 0.0: 水位不动, 下一趟照旧全量重打 —— 宁可多打一遍也不漏。
    """
    cands = [packs_root(app_dir, cfg) / str(job_id) / "manifest.json"]
    if ws:
        cands.append(Path(ws) / "jobs" / str(job_id) / "request.json")
    for p in cands:
        try:
            if p.is_file():
                got = float(json.loads(p.read_text(encoding="utf-8-sig")).get("watermark") or 0.0)
                if got > 0.0:
                    return got
        except (OSError, ValueError, TypeError):
            continue
    return 0.0


def import_results(app_dir, cfg, job_id="", ws="") -> dict:
    """把 U 盘那边练出来的适配器收进模型池 —— 没练成就照实说没练成。"""
    ws = ws or workspace(cfg)[0]
    if not ws:
        return {"ok": False, "error": "找不到训练工作区(先插好 U 盘)"}, {}
    job_id = str(job_id or "").strip() or newest_job(ws)
    if not job_id:
        return {"ok": False, "error": "%s 里还没有作业" % ws, "workspace": ws}, {}
    if not _safe_job_id(job_id):
        return ({"ok": False,
                 "error": "作业号不合法(只认 YYYYmmdd-HHMMSS, 不接受路径): %r" % job_id[:80],
                 "job": job_id}, {})
    st = out_status(ws, job_id)
    phase = str(st.get("phase") or "")
    if not st:
        return {"ok": False, "error": "还没收到 out\\%s\\status.json —— U 盘那边跑过 "
                                      "run-train.cmd 吗?" % job_id,
                "workspace": ws, "job": job_id}, {}
    entry = {"job": job_id, "at": _now(), "phase": phase,
             "samples": st.get("samples"), "seconds": st.get("seconds"),
             "error": str(st.get("error") or "")[:400]}
    if phase == "trained":
        src_dir = Path(ws) / "out" / job_id
        files, skipped, seen = _import_plan(src_dir, cfg)
        skipped_bytes = sum(int(s.get("bytes") or 0) for s in skipped)
        if not files:
            return ({"ok": False, "error": "status 说练成了, 可 out\\%s 里找不到适配器文件"
                      % job_id, "status": st, "workspace": ws, "job": job_id,
                      "seen_files": int(seen), "skipped": skipped,
                      "skipped_bytes": int(skipped_bytes)}, entry)
        need = sum((src_dir / n).stat().st_size for n in files
                   if _safe_is_file(src_dir / n))
        # 预留来源.txt 那几百字节: 落盘总数和 quota 实测的池用量把的是同一把尺
        ok, why = quota.can_write(app_dir, cfg, "models", need + _IMPORT_NOTE_BYTES)
        if not ok:
            return ({"ok": False, "error": why, "status": st, "workspace": ws,
                     "job": job_id, "need_bytes": int(need),
                     "reserve_bytes": _IMPORT_NOTE_BYTES, "seen_files": int(seen),
                     "skipped": skipped, "skipped_bytes": int(skipped_bytes)}, entry)
        dst = models_root(app_dir) / job_id
        if not _inside(dst, models_root(app_dir)):
            return ({"ok": False, "error": "落点越界, 拒绝写入模型池", "job": job_id}, entry)
        try:
            dst.mkdir(parents=True, exist_ok=True)
            for name in files:
                src = src_dir / name
                if src.is_file():
                    with open(src, "rb") as fin, open(dst / name, "wb") as fout:
                        shutil.copyfileobj(fin, fout)
            (dst / "来源.txt").write_text(
                "job=%s\n取自 %s\n时间 %s\n底座 %s\n样本 %s\n"
                % (job_id, src_dir, _now(), st.get("base_model") or base_model_of(ws),
                   st.get("samples")), encoding="utf-8")
        except OSError as exc:
            return ({"ok": False, "error": "适配器拷不进来: %r" % (exc,), "status": st,
                     "job": job_id, "partial_dir": str(dst), "seen_files": int(seen),
                     "skipped": skipped, "skipped_bytes": int(skipped_bytes)}, entry)
        rot = rotate_adapters(app_dir, cfg)
        landed = 0
        for name in files:
            with contextlib.suppress(OSError):
                landed += (dst / name).stat().st_size
        try:
            note_bytes = (dst / "来源.txt").stat().st_size
        except OSError:
            note_bytes = 0
        entry.update({"adapter": str(dst), "bytes": int(need), "rotated": rot,
                      "landed_bytes": int(landed), "imported": list(files),
                      "skipped": skipped, "skipped_bytes": int(skipped_bytes)})
        # 学成了才算"这批对话已经进过模型": 记下这一包含盖到的对话上界,
        # 下一趟只打这之后新审出来的。失败/awaiting-toolkit 的分支不写 ——
        # 没学会的东西不会被当成学过了。
        entry["dialog_until"] = max(last_dialog_until(app_dir),
                                    job_packed_until(app_dir, cfg, job_id, ws))
        history_append(app_dir, entry)
        note = ("收下了 %s (%s), 旧的一并处理: %s"
                % (", ".join(files), quota.human(need), rot))
        if skipped:
            head = ", ".join("%s %s" % (s["name"], quota.human(s["bytes"]))
                             for s in skipped[:3])
            note += " · 另有 %d 份没进池(%s%s, 共 %s), 都留在 U 盘" % (
                len(skipped), head, "等" if len(skipped) > 3 else "",
                quota.human(skipped_bytes))
        return ({"ok": True, "job": job_id, "adapter_dir": str(dst),
                 "bytes": int(need), "note": note,
                 "rotate": rot, "status": st, "workspace": ws,
                 "imported": list(files), "landed_bytes": int(landed),
                 "source_note_bytes": int(note_bytes), "seen_files": int(seen),
                 "skipped": skipped, "skipped_files": len(skipped),
                 "skipped_bytes": int(skipped_bytes),
                 "quota_note": why}, entry)
    if phase == "awaiting-toolkit":
        entry["honest"] = True
        history_append(app_dir, entry)
        return ({"ok": False, "honest": True, "job": job_id,
                 "error": "数据集备好了(%s 条), 但 U 盘工作区里 trainer.ini 的 "
                          "trainer_cmd 还是空的 —— 这台机器没接上真正的微调工具, "
                          "她没练成, 我也不谎报" % st.get("samples"),
                 "status": st, "workspace": ws}, entry)
    entry["log_tail"] = str(st.get("log_tail") or "")[-600:]
    history_append(app_dir, entry)
    return ({"ok": False, "job": job_id,
             "error": "那边报的是 %s: %s" % (phase or "?", st.get("error") or "没写理由"),
             "status": st, "workspace": ws}, entry)


# ---------------------------------------------------------------- 状态机本体
def preflight(app_dir, cfg) -> dict:
    """启动条件: 学习开关 + CC Switch 路由指向本地(U 盘) + 工作区在 + 额度放得下。"""
    if not bool((cfg or {}).get("study_enabled", True)):
        return {"ok": False, "error": "配置里 study_enabled 是关的, 她不敢自己开工"}
    ok, why = router.gate(cfg, router.MODE_STUDY)
    if not ok:
        return {"ok": False, "error": why, "route": router.status(cfg, router.MODE_STUDY)}
    wsres = ensure_workspace(app_dir, cfg)
    if not wsres.get("ok"):
        return {"ok": False, "error": wsres.get("error")}
    ok2, why2 = quota.can_write(app_dir, cfg, "rawdb", 8 * quota.MB)
    if not ok2:
        return {"ok": False, "error": "原始数据库池放不下索引: %s" % why2}
    ok3, why3 = quota.can_write(app_dir, cfg, "result", quota.MB)
    if not ok3:
        return {"ok": False, "error": "结果池一个字节都放不下: %s" % why3}
    return {"ok": True, "workspace": wsres["workspace"], "ws_note": wsres.get("note"),
            "written": wsres.get("written"), "route": router.status(cfg, router.MODE_STUDY),
            "quota_note": (why2 + " " + why3).strip()}


def run_job(app_dir, cfg, job_id, stop_after="pack", scan=True) -> dict:
    """一趟完整流程(同步版): 状态机线程和 CLI/测试都调它。"""
    res = {"job": job_id, "phases": [], "ok": False}
    try:
        _beat(app_dir, job_id, "preflight", "先看条件")
        pf = preflight(app_dir, cfg)
        res["preflight"] = pf
        res["phases"].append(("preflight", pf.get("ok")))
        if not pf.get("ok"):
            _beat(app_dir, job_id, "error", pf.get("error"), stage="preflight")
            res["error"] = pf.get("error")
            return res
        ws = pf["workspace"]
        out = {"scan": None, "dataset": None, "pack": None}
        if scan:
            _beat(app_dir, job_id, "scan", "只读盘里新增了什么")
            sc = scan_new(app_dir, cfg, job_id, _beat)
            out["scan"] = {k: v for k, v in sc.items() if k != "skip_rows"}
            res["phases"].append(("scan", "error" not in sc))
            if "error" in sc:
                _beat(app_dir, job_id, "error", sc["error"], stage="scan")
                res["error"] = sc["error"]
                return res
            if sc.get("stopped"):
                out["scan"]["stopped"] = sc["stopped"]
        if stop_after == "scan":
            _beat(app_dir, job_id, "done", "只扫描: %s" % json.dumps(
                {"new": sc["new"], "changed": sc["changed"]}, ensure_ascii=False),
                **{"result": out})
            res.update(out); res["ok"] = True
            return res
        _beat(app_dir, job_id, "dataset", "把要学的东西备好")
        ds = build_dataset(app_dir, cfg, job_id, ws, on_beat=_beat,
                           include_local=scan)
        res["phases"].append(("dataset", ds.get("ok")))
        if not ds.get("ok"):
            _beat(app_dir, job_id, "error", ds.get("error"), stage="dataset")
            res["error"] = ds.get("error")
            return res
        if stop_after == "dataset":
            _beat(app_dir, job_id, "done", "数据集 %d 条" % ds["samples"],
                  job_dir=ds["job_dir"])
            res["dataset"] = {k: ds[k] for k in ("job_dir", "samples", "scope", "counts")}
            res["ok"] = True
            return res
        min_s = _int_cfg(cfg, "study_min_samples", 50, 1, 100000)
        if int(ds.get("samples", 0)) < min_s:   # RXH@2026: 起练门槛, 样本太少练了也白练
            _beat(app_dir, job_id, "done",
                  "样本只有 %d 条, 没到起练门槛 %d —— 这轮停在数据集, 不打包不开练"
                  % (ds.get("samples"), min_s),
                  job_dir=ds.get("job_dir"), samples=ds.get("samples"), gate=min_s)
            res["dataset"] = {k: ds[k] for k in ("job_dir", "samples", "scope", "counts")}
            res["gate"] = min_s
            res["ok"] = True
            return res
        _beat(app_dir, job_id, "pack", "打包进结果池")
        pk = pack(app_dir, cfg, job_id, ws, staging_bytes=ds.get("bytes", 0),
                  local_paths=ds.get("local_paths"),
                  scope=str((cfg or {}).get("pack_delete_scope") or "learned_index"))
        res["phases"].append(("pack", pk.get("ok")))
        if not pk.get("ok"):
            _beat(app_dir, job_id, "error", pk.get("error"),
                  stage="pack")
            res["error"] = pk.get("error")
            return res
        out["dataset"] = {k: ds[k] for k in ("job_dir", "samples", "scope", "counts")}
        out["pack"] = {k: pk.get(k) for k in ("zip", "bytes", "sha256", "cleanup")}
        res.update(out)
        _beat(app_dir, job_id, "await_train",
              "数据集 %d 条已就位, 请在 U 盘跑 run-train.cmd %s" % (ds["samples"], job_id),
              job_dir=ds["job_dir"], zip=pk.get("zip"), sha256=pk.get("sha256"),
              samples=ds["samples"], scope=ds["scope"])
        res["ok"] = True
        res["await"] = {"workspace": ws, "job": job_id,
                        "how": os.path.join(ws, "run-train.cmd") + " " + job_id}
        return res
    except _Cancelled:
        _beat(app_dir, job_id, "cancelled", "被中止了")
        res["error"] = "cancelled"
        return res
    except Exception as exc:  # noqa: BLE001 - 学习线程再炸也不能带崩桌宠
        _beat(app_dir, job_id, "error", repr(exc)[:200], stage="crash")
        res["error"] = repr(exc)[:200]
        return res


def start(app_dir, cfg, scan: bool = True) -> dict:
    """手动启动一次定期统一学习(需求书 §5: 只由用户触发, 系统不自作主张)。"""
    with _LOCK:
        th = _CURRENT.get("thread")
        if th is not None and th.is_alive():
            return {"ok": False, "error": "她正在学呢(作业 %s, %s)"
                            % (th.name, _CURRENT.get("phase")), "busy": True}
    if not bool((cfg or {}).get("study_enabled", True)):
        return {"ok": False, "error": "配置里 study_enabled 是关的"}
    job_id = time.strftime("%Y%m%d-%H%M%S")
    _CANCEL.clear()
    t = threading.Thread(target=_worker, name=job_id, daemon=True,
                         args=(app_dir, dict(cfg or {}), job_id, scan))
    with _LOCK:
        _CURRENT["thread"] = t
        _CURRENT["job"] = job_id
    t.start()
    return {"ok": True, "job": job_id, "queued": True}


def _worker(app_dir, cfg, job_id, scan):
    try:
        run_job(app_dir, cfg, job_id, stop_after="pack", scan=scan)
    finally:
        with _LOCK:
            if _CURRENT.get("job") == job_id:
                _CURRENT["thread"] = None


def cancel(app_dir) -> dict:
    _CANCEL.set()
    st = read_state(app_dir)
    return {"ok": True, "asked": st.get("job") or "",
            "note": "已递话, 她会在下一片让路时收手"}


def finish_import(app_dir, cfg, job_id="") -> dict:
    """训练侧回调/手动"收适配器"都走这一个口。"""
    res, entry = import_results(app_dir, cfg, job_id)
    if isinstance(res, dict) and res.get("job"):
        _beat(app_dir, res["job"], "import", res.get("note") or res.get("error") or "",
              import_ok=bool(res.get("ok")))
        if res.get("ok"):
            _beat(app_dir, res["job"], "done", "适配器收进了模型池")
    return res


# ------------------------------------------------------------------ 报状态
def stat(app_dir, cfg) -> str:
    st = read_state(app_dir)
    idx = index_stat(app_dir)
    hist = history(app_dir)
    # RXH@2026 v18: 闸门开着时"扫描范围"读数报学习文件夹, 不报全盘 roots
    return ("study=%s job=%s phase=%s(%s) %s | 索引 %d 条(新增待学 %d) | 学过 %d 次 | 下次%s | 范围%s"
            % ("on" if bool((cfg or {}).get("study_enabled", True)) else "off",
               st.get("job") or "-", PHASE_CN.get(st.get("phase"), st.get("phase") or "idle"),
               st.get("detail") or "还没开过工",
               "心跳" + str(int(time.time() - float(st.get("last_beat") or 0))) + "s前"
               if st.get("last_beat") else "无心跳",
               idx["rows"], idx["new"], len(hist),
               "只打包对话" if scope_for(app_dir, cfg) == "dialog" else "对话+本地新增",
               scope_line(cfg, app_dir)))


def describe(app_dir, cfg) -> str:
    st = read_state(app_dir)
    ws, wswhy = workspace(cfg)
    idx = index_stat(app_dir)
    lines = ["定期统一学习(v17)",
             "  开关: %s   作业: %s   阶段: %s" % (
                 "开" if bool((cfg or {}).get("study_enabled", True)) else "关",
                 st.get("job") or "-", PHASE_CN.get(st.get("phase"), "没在学")),
             "  最近一句: %s" % (st.get("detail") or "还没开过工"),
             "  训练工作区: %s  %s" % (ws or "找不到", wswhy),
             "  扫描范围: %s" % scope_line(cfg, app_dir),          # RXH@2026 v18
             "  本地索引: %d 条, 其中 %d 条还没进过数据集(%s)" % (
                 idx["rows"], idx["new"], quota.human(idx["bytes"])),
             "  打包口径: 第 %d 次 -> %s" % (times_studied(app_dir) + 1, scope_for(app_dir, cfg)),
             "  路由: %s" % router.line(cfg, router.MODE_STUDY)]
    for ln in quota.report_lines(app_dir, cfg)[:2]:
        lines.append("  " + ln)
    hs = history(app_dir)[-3:]
    if hs:
        lines.append("  最近几次:")
        for h in hs:
            lines.append("   - %s %s 样本%s %s%s" % (
                h.get("at"), h.get("job"), h.get("samples"), h.get("phase"),
                (" · " + h["error"][:60]) if h.get("error") else ""))
    tail = skip_tail(app_dir, cfg, 3)
    if tail:
        lines.append("  只读跳过最近几条:")
        for t in tail:
            lines.append("   - " + t[:160])
    return "\n".join(lines)


def ipc(app_dir, cfg, body: str) -> str:
    """IPC 的 STUDY 子命令都从这儿分。"""
    verb, _, rest = (body or "").strip().partition(" ")
    verb = verb.lower()
    if verb in ("", "stat", "status"):
        return stat(app_dir, cfg)
    if verb == "describe":
        return describe(app_dir, cfg).replace("\n", " / ")
    if verb == "start":
        r = start(app_dir, cfg, scan="noscans" not in rest.casefold())
        return ("STUDY QUEUED " + r["job"]) if r.get("ok") else ("STUDY NO " + r.get("error", "?"))
    if verb == "cancel":
        return "STUDY " + json.dumps(cancel(app_dir), ensure_ascii=False)
    if verb == "import":
        r = finish_import(app_dir, cfg, rest.strip())
        return ("STUDY IMPORTED " + str(r.get("note") or r.get("adapter_dir"))) if r.get("ok") \
            else ("STUDY IMPORT-NO " + str(r.get("error") or "?"))
    if verb == "scan":
        sc = scan_new(app_dir, cfg, "cli-scan", _beat)
        return "STUDY SCAN " + json.dumps(
            {k: sc.get(k) for k in ("entries", "new", "changed", "excerpts",
                                    "skipped", "stopped", "scope_gate")},
            ensure_ascii=False)
    if verb == "ws":
        return "STUDY WS " + json.dumps(ensure_workspace(app_dir, cfg), ensure_ascii=False)
    return "?"


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.stdout.reconfigure(encoding="utf-8")
    import launcher as L
    cfg = L.load_settings()
    action = (sys.argv[1] if len(sys.argv) > 1 else "stat")
    if action == "stat":
        print(stat(L.APP_DIR, cfg))
    elif action == "describe":
        print(describe(L.APP_DIR, cfg))
    elif action == "ws":
        print(json.dumps(ensure_workspace(L.APP_DIR, cfg), ensure_ascii=False, indent=1))
    elif action == "scan":
        print(json.dumps(scan_new(L.APP_DIR, cfg, "cli"), ensure_ascii=False, indent=1))
    elif action == "dataset":
        ws = workspace(cfg)[0]
        print(json.dumps(build_dataset(L.APP_DIR, cfg, "cli-%d" % int(time.time()), ws),
                         ensure_ascii=False, indent=1))
    elif action == "import":
        print(json.dumps(finish_import(L.APP_DIR, cfg, sys.argv[2] if len(sys.argv) > 2 else ""),
                         ensure_ascii=False, indent=1))
    else:
        print(__doc__)