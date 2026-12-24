# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""空间配额与压缩(v17) —— 需求书 §2 / §7 的「300MB 三池」落地。

口径:
  * 桌宠**自己产生的运行数据**全放在桌宠文件夹下级的 `study\\` 里, 分三个池:
        模型预留  study\\models   (LoRA 适配器这类学习产物, 不写回 U 盘)
        原始数据库 study\\data     (SQLite 记忆库/本地索引/待学习数据)
        结果库    study\\result   (打包 zip、日志、临时处理结果)
    外加一个不构成池的 `study\\conf`(几 KB 的状态文件), 记账记到原始数据库池里。
  * settings.json / 对话日志 / 学习档案这些"她的本体"照旧躺在桌宠文件夹根上 ——
    那是 v1~v16 一直的规矩(需求书 §8: 与原有功能冲突的部分以原功能为准), 它们
    合起来几十 KB, 也一并计入原始数据库池。
  * exe 和 _internal 是**打包产物**, 不是"桌宠运行产生的文件", 默认不计额度;
    面板里把两个口径并排列出来(口径A 运行数据 / 口径B 整个文件夹), 不含糊。
  * U 盘上的模型和 `桌宠训练专用` 工作区不计入这 300MB(需求书 §2 末句)。

压缩(§7 的压缩清单)只碰 study\\ 里和桌宠自己备份里的东西:
  日志 / 旧适配器 / 已学完的对话备份 / 历史打包中间产物。
压完必须能解压回来(hash 对得上)才算数, 对不上就删掉 .gz 回滚, 原件一个字节不动。
用户本地盘上的原始文件永远不在这儿被写 —— 这个模块连那个路径都不接受。
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import os
import re
import shutil
import time
from pathlib import Path

POOL_MODELS = "models"
POOL_RAW = "rawdb"
POOL_RESULT = "result"
POOL_CN = {POOL_MODELS: "模型预留", POOL_RAW: "原始数据库", POOL_RESULT: "结果库"}
# 池名 -> study\ 下的实际目录名。池的"代号"和磁盘目录名不必同名, 但必须只有一处映射:
#   rawdb(原始数据库池) 落在 study\data —— memorydb / review / study 的本地索引都写在那儿,
#   这是 v17 早期定下的既有布局(§8: 与原有功能冲突的以原功能为准), 所以改映射不改目录。
POOL_DIRS = {POOL_MODELS: "models", POOL_RAW: "data", POOL_RESULT: "result"}
CONF_SUBDIR = "conf"            # 几 KB 的状态/配置文件, 不单独成池, 记账记到原始数据库池
SUBDIRS = ("models", "data", "result", "conf")
DEFAULT_TOTAL_MB = 370
DEFAULT_POOLS = {POOL_MODELS: 150, POOL_RAW: 120, POOL_RESULT: 100}
MB = 1024 * 1024

# 可压缩清单: key -> (中文名, 默认压缩级别)
COMPRESS_KINDS = {
    "logs": ("日志(pet.log / install.log / study 里的日志)", 9),
    "old_adapters": ("旧版 LoRA 适配器(只留最近几份)", 9),
    "learned_dialogs": ("已学完的对话备份(千小姐对话日志.备份-*.txt)", 9),
    "pack_intermediates": ("历史打包产物里超过 N 天的 zip 旁路文件", 6),
}


# ------------------------------------------------------------------ 小工具
def _int_cfg(cfg, key, default, lo, hi):
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def list_cfg(cfg, key, default):
    """名单类配置的唯一口径(v18.2 收拢): 逗号/分号/顿号/空白拆, 全不填才回默认, 值不 casefold。

    另外三份是**故意不一样**的, 别并进这里:
      tempai._list_cfg  把值 casefold 成小写(比对用);
      router._list_cfg  「配成空串」也算没配 -> 回默认;
      pokeai._list_cfg  「配成空」= 一个都不带(面板全不勾的口径)。
    """
    raw = (cfg or {}).get(key)
    if isinstance(raw, str):
        raw = re.split(r"[,;、\s]+", raw)
    if not isinstance(raw, (list, tuple)):
        return list(default)
    out = [str(x).strip() for x in raw if str(x).strip()]
    return out or list(default)


