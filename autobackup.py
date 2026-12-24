# -*- coding: utf-8 -*-
"""千小姐桌宠 · 收件夹自动定期备份 · RXH@2026 v21

RXH@2026 v21 —— 本文件是 v21 迭代整体新增的模块, 内部每一段新增代码都带 `RXH@2026 v21` 水印注释。

它做什么
    看门狗(watchdog.py)每 CHECK_SEC 秒巡检一轮, 顺手调用 run_if_due(cfg):
      * 开关关闭 / 周期未到 -> 返回 None, 代价只有"读一个几十字节的标记文件"(近乎零成本);
      * 到期 -> 把 <app_dir>/study 与学习收件夹 <app_dir>/<learn_inbox_dir>(默认"学习文件")
        各拷一份快照到 <目的地>/study-YYYYmmdd-HHMMSS/ 目录下, 返回一行中文结果摘要。
    目的地默认 <app_dir>/_auto-backups; 冻结版(exe)且调用方未显式给 app_dir 时才优先用
    exe 同级目录的上一级, 写不进去再退回 app_dir 下同名目录; 显式传入 app_dir 一律严格
    以它为根。也可用 cfg["study_backup_dir"] 显式指定。保留策略 study_backup_keep
    (默认 5)只删目的地根下以 "study-" 开头的目录, 其它文件与目录一概不碰。

纪律
    * 纯 Python 标准库; 不 import tkinter / PIL; import 阶段不写盘、不做重活。
    * run_if_due / status_line 任何情况下都不向外抛异常: 失败只返回以"失败"开头的中文行。
    * 标记文件 <app_dir>/pet.backup.json: {"last_run_epoch": <float>, "last_msg": <str>}。
"""
from __future__ import annotations

# RXH@2026 v21: 以下 import 全部是标准库, 且本模块在 import 阶段只算常量, 不读写任何文件。
import contextlib
import json
import math
import os
import shutil
import sys
import time
from pathlib import Path

# RXH@2026 v21: 只借 launcher 的路径常量(APP_DIR); 导不到就用本文件同级/exe 同级兜底。
try:
    import launcher as _L
except Exception:  # noqa: BLE001 - autobackup 必须能在任何环境里独立加载
    _L = None

MARK_NAME = "pet.backup.json"          # RXH@2026 v21: 上次运行标记(周期判断 + doctor 展示都靠它)
SNAP_PREFIX = "study-"                 # RXH@2026 v21: 快照目录前缀, 保留策略只认这个前缀
DEFAULT_INBOX = "学习文件"              # RXH@2026 v21: 学习收件夹默认名(与 launcher.DEFAULTS 一致)
DEFAULT_INTERVAL_HOURS = 24.0          # RXH@2026 v21: 默认一天一备
DEFAULT_KEEP = 5                       # RXH@2026 v21: 默认留最近 5 份
DEFAULT_DEST_NAME = "_auto-backups"    # RXH@2026 v21: 默认目的地目录名
_EXCLUDE_DIRS = ("__pycache__", ".git", ".ipynb_checkpoints")   # RXH@2026 v21: 跳过的目录名
_EXCLUDE_SUFFIX = (".pyc", ".pyo")     # RXH@2026 v21: 跳过的文件后缀
# RXH@2026 v28: 快照/备份绝不带走配置与国密主密钥 —— 这两样一外泄等于把钥匙和锁一起搬走。
_SECRET_NAMES = ("settings.json", "gm_master.dpapi", "chat_history.json",
                 ".dpapi", ".pem", "id_rsa", ".kdbx", "credentials", "auth.json")
# RXH@2026 v31: 导出包再兜一层 —— 文件名里带这些字样的, 不当"可导出的文本"
_SECRET_WORDS = ("api_key", "apikey", "secret", "token", "password", "passwd",
                 "master", "cookie", "private", "credential", "gm_")


# ------------------------------------------------------------------ RXH@2026 v21: 取值兜底小工具
def _now_ts(now) -> float:
    """RXH@2026 v21: 把注入时间(测试用, 便于假造"到期")规整成 float 秒; 拿不到就用当前时间。"""
    try:
        if now is None:
            return time.time()
        if isinstance(now, bool):
            return time.time()
        if not isinstance(now, (int, float)) and hasattr(now, "timestamp"):
            return float(now.timestamp())
        return float(now)
    except Exception:  # noqa: BLE001
        return time.time()


