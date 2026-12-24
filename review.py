# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""对话审核(v17) —— 用户口径: "对话记录人工审核后选择性保留, 未保留的即删去"。

这一条同时压着两件本来互相打架的事:

  · 需求书 §4 说对话记录是学习/记忆的原料;
  · 需求书 §8 说不得削弱原功能 —— 对话日志 TXT 从 v10 起就是**她的记忆本体**,
    用户能开能改能删。

所以这里不新建"另一份对话库", 只做三件事:

  1. 水位文件 study\\conf\\审核水位.json {until: ts}: "这个时间点之前的都审过了"。
     pending() 把水位之后还没审的句子摊出来给人勾选。
  2. apply(): 人勾掉的那些 —— 用 chatlog.write_all **重写 TXT**(等于用户在记事本里
     亲手删掉这几句), 同步 memorydb.forget() 把派生索引里对应的那条抹掉。
     没保留的即删去, 删得干干净净, 不留"隐藏副本"。
  3. 打包时 study.dataset() 只取"已审且保留"的对话 —— 即 ts <= 水位 且仍在 TXT 里。

provenance(来源) 单独记在 study\\data\\来源.jsonl: 每句回答是谁给的
(public=公用AI / local=U盘本地 / pet=本地兜底)。需求书 §5 要求二次学习的回放样本
"必须来自公用 AI 的干净处理, 不得混入本地模型自身输出", 靠的就是这个标记。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import chatlog

WATER_NAME = "审核水位.json"
PROV_NAME = "来源.jsonl"
ROLE_CN = {"user": "他说", "assistant": "她说", "system": "系统"}


# ---------------------------------------------------------------------- 路径
def conf_dir(app_dir) -> Path:
    p = Path(app_dir) / "study" / "conf"
    p.mkdir(parents=True, exist_ok=True)
    return p


def watermark_path(app_dir) -> Path:
    return conf_dir(app_dir) / WATER_NAME


def provenance_path(app_dir) -> Path:
    p = Path(app_dir) / "study" / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p / PROV_NAME


# ---------------------------------------------------------------------- 水位
def watermark(app_dir) -> float:
    try:
        with open(watermark_path(app_dir), encoding="utf-8-sig") as fh:
            return float(json.load(fh).get("until") or 0.0)
    except (OSError, ValueError, TypeError):
        return 0.0