_list_cfg = list_cfg    # 老名字保留: 自检测试和本模块内部调用都还认它


def study_dir(app_dir) -> Path:
    return Path(app_dir) / "study"


def pool_dir(app_dir, pool: str) -> Path:
    r"""池代号 -> 实际目录(全模块只有这一个口径, 别处不要再拼 study\xxx)。"""
    return study_dir(app_dir) / POOL_DIRS.get(pool, CONF_SUBDIR)


def conf_dir(app_dir) -> Path:
    return study_dir(app_dir) / CONF_SUBDIR


def packs_dir(app_dir, cfg=None) -> Path:
    """结果库里放学习包 zip 的那个子目录(面板 pack_out_dir 可改)。

    全项目只有这一处口径: quota 挑压缩候选和 study 往外写包都走这儿,
    免得改了面板里的子目录名之后一边压错了地方一边还往老地方写。
    """
    raw = str((cfg or {}).get("pack_out_dir") or "packs")
    sub = raw.strip("\\/. ")
    base = pool_dir(app_dir, POOL_RESULT)
    # 子目录名只准是单层安全名: 带分隔符/盘符/穿越/通配的一律回落默认 packs,
    # 再用 resolve() 兜一层(junction 也算) —— 面板填什么都不可能写到 result 池外。
    if (not sub or sub != Path(sub).name or re.search('[:*?"<>|\\/]', sub)
            or ".." in sub or sub.startswith(".")):
        return base / "packs"
    out = base / sub
    try:
        if not out.resolve().is_relative_to(base.resolve()):
            return base / "packs"
    except (OSError, ValueError):
        return base / "packs"
    return out


def ensure(app_dir, cfg=None) -> dict:
    """建齐 study\\{models,data,result,conf}; 建不动也不抛。"""
    out = {}
    base = study_dir(app_dir)
    with contextlib.suppress(OSError):
        base.mkdir(parents=True, exist_ok=True)
    for name in SUBDIRS:
        p = base / name
        with contextlib.suppress(OSError):
            p.mkdir(parents=True, exist_ok=True)
        out[name] = p
    return out


# ------------------------------------------------------------------ 额度
def limits(cfg) -> dict:
    total = _int_cfg(cfg, "space_total_mb", DEFAULT_TOTAL_MB, 50, 100000)
    per = {}
    for pool, default in DEFAULT_POOLS.items():
        per[pool] = _int_cfg(cfg, "space_%s_mb" % pool, default, 0, total)
    s = sum(per.values())
    if s > total:                       # 三池之和不许超过总额度: 按比例压回去
        factor = total / float(s)
        for pool in per:
            per[pool] = int(per[pool] * factor)
    return {"total_mb": total, "pools": per, "sum_mb": sum(per.values())}


def _du(path: Path) -> tuple:
    total, files = 0, 0
    try:
        if path.is_file():
            return path.stat().st_size, 1
        for root, _dirs, names in os.walk(path):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(root, n))
                    files += 1
                except OSError:
                    continue
    except OSError:
        return 0, 0
    return total, files


def own_root_files(app_dir) -> tuple:
    """桌宠文件夹根上那些"她自己的东西"(设置/记忆 TXT/日志/素材之外可数)。"""
    keep_re = re.compile(r"^(settings\.json|chat_history\.json|pet\..*|install\.log|千小姐.*"
                         r"\.(txt|json))$")
    total, files = 0, 0
    for p in Path(app_dir).iterdir() if Path(app_dir).is_dir() else []:
        try:
            if p.is_file() and keep_re.match(p.name):
                total += p.stat().st_size
                files += 1
        except OSError:
            continue
    return total, files