def _bool_cfg(cfg, key, default: bool) -> bool:
    """RXH@2026 v21: 开关容错 —— 也吃 "false"/"关"/"off" 这类字符串写法。"""
    raw = (cfg or {}).get(key, default)
    if isinstance(raw, str):
        t = raw.strip().lower()
        if t in ("1", "true", "yes", "on", "开", "是", "enabled"):
            return True
        if t in ("0", "false", "no", "off", "关", "否", "disabled"):
            return False
        return default
    try:
        return bool(raw)
    except Exception:  # noqa: BLE001
        return default


def _num_cfg(cfg, key, default: float, lo: float, hi: float) -> float:
    """RXH@2026 v21: 数值容错(float/str/None/NaN 都吃), 再硬夹进 [lo, hi], 绝不让坏配置闯祸。"""
    raw = (cfg or {}).get(key, default)
    val = None
    for attempt in (raw, str(raw).strip()):
        try:
            val = float(attempt)
            break
        except (TypeError, ValueError):
            val = None
    if val is None or math.isnan(val) or math.isinf(val):
        val = float(default)
    return min(max(val, float(lo)), float(hi))


def _human(nbytes) -> str:
    """RXH@2026 v21: 字节数转人话(4.8MB / 12KB / 903 B)。"""
    try:
        n = float(nbytes)
    except (TypeError, ValueError):
        return "?"
    if n < 1024.0:
        return "%d B" % max(0, int(n))
    units = ("KB", "MB", "GB", "TB")
    v = n / 1024.0
    for u in units:
        if v < 1024.0 or u == units[-1]:
            if v < 10.0:
                return "%.1f%s" % (v, u)
            return "%d%s" % (int(round(v)), u)
        v /= 1024.0
    return "%d%s" % (int(round(v)), units[-1])


def _rel_display(path, base) -> str:
    """RXH@2026 v21: 日志里能短则短 —— 在 app_dir 底下就显示相对路径, 否则显示绝对路径。"""
    try:
        rp = os.path.relpath(str(path), str(base))
        if not rp.startswith(".."):
            return rp
    except (ValueError, OSError):
        pass
    return str(path)


# ------------------------------------------------------------------ RXH@2026 v21: 标记文件读写
def _app_dir(app_dir=None):
    """RXH@2026 v21: 桌宠根目录。默认取 launcher.APP_DIR, 拿不到就用自身/exe 同级兜底。"""
    if app_dir is not None and str(app_dir).strip():
        return Path(str(app_dir))
    try:
        if _L is not None:
            return Path(str(_L.APP_DIR))
    except Exception:  # noqa: BLE001
        pass
    if getattr(sys, "frozen", False):
        try:
            return Path(sys.executable).resolve().parent
        except Exception:  # noqa: BLE001
            pass
    return Path(__file__).resolve().parent


def _mark_path(app_dir):
    """RXH@2026 v21: 标记文件路径(纯算路径, 不碰磁盘)。"""
    return Path(str(app_dir)) / MARK_NAME