def set_watermark(app_dir, until: float) -> dict:
    until = float(until or 0.0)
    body = {"until": until,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        tmp = watermark_path(app_dir).with_suffix(".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(watermark_path(app_dir))
        return {"ok": True, "until": until}
    except OSError as exc:
        return {"ok": False, "error": repr(exc)}


# ---------------------------------------------------------------- 待审清单
def _tag(m: dict) -> str:
    """一句对话的稳定指纹: 时间戳 + 角色 + 正文前 80 字。"""
    content = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
    return "%d|%s|%s" % (int(float(m.get("ts") or 0)), m.get("role"), content[:80])


def pending(app_dir, cfg, messages=None) -> list:
    """水位之后、还没审过的句子(原顺序)。"""
    if messages is None:
        p = chatlog.path_for(app_dir, cfg)
        messages = chatlog.parse(p, (cfg or {}).get("name", "千小姐"))
    until = watermark(app_dir)
    out = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") == "system":
            continue
        if float(m.get("ts") or 0.0) <= until:
            continue
        out.append({"tag": _tag(m), "ts": float(m.get("ts") or 0.0),
                    "role": m.get("role"),
                    "label": ROLE_CN.get(m.get("role"), m.get("role")),
                    "content": str(m.get("content") or "").strip()})
    return out


def kept_count(app_dir, cfg) -> int:
    p = chatlog.path_for(app_dir, cfg)
    until = watermark(app_dir)
    return sum(1 for m in chatlog.parse(p, (cfg or {}).get("name", "千小姐"))
               if m.get("role") in ("user", "assistant") and float(m.get("ts") or 0.0) <= until)


def stat(app_dir, cfg) -> str:
    """一行状态, 给 IPC / 气泡用。"""
    try:
        p = chatlog.path_for(app_dir, cfg)
        msgs = chatlog.parse(p, (cfg or {}).get("name", "千小姐"))
    except OSError:
        msgs = []
    n = len(pending(app_dir, cfg, msgs))
    on = bool((cfg or {}).get("review_enabled", True))
    return ("review=%s pending=%d kept=%d watermark=%s"
            % ("on" if on else "off", n, kept_count(app_dir, cfg),
               time.strftime("%Y-%m-%d %H:%M", time.localtime(watermark(app_dir)))
               if watermark(app_dir) else "从未"))


# ------------------------------------------------------------------ 应用结果
def apply(app_dir, cfg, drop_tags, new_until: float, messages=None) -> dict:
    """把没被保留的句子从 TXT 里删掉, 同步忘掉的索引, 再推进水位。

    drop_tags: 人勾掉(=不保留)的那些句子的指纹;
    new_until: 审到哪个时间点为止(一般给"现在")。
    """
    p = chatlog.path_for(app_dir, cfg)
    name = (cfg or {}).get("name", "千小姐")
    if messages is None:
        messages = chatlog.parse(p, name)
    drop = {str(t) for t in (drop_tags or [])}
    keep, gone = [], []
    for m in messages:
        if not isinstance(m, dict):
            continue
        if m.get("role") != "system" and _tag(m) in drop:
            gone.append(m)
        else:
            keep.append(m)
    removed_index = 0
    if gone:
        if not chatlog.write_all(p, keep, name):
            return {"ok": False, "error": "对话日志写不回去(被占用? 只读?)"}
        try:
            import memorydb
            removed_index = memorydb.forget(app_dir, cfg,
                                            [g.get("content") for g in gone])
        except Exception:                   # noqa: BLE001 - 索引跟不上也不该卡住审核
            removed_index = -1
    res = set_watermark(app_dir, new_until)
    return {"ok": bool(res.get("ok")), "dropped": len(gone),
            "kept": len(keep), "index_removed": removed_index,
            "watermark": watermark(app_dir), "log": str(p)}


# ---------------------------------------------------------------- 来源标记
def log_provenance(app_dir, role: str, content: str, source: str, ts=None) -> bool:
    """每落地一句就追一条: public(公用AI) / local(U盘) / pet(本地兜底)。"""
    if role not in ("user", "assistant") or not str(content or "").strip():
        return False
    body = {"ts": float(ts or time.time()), "role": role,
            "source": source or "unknown",
            "head": re.sub(r"\s+", " ", str(content))[:60]}
    try:
        with open(provenance_path(app_dir), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(body, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def _provenance_rows(app_dir, only_source=None) -> list:
    """把来源标记 JSONL 读一遍: 只要 source 对得上的(only_source 空 = 全要)。

    读不到/解析不了就回空表 —— 文件没落地也不该把审核和回放流程带崩。
    """
    out = []
    try:
        with open(provenance_path(app_dir), encoding="utf-8") as fh:
            for line in fh:
                try:
                    it = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(it, dict):
                    continue
                if only_source and it.get("source") != only_source:
                    continue
                out.append(it)
    except OSError:
        return []
    return out


def clean_public_samples(app_dir, cfg, limit: int = 200) -> list:
    """需求书 §5 二次学习的回放样本: 只取公用 AI 干净处理过的那些。

    做法: 拿来源里的 public 标记(ts 邻域 + 正文头 60 字)去 TXT 里配一句, 配不上的
    说明那轮没落进日志(或被审核删掉了), 宁可不回放也不拿本地输出凑数。
    """
    prov = _provenance_rows(app_dir, "public")
    if not prov:
        return []
    p = chatlog.path_for(app_dir, cfg)
    msgs = chatlog.parse(p, (cfg or {}).get("name", "千小姐"))
    until = watermark(app_dir)
    by_head = {}
    for m in msgs:
        if m.get("role") == "assistant" and float(m.get("ts") or 0) <= until:
            head = re.sub(r"\s+", " ", str(m.get("content") or ""))[:60]
            by_head.setdefault(head, m)
    out, seen = [], set()
    for it in reversed(prov):
        m = by_head.get(str(it.get("head") or ""))
        if not m:
            continue
        key = str(m.get("content"))[:60]
        if key in seen:
            continue
        seen.add(key)
        out.append({"content": str(m.get("content")), "ts": float(m.get("ts") or 0),
                    "source": "public"})
        if len(out) >= limit:
            break
    return out


def provenance_counts(app_dir) -> dict:
    """public/local/pet 各记了多少句(面板和命令行都读这个数)。"""
    out = {}
    for it in _provenance_rows(app_dir):
        src = it.get("source") or "unknown"
        out[src] = out.get(src, 0) + 1
    return out


if __name__ == "__main__":
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.stdout.reconfigure(encoding="utf-8")
    import launcher as L
    cfg = L.load_settings()
    print(stat(L.APP_DIR, cfg))
    for it in pending(L.APP_DIR, cfg)[:10]:
        print("  [%s] %s" % (it["label"], it["content"][:40]))
    print("来源", provenance_counts(L.APP_DIR))
    print("公用样本", len(clean_public_samples(L.APP_DIR, cfg)))