def usage(app_dir, cfg) -> dict:
    """三个池各用了多少 + 告警位。"""
    lim = limits(cfg)
    warn = _int_cfg(cfg, "space_warn_percent", 80, 1, 100)
    alarm = max(warn, _int_cfg(cfg, "space_alarm_percent", 95, 1, 100))
    pools = {}
    root_bytes, root_files = own_root_files(app_dir)
    for pool in POOL_CN:
        used, files = _du(pool_dir(app_dir, pool))
        if pool == POOL_RAW:
            conf_used, conf_files = _du(conf_dir(app_dir))
            used += root_bytes + conf_used
            files += root_files + conf_files
        cap = lim["pools"][pool] * MB
        pct = (100.0 * used / cap) if cap else 0.0
        pools[pool] = {"used_bytes": used, "files": files, "cap_mb": lim["pools"][pool],
                       "percent": round(pct, 1),
                       "warn": pct >= warn, "alarm": pct >= alarm}
    total_used = sum(v["used_bytes"] for v in pools.values())
    total_cap = lim["total_mb"] * MB
    out = {"pools": pools, "limits": lim, "total_used_bytes": total_used,
           "total_cap_mb": lim["total_mb"],
           "total_percent": round(100.0 * total_used / total_cap, 1) if total_cap else 0.0,
           "warn_percent": warn, "alarm_percent": alarm,
           "state": ("alarm" if total_used >= total_cap * alarm / 100.0 else
                     "warn" if total_used >= total_cap * warn / 100.0 else "ok")}
    # 口径 B: 整个桌宠文件夹(含 exe + _internal), 只是给用户看个实情
    b_bytes, b_files = _du(Path(app_dir))
    out["footprint_bytes"], out["footprint_files"] = b_bytes, b_files
    return out


def can_write(app_dir, cfg, pool: str, need_bytes: int) -> tuple:
    """要不要落这个文件: (放得下吗, 放不下/告警的话)。超池就一口回绝。"""
    if pool not in POOL_CN:
        pool = POOL_RAW
    u = usage(app_dir, cfg)
    p = u["pools"][pool]
    cap = p["cap_mb"] * MB
    if need_bytes > cap:
        return False, ("这一份要 %s, 比「%s」整个池的额度 %dMB 还大 —— 先在面板里调额度"
                       % (human(int(need_bytes)), POOL_CN[pool], p["cap_mb"]))
    if p["used_bytes"] + need_bytes > cap:
        return False, ("「%s」池只剩 %s, 这份要 %s —— 压缩旧文件或调大额度再来"
                       % (POOL_CN[pool], human(cap - p["used_bytes"]), human(need_bytes)))
    if p["alarm"]:
        return True, ("「%s」池已经用到 %d%%, 学完记得清一清"
                      % (POOL_CN[pool], p["percent"]))
    return True, ""


def human(n) -> str:
    n = float(n or 0)
    for unit, div in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= div:
            return "%.1f%s" % (n / div, unit)
    return "%d B" % int(n)