def _read_mark(path):
    """RXH@2026 v21: 读标记 -> dict; 不存在/坏了/读不动一律 None(视作"从未备份")。"""
    try:
        with open(str(path), "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - FileNotFoundError 是这里最常见的一种
        return None


def _mark_epoch(data):
    """RXH@2026 v21: 从标记里取上次运行时间戳; 取不到返回 None。"""
    try:
        return float((data or {}).get("last_run_epoch"))
    except (TypeError, ValueError):
        return None


def _write_mark(path, ts, msg) -> None:
    """RXH@2026 v21: 原子写标记(临时文件 + replace), 失败静默 —— 标记丢了就只是多备一次。"""
    try:
        tmp = Path(str(path) + ".tmp")
        with open(str(tmp), "w", encoding="utf-8") as fh:
            json.dump({"last_run_epoch": float(ts), "last_msg": str(msg)},
                      fh, ensure_ascii=False)
            fh.flush()
        os.replace(str(tmp), str(path))
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ RXH@2026 v21: 备份源 / 目的地
def _sources(cfg, base):
    """RXH@2026 v21: 要备哪两个收件夹(存在才备, 不存在跳过; 同名同目录不重复备)。"""
    out = []
    study = Path(str(base)) / "study"
    try:
        if study.is_dir():
            out.append(("study", study))
    except OSError:
        pass
    name = str((cfg or {}).get("learn_inbox_dir") or "").strip() or DEFAULT_INBOX
    inbox = Path(str(base)) / name
    try:
        ok = inbox.is_dir()
    except OSError:
        ok = False
    if ok:
        same = (name == "study")
        with contextlib.suppress(OSError):
            same = same or (inbox.resolve() == study.resolve())
        if not same:
            out.append((name, inbox))
    return out


def _default_dest(base, explicit=False):
    """RXH@2026 v21-fix: 冻结版只有在调用方未显式传 app_dir 时才优先 exe 同级目录的上一级;
    显式传了 app_dir 就严格以它为根(与 router.active_stamp 同一契约口径, 保证自检在
    装后 frozen 环境里仍落在临时目录, 不再误写到 %TEMP% 上级)。"""
    b = Path(str(base))
    if getattr(sys, "frozen", False) and not explicit:
        return b.parent / DEFAULT_DEST_NAME, b / DEFAULT_DEST_NAME
    return b / DEFAULT_DEST_NAME, None


def _dest_candidates(cfg, base, explicit=False):
    """RXH@2026 v21: 目的地尝试顺序: 用户显式指定 -> 默认主目录 -> 兜底(app_dir 下同名)。
    RXH@2026 v21-fix: explicit=调用方显式给了 app_dir, 默认目的地不再走 exe 上级。"""
    raw = str((cfg or {}).get("study_backup_dir") or "").strip()
    cands = []
    if raw:
        p = Path(os.path.expanduser(raw))
        if not p.is_absolute():
            p = Path(str(base)) / p
        cands.append(p)
    primary, fallback = _default_dest(base, explicit)
    for c in (primary, fallback):
        if c is None:
            continue
        if not any(os.path.normcase(str(c)) == os.path.normcase(str(x)) for x in cands):
            cands.append(c)
    return cands


def _ignore(_directory, names):
    """RXH@2026 v21: copytree 的过滤器 —— 跳 __pycache__、*.pyc、以 . 开头的临时文件/目录。"""
    skip = []
    for n in names or ():
        if not n:
            continue
        low = n.lower()
        if low.startswith(".") or n in _EXCLUDE_DIRS or low.endswith(_EXCLUDE_SUFFIX):
            skip.append(n)
            continue
        # RXH@2026 v28: 命中凭据特征一律不进快照(写死, 没有开关能放开)
        if any(x in low for x in _SECRET_NAMES) or low.endswith(".bak"):
            skip.append(n)
    return skip


def _stat_tree(path):
    """RXH@2026 v21: 数一份快照里到底有多少个文件、多少字节(以落地结果为准)。"""
    files = 0
    total = 0
    try:
        for root, _dirs, names in os.walk(str(path)):
            for nm in names:
                fp = os.path.join(root, nm)
                try:
                    if os.path.islink(fp) or not os.path.isfile(fp):
                        continue
                    total += os.path.getsize(fp)
                    files += 1
                except OSError:
                    continue
    except OSError:
        pass
    return files, total


def _unique_snap_dir(dest, stamp):
    """RXH@2026 v21: 同一秒被催两次(改配置/时钟抖动)时加 -2/-3 后缀, 绝不覆盖旧快照。"""
    cand = Path(str(dest)) / stamp
    n = 1
    while True:
        try:
            if not cand.exists():
                return cand
        except OSError:
            return cand
        n += 1
        cand = Path(str(dest)) / ("%s%d" % (stamp, n))


def _prune(dest, keep):
    """RXH@2026 v21: 保留策略 —— 只看目的地根下 "study-" 前缀的目录, 名字排序留最近 keep 份。

    安全绳: 不递归进别的目录、不碰任何非 study- 前缀的条目(文件/目录一律原样留着)。
    """
    removed = []
    cands = []
    try:
        entries = os.listdir(str(dest))
    except OSError:
        return removed
    for entry in entries:
        if not str(entry).startswith(SNAP_PREFIX):
            continue
        full = Path(str(dest)) / str(entry)
        try:
            if full.is_dir():
                cands.append(full)
        except OSError:
            continue
    cands.sort(key=lambda p: str(p).lower())
    keep = int(keep)
    if keep >= 0 and len(cands) > keep:
        for old in cands[: len(cands) - keep]:
            try:
                shutil.rmtree(str(old), ignore_errors=True)
                if not old.exists():
                    removed.append(str(old))
            except OSError:
                continue
    return removed


def _do_backup(cfg, base, ts, explicit=False):
    """RXH@2026 v21: 真正动手备份, 返回一行中文摘要; 这里绝不抛异常(调用方还有最后一道网)。
    RXH@2026 v21-fix: explicit 决定默认目的地是否允许逃逸到 exe 上级目录。"""
    srcs = _sources(cfg, base)
    if not srcs:
        # RXH@2026 v21: 一个源都没有时不算失败, 只给一句人话(目录名比 relpath 的 "." 好读)
        _disp = Path(str(base)).name or str(base)
        return ("没有可备份内容: 目录 %s 下 study 与收件夹都不存在, 本次跳过" % _disp)
    stamp = time.strftime(SNAP_PREFIX + "%Y%m%d-%H%M%S", time.localtime(ts))
    snap = None
    dest_used = None
    for cand in _dest_candidates(cfg, base, explicit):
        try:
            os.makedirs(str(cand), exist_ok=True)
            probe = _unique_snap_dir(cand, stamp)
            os.makedirs(str(probe))
            snap = probe
            dest_used = cand
            break
        except Exception:  # noqa: BLE001 - 这个目的地写不动(只读/无权/满)就换下一个
            continue
    if snap is None:
        return "失败: 备份目的地写不进去 (%s)" % " / ".join(
            [str(c) for c in _dest_candidates(cfg, base, explicit)])
    done = []
    failed = []
    for label, src in srcs:
        target = Path(str(snap)) / label
        try:
            shutil.copytree(str(src), str(target), ignore=_ignore)
            cnt, nbytes = _stat_tree(target)
            done.append("%s(%d 文件/%s)" % (label, cnt, _human(nbytes)))
        except Exception as exc:  # noqa: BLE001 - 一个源失败不拖累另一个源
            failed.append("%s(%r)" % (label, exc))
    if not done:
        with contextlib.suppress(OSError):
            shutil.rmtree(str(snap), ignore_errors=True)
        return "失败: 自动备份一个文件都没拷成 -> " + "、".join(failed)
    keep = int(_num_cfg(cfg, "study_backup_keep", DEFAULT_KEEP, 1, 30))
    removed = _prune(dest_used, keep)
    parts = ["已备份 " + " + ".join(done), "-> " + _rel_display(snap, base)]
    if removed:
        parts.append("(清理旧快照 %d 份, 保留 %d 份)" % (len(removed), keep))
    if failed:
        parts.append("注意: " + "、".join(failed))
    return " ".join(parts)


# ------------------------------------------------------------------ RXH@2026 v21: 对外两个入口
def run_if_due(cfg, now=None, app_dir=None):
    """RXH@2026 v21: 看门狗每轮都调的入口。

    返回: None = 未到周期/开关关(近乎零成本); 否则一行中文结果摘要(出错时以"失败"开头)。
    承诺: 绝不抛异常 —— 看门狗循环里调它, 任何情况都不能把守护本身带崩。
    """
    try:
        cfg = cfg if isinstance(cfg, dict) else {}
        if not _bool_cfg(cfg, "study_backup_enabled", True):
            return None                    # 开关关了: 连标记文件都不用读
        base = _app_dir(app_dir)
        t = _now_ts(now)
        hours = _num_cfg(cfg, "study_backup_interval_hours",
                         DEFAULT_INTERVAL_HOURS, 1, 168)
        prev = _read_mark(_mark_path(base))
        last = _mark_epoch(prev)
        if last is not None:
            gap = t - last
            # 0 <= gap < 周期 => 还没到期, 直接返回(这就是"未到期近乎零成本"的那条快路径)
            if 0.0 <= gap < hours * 3600.0:
                return None
        # RXH@2026 v21-fix: 显式传 app_dir => 严格以它为根(自检/工具调用不再被 frozen 分支劫走)
        explicit = app_dir is not None and str(app_dir).strip() != ""
        msg = _do_backup(cfg, base, t, explicit)
        # 成功失败都记一笔: 否则目的地坏了的时候, 看门狗每 3 秒就会去撞一次墙
        _write_mark(_mark_path(base), t, msg)
        return msg
    except Exception as exc:  # noqa: BLE001
        try:
            return "失败: 自动备份异常 " + repr(exc)
        except Exception:  # noqa: BLE001
            return "失败: 自动备份异常"


def status_line(cfg, app_dir=None):
    """RXH@2026 v21: 给 --doctor 用的一行中文状态; 任何情况下都不抛, 最差返回一句说明文本。"""
    try:
        cfg = cfg if isinstance(cfg, dict) else {}
        base = _app_dir(app_dir)
        enabled = _bool_cfg(cfg, "study_backup_enabled", True)
        hours = _num_cfg(cfg, "study_backup_interval_hours", DEFAULT_INTERVAL_HOURS, 1, 168)
        keep = int(_num_cfg(cfg, "study_backup_keep", DEFAULT_KEEP, 1, 30))
        prev = _read_mark(_mark_path(base))
        last = _mark_epoch(prev)
        t = time.time()
        if prev is None:
            last_txt = "从未自动备份"
        elif last is None:
            last_txt = "标记时间不可读"
        else:
            try:
                last_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(last))
            except (ValueError, OSError):
                last_txt = "标记时间异常"
        if not enabled:
            next_txt = "下次=开关已关"
        elif last is None:
            next_txt = "下次=到点即备"
        else:
            left = hours * 3600.0 - (t - last)
            if left <= 0.0:
                next_txt = "下次=已到期待触发"
            elif left >= 3600.0:
                next_txt = "下次≈%.1fh后" % (left / 3600.0)
            else:
                next_txt = "下次≈%dmin后" % max(1, int(round(left / 60.0)))
        last_msg = str((prev or {}).get("last_msg") or "").strip()
        if len(last_msg) > 90:
            last_msg = last_msg[:90] + "..."
        res_txt = ("结果=" + last_msg) if last_msg else "结果=无"
        explicit = app_dir is not None and str(app_dir).strip() != ""  # RXH@2026 v21-fix
        cands = _dest_candidates(cfg, base, explicit)
        dest = cands[0] if cands else "?"
        return ("开关=%s 周期=%sh 保留=%d份 上次=%s %s %s 目的地=%s"
                % ("开" if enabled else "关",
                   ("%g" % hours), keep, last_txt, res_txt, next_txt,
                   _rel_display(dest, base)))
    except Exception as exc:  # noqa: BLE001
        try:
            return "自动备份状态读取失败 " + repr(exc)
        except Exception:  # noqa: BLE001
            return "自动备份状态读取失败"