def report_lines(app_dir, cfg) -> list:
    u = usage(app_dir, cfg)
    out = ["总额度 %dMB(口径A: 只算桌宠自己产生的运行数据) 已用 %s (%.1f%%) [%s]"
           % (u["total_cap_mb"], human(u["total_used_bytes"]), u["total_percent"], u["state"])]
    for pool in POOL_CN:
        p = u["pools"][pool]
        mark = "!!" if p["alarm"] else ("!" if p["warn"] else "")
        # 正常态一个字都不加(输出与旧版逐字节相同), 只在 warn/alarm 时行首挂标记
        out.append(" %s%s%s: %s / %dMB (%.1f%%, %d 个文件)"
                   % (mark, POOL_CN[pool], " " * max(1, 6 - len(POOL_CN[pool]) // 2),
                      human(p["used_bytes"]), p["cap_mb"], p["percent"], p["files"]))
        out.append("   [" + "#" * min(40, int(p["percent"] / 2.5)) +
                   "-" * max(0, 40 - int(p["percent"] / 2.5)) + "]")
    out.append("口径B: 整个桌宠文件夹 %s / %d 个文件(exe 和 _internal 是打包产物, 不计额度)"
               % (human(u["footprint_bytes"]), u["footprint_files"]))
    out.append("三池额度之和 %dMB / 总额度 %dMB"
               % (u["limits"]["sum_mb"], u["limits"]["total_mb"]))
    return out


# ------------------------------------------------------------------ 压缩
def _sha(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_gz(gz_path, origin_sha) -> bool:
    """解压回来 hash 必须和原件一致, 不然算失败。"""
    try:
        h = hashlib.sha256()
        with gzip.open(gz_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest() == origin_sha
    except (OSError, ValueError):
        return False


def compress_file(path, level: int = 9) -> tuple:
    """压成 <name>.gz 并校验; 校验不过删掉 .gz 回滚。返回 (成功吗, 说明, 省下多少)。"""
    p = Path(path)
    if not p.is_file() or p.name.endswith(".gz"):
        return False, "不是能压的普通文件", 0
    gz = p.with_name(p.name + ".gz")
    try:
        before = p.stat().st_size
        origin_sha = _sha(p)
        with open(p, "rb") as src, gzip.open(gz, "wb", compresslevel=level) as dst:
            shutil.copyfileobj(src, dst)
        if not _verify_gz(gz, origin_sha):
            with contextlib.suppress(OSError):
                gz.unlink()
            return False, "解压校验没过, 已回滚(原件一个字没动)", 0
        after = gz.stat().st_size
        if after >= before:
            with contextlib.suppress(OSError):
                gz.unlink()
            return False, "压完不比原来小, 不压了", 0
        try:
            p.unlink()
        except OSError as exc:
            with contextlib.suppress(OSError):
                gz.unlink()
            return False, "原件删不掉(%s), 已回滚" % exc.__class__.__name__, 0
        return True, "%s -> %s" % (p.name, gz.name), before - after
    except OSError as exc:
        try:
            if gz.exists():
                gz.unlink()
        except OSError:
            pass
        return False, "压缩失败: %s" % exc, 0


def restore_file(gz_path) -> tuple:
    """把 .gz 还原回原件(同样带校验)。"""
    gz = Path(gz_path)
    if not gz.is_file() or not gz.name.endswith(".gz"):
        return False, "不是 .gz"
    target = gz.with_name(gz.name[:-3])
    try:
        with gzip.open(gz, "rb") as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
        h = hashlib.sha256()
        with open(target, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        gg = hashlib.sha256()
        with gzip.open(gz, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                gg.update(chunk)
        if h.hexdigest() != gg.hexdigest():
            target.unlink(missing_ok=True)
            return False, "还原后对不上, 已丢弃还原件"
        gz.unlink()
        return True, "已还原 %s" % target.name
    except (OSError, ValueError) as exc:
        return False, "还原失败: %s" % exc


def candidates(app_dir, cfg) -> list:
    """按配置的压缩清单挑出该压的文件: [{path, kind, kind_cn, level, bytes, why}]。

    类型只认 COMPRESS_KINDS 里登记过的(面板多选里冒出来的野名字一律丢掉);
    中文名和默认级别也都从 COMPRESS_KINDS 取 —— 清单只有这一份事实源。
    """
    kinds = [k for k in _list_cfg(cfg, "compress_targets",
                                  ["logs", "old_adapters", "learned_dialogs"])
             if k in COMPRESS_KINDS]
    days = _int_cfg(cfg, "compress_log_days", 7, 1, 365)
    keep = _int_cfg(cfg, "adapters_keep", 3, 1, 20)
    now = time.time()
    out = []
    base = study_dir(app_dir)
    root = Path(app_dir)

    def add(path, kind, why):
        if kind not in kinds:
            return
        try:
            st = Path(path).stat()
        except OSError:
            return
        if not st.st_size:
            return
        out.append({"path": str(path), "kind": kind,
                    "kind_cn": COMPRESS_KINDS[kind][0],
                    "level": COMPRESS_KINDS[kind][1],
                    "bytes": st.st_size, "why": why, "mtime": st.st_mtime})

    if "logs" in kinds:
        for name in ("pet.log", "install.log"):
            p = root / name
            if p.is_file() and now - p.stat().st_mtime > 3600 and p.stat().st_size > 4096:
                add(p, "logs", "日志")
        for p in base.rglob("*.log"):
            if p.is_file() and p.stat().st_size > 1024:
                add(p, "logs", "study 里的日志")
    if "old_adapters" in kinds:
        mdir = pool_dir(app_dir, POOL_MODELS)
        # 适配器住在 models\<作业号>\ 子目录里, 老写法只 glob 顶层文件 -> 永远挑不到东西。
        # 口径和 study.rotate_adapters 对齐: 先按作业目录的新旧排, 只留最近 keep 份目录。
        dirs = sorted([q for q in mdir.glob("*") if q.is_dir()],
                      key=lambda q: q.stat().st_mtime, reverse=True)
        for old_dir in dirs[keep:]:
            for q in sorted(old_dir.rglob("*")):
                if q.is_file() and not q.name.endswith(".gz"):
                    add(q, "old_adapters", "只留最近 %d 份适配器目录" % keep)
        loose = sorted([q for q in mdir.glob("*")
                        if q.is_file() and not q.name.endswith(".gz")],
                       key=lambda q: q.stat().st_mtime, reverse=True)
        for old in loose[keep:]:
            add(old, "old_adapters", "只留最近 %d 份散放的适配器文件" % keep)
    if "learned_dialogs" in kinds:
        for p in sorted(root.glob("千小姐对话日志.备份-*.txt")):
            if p.is_file() and now - p.stat().st_mtime > days * 86400:
                add(p, "learned_dialogs", "超过 %d 天的对话备份" % days)
    if "pack_intermediates" in kinds:
        # 名字说了算: 只碰历史包目录里超过 N 天的"zip 旁路文件"(manifest.json 这一类)。
        # zip 本体已经 DEFLATE 过一遍, 再 gzip 省不了地方, 压它反倒妨碍用户下载;
        # 旁路文件在 zip 里本来就有一份同样的, 压掉不丢学习数据, 要还原走 restore。
        # 结果库里别的东西(临时处理记录那类 jsonl)不在这儿, 压走了他会看不见记录。
        for p in packs_dir(app_dir, cfg).rglob("*"):
            try:
                if not p.is_file() or p.suffix.lower() == ".zip" or p.name.endswith(".gz"):
                    continue
                old = now - p.stat().st_mtime
            except OSError:
                continue
            if old > days * 86400:
                add(p, "pack_intermediates", "超过 %d 天的打包旁路文件" % days)
    return out


def compress_run(app_dir, cfg, force: bool = False) -> dict:
    """按清单压一轮。触发条件: 总额度到 compress_trigger_percent, 或 force。"""
    trig = _int_cfg(cfg, "compress_trigger_percent", 90, 1, 100)
    level = _int_cfg(cfg, "compress_level", 9, 1, 9)
    u = usage(app_dir, cfg)
    rep = {"triggered": False, "done": [], "failed": [], "saved": 0, "skipped_reason": ""}
    if not bool((cfg or {}).get("compress_enabled", True)) and not force:
        rep["skipped_reason"] = "面板里「允许适当压缩」是关着的"
        return rep
    if not force and u["total_percent"] < trig:
        rep["skipped_reason"] = "额度才用到 %.1f%%, 没到触发线 %d%%" % (u["total_percent"], trig)
        return rep
    rep["triggered"] = True
    for item in candidates(app_dir, cfg):
        # 面板的 compress_level 是上限, 每类内容自带的默认级别只往下压不往上加
        lv = min(level, int(item.get("level") or level))
        ok, why, saved = compress_file(item["path"], lv)
        label = "%s [%s]" % (item["path"], item.get("kind_cn") or item["kind"])
        if ok:
            rep["done"].append("%s (%s)" % (label, why))
            rep["saved"] += saved
        else:
            rep["failed"].append("%s: %s" % (label, why))
    return rep


def line_from_usage(u: dict) -> str:
    """把 usage() 的字典排成一行字。抽出来是为了不碰磁盘也能测格式。"""
    parts = ["quota=%s total=%.1f%%" % (u["state"], u["total_percent"])]
    for pool in POOL_CN:
        p = u["pools"][pool]
        parts.append("%s=%s/%dMB" % (POOL_CN[pool], human(p["used_bytes"]), p["cap_mb"]))
    return " ".join(parts)


def status_line(app_dir, cfg) -> str:
    return line_from_usage(usage(app_dir, cfg))


if __name__ == "__main__":
    import launcher as L
    cfg = L.load_settings()
    ensure(L.APP_DIR, cfg)
    print("\n".join(report_lines(L.APP_DIR, cfg)))