# ------------------------------------------------------------------ 数据导出(RXH@2026 v31)
EXPORT_EXTS = (".txt", ".json")
EXPORT_MAX_FILES = 400
EXPORT_MAX_BYTES = 64 * 1024 * 1024


def _secretish(name: str) -> bool:
    """这文件该不该躲开导出: 名字撞进 _SECRET_NAMES 就不带走。"""
    try:
        n = str(name or "").lower()
        for bad in _SECRET_NAMES:
            if str(bad).lower() in n:
                return True
        for bad in _SECRET_WORDS:               # RXH@2026 v31
            if bad in n:
                return True
    except Exception:
        return True
    return False


def export_pack(app_dir=None, now=None) -> str:
    """把桌宠目录里的 TXT/JSON 一次性打包带走(RXH@2026 v31)。

    只读不改: 一个字节都不动原文件; 配置/密钥/对话历史一概要躲开;
    文件数与总字节都封顶, 备份目录和缓存目录不参与。成功回 zip 路径, 失败回一句人话。
    """
    try:
        import zipfile
        base = Path(str(_app_dir(app_dir)))
        stamp = _now_ts(now)
        t = time.localtime(stamp)
        name = "%s-%04d%02d%02d-%02d%02d%02d.zip" % (
            chr(0x5343) + chr(0x5c0f) + chr(0x59d3),   # 千小姐
            t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)
        out = base / name
        skip_dirs = set(_EXCLUDE_DIRS) | {str(DEFAULT_DEST_NAME)}
        files = []
        total = 0
        for root, dirs, names in os.walk(str(base)):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for nm in names:
                low = str(nm).lower()
                if not low.endswith(EXPORT_EXTS) or low.endswith(".zip"):
                    continue
                if _secretish(nm):
                    continue
                fp = Path(root) / nm
                try:
                    sz = int(fp.stat().st_size)
                except Exception:
                    continue
                if total + sz > EXPORT_MAX_BYTES:
                    continue
                files.append((fp, sz))
                total += sz
                if len(files) >= EXPORT_MAX_FILES:
                    break
            if len(files) >= EXPORT_MAX_FILES:
                break
        if not files:
            return "ERR 没有能导出的文本文件"
        with zipfile.ZipFile(str(out), "w", zipfile.ZIP_DEFLATED) as zf:
            for fp, _sz in files:
                try:
                    zf.write(str(fp), _rel_display(fp, base))
                except Exception:
                    pass
        return "OK %s|%d个文件|%s" % (str(out), len(files), _human(total))
    except Exception as exc:
        return "ERR %r" % (exc,)


if __name__ == "__main__":  # RXH@2026 v21: 手工自查 —— 默认只打印状态, 加 --run 才真的备一次
    import argparse

    _ap = argparse.ArgumentParser(description="千小姐桌宠 · 收件夹自动备份 (RXH@2026 v21)")
    _ap.add_argument("--run", action="store_true", help="无视周期, 立刻备份一次")
    _ap.add_argument("--dir", default=None, help="指定 app_dir(默认取 launcher.APP_DIR)")
    _args = _ap.parse_args()
    if _args.run:
        print(run_if_due({"study_backup_interval_hours": 1}, now=None, app_dir=_args.dir))
    else:
        print(status_line({}, app_dir=_args.dir))
