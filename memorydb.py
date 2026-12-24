# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""记忆库(v17) —— 需求书 §4 的「强度模型」落在一个 SQLite 派生索引里。

**为什么不推翻原来的 TXT**: v1~v16 的规矩是对话日志 TXT 就是记忆本体, 用户能开
能改能删。需求书要的是「记忆存于本地 SQLite 单文件, 表含 content/type/strength/
created_at/last_recalled_at」。两条一起守的办法是: TXT 仍是事实源, SQLite 只是她
自己用的**派生索引** —— 她在 TXT 里划掉一句, 索引里那条跟着消失; 索引文件删了
或坏了, 她按 TXT 重建一份, 一句话都不丢。任何分歧以 TXT 为准(需求书 §8 优先级)。

强度模型(数值全部来自面板「记忆机制」页, 不硬编码):
  · 事实类(我叫什么/我做什么/我讨厌什么) —— 不遗忘
  · 事件类(今天发生了什么)             —— 每个衰减周期 strength *= 0.95
  · 被召回                              —— strength += 0.1(封顶 1.0)
  · 低于阈值(默认 0.2)                  —— 不再召回, 但行保留(不是删掉)
召回: 中文按字符二元组匹配, 按 strength 与匹配度排序取前 3~5 条拼进 system,
      不引向量库(需求书原话)。

成长阶段: 用「记忆条数 + 召回条数 + 衰减速度」表现 婴儿期→幼儿期→少年期,
模型本身不动, 只是她记得多、抓得准、忘得慢了一点。
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from pathlib import Path

META = "create table if not exists meta(key text primary key, value text)"
TABLE = ("create table if not exists memories("
         "id integer primary key autoincrement, key text unique, content text,"
         "type text, strength real, created_at real, last_recalled_at real,"
         "hits integer, source text)")
STAGE_BABY, STAGE_TODDLER, STAGE_TEEN = "婴儿期", "幼儿期", "少年期"

FACT_PATS = [
    r"(我|俺|本人)(的名字)?叫|我姓|我叫",
    r"我(今年|属|生日|出生于)",
    r"我(住|在).{0,12}(上学|读书|工作|上班|做|待)",
    r"我(喜欢|爱|讨厌|烦|害怕|不喜欢|习惯|每天|每周)",
    r"我(有|没有|养|买了|刚买)",
    r"我(的)?(手机|电脑|专业|班级|宿舍|公司|项目|学校)(是|叫|在)",
    r"(我是|我目前是).{0,16}(学生|大一|大二|大三|大四|研究生|老师|工程师|程序员)",
]
EVENT_PATS = [r"(今天|昨天|明天|前天|刚才|昨晚|今早|上周|这周|周末|晚上|下午|上午)",
              r"(考试|作业|比赛|开会|交表|截止|ddl|DDL|答辩|提交|上线|修好|跑通|崩了)"]


# --------------------------------------------------------------------- 路径
def db_path(app_dir, cfg) -> Path:
    name = str((cfg or {}).get("memory_db_name") or "千小姐记忆.db").strip()
    name = re.sub(r'[/\\?*:"<>|]', "", name)
    if not name.lower().endswith(".db"):
        name += ".db"
    return Path(app_dir) / "study" / "data" / name


def _connect(app_dir, cfg):
    p = db_path(app_dir, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=3.0)
    conn.execute("pragma journal_mode=WAL")
    conn.execute(TABLE)
    conn.execute(META)
    conn.execute("create table if not exists excluded(key text primary key)")
    return conn


# ----------------------------------------------------------------- 抽取规则
def classify(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    for pat in FACT_PATS:
        if re.search(pat, t):
            return "fact"
    return ""


def _bigrams(s: str) -> set:
    c = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s or "")
    return {c[i:i + 2] for i in range(len(c) - 1)} if len(c) > 1 else ({c} if c else set())


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "").strip())
    return t[:160]


def _key(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8", "ignore")).hexdigest()[:16]


def extract(messages, cfg=None) -> list:
    """从对话记录里抽候选记忆: [{content, type, ts, source}]。

    只按关键词规则抽, 不调模型 —— 需求书 §4 就是这个口径, 也保证离线能用。
    """
    out = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = _norm(m.get("content"))
        if not content or len(content) < 4:
            continue
        ts = float(m.get("ts") or 0.0) or time.time()
        if role == "user":
            kind = "fact" if classify(content) else "event"
            out.append({"content": content, "type": kind, "ts": ts, "source": "dialog"})
        else:
            if any(re.search(p, content) for p in EVENT_PATS) and len(content) >= 12:
                out.append({"content": "她说过: " + content, "type": "event",
                            "ts": ts, "source": "dialog"})
    # 同一句话别存两遍
    seen, dedup = set(), []
    for item in out:
        k = _key(item["content"])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(item)
    return dedup


# --------------------------------------------------------------------- 同步
def sync(app_dir, cfg, messages) -> dict:
    """把 TXT 里现在留着的话对齐进索引: 新增的补上, TXT 里没有的删掉。"""
    if not bool((cfg or {}).get("memory_db_enabled", True)):
        return {"enabled": False}
    items = extract(messages, cfg)
    keep = {_key(i["content"]) for i in items}
    try:
        conn = _connect(app_dir, cfg)
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    try:
        conn.execute("begin immediate")
        excluded={r[0] for r in conn.execute("select key from excluded")}
        added = 0
        for i in items:
            if _key(i["content"]) in excluded:
                continue
            cur = conn.execute("select id from memories where key=?", (_key(i["content"]),))
            if cur.fetchone():
                continue
            conn.execute("insert into memories(key,content,type,strength,created_at,"
                         "last_recalled_at,hits,source) values(?,?,?,?,?,?,?,?)",
                         (_key(i["content"]), i["content"], i["type"], 0.6, i["ts"],
                          0.0, 0, i["source"]))
            added += 1
        removed = 0
        rows = list(conn.execute("select key from memories where source in ('dialog','edited')"))
        for (k,) in rows:
            if k not in keep:
                conn.execute("delete from memories where key=?", (k,))
                removed += 1
        conn.commit()
        n = conn.execute("select count(*) from memories").fetchone()[0]
        return {"ok": True, "added": added, "removed": removed, "total": int(n)}
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()


def decay(app_dir, cfg, now=None) -> dict:
    """事件类按周期衰减(事实类不动)。低于阈值只是不再召回, 行留着。"""
    if not bool((cfg or {}).get("memory_db_enabled", True)):
        return {"enabled": False}
    factor = float((cfg or {}).get("memory_decay_factor", 0.95) or 0.95)
    hours = max(0.1, float((cfg or {}).get("memory_decay_hours", 24) or 24))
    now = time.time() if now is None else now
    stage = stage_of(app_dir, cfg)
    factor = min(0.999, factor * stage["decay_bias"])
    tick = max(1, int((now // (hours * 3600))))
    try:
        conn = _connect(app_dir, cfg)
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    try:
        last = conn.execute("select value from meta where key='decay_tick'").fetchone()
        last_v = int(last[0]) if last else 0
        if last_v == tick:
            return {"ok": True, "ticked": 0}
        conn.execute("insert or replace into meta(key,value) values('decay_tick',?)",
                     (str(tick),))
        steps = 0 if not last_v else min(24, tick - last_v)
        rows = list(conn.execute("select id, strength from memories where type='event'"))
        changed = 0
        for mid, strength in rows:
            s = float(strength or 0.0)
            for _ in range(max(1, steps)):
                s *= factor
            conn.execute("update memories set strength=? where id=?", (round(s, 4), mid))
            changed += 1
        conn.commit()
        return {"ok": True, "ticked": changed, "steps": max(1, steps), "factor": round(factor, 4)}
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()


# --------------------------------------------------------------------- 召回
def stage_of(app_dir, cfg) -> dict:
    """成长阶段: 看记忆条数跨过两道阈值(面板里可调)。"""
    baby = int((cfg or {}).get("memory_stage_baby", 40) or 40)
    toddler = int((cfg or {}).get("memory_stage_toddler", 160) or 160)
    try:
        conn = _connect(app_dir, cfg)
        n = int(conn.execute("select count(*) from memories").fetchone()[0])
        conn.close()
    except sqlite3.Error:
        n = 0
    if n < baby:
        name, bias, extra = STAGE_BABY, 0.90, -1      # 记性浅: 忘得快, 抓得少
    elif n < toddler:
        name, bias, extra = STAGE_TODDLER, 0.98, 0
    else:
        name, bias, extra = STAGE_TEEN, 1.005, 1      # 记得牢, 抓得准
    lo = int((cfg or {}).get("memory_recall_min", 3) or 3)
    hi = int((cfg or {}).get("memory_recall_max", 5) or 5)
    k = max(1, min(10, hi + extra))
    nxt = ("%d 条进幼儿期" % toddler if name == STAGE_BABY else
           "%d 条进少年期" % toddler if name == STAGE_TODDLER else "已经少年期")
    return {"stage": name, "count": n, "decay_bias": bias, "recall_lo": lo,
            "recall_k": k, "next": nxt}


def recall(app_dir, cfg, query: str, now=None) -> list:
    """按「匹配度 x strength」取前几条; 取到的强化一下。"""
    if not bool((cfg or {}).get("memory_db_enabled", True)) or not (query or "").strip():
        return []
    thr = float((cfg or {}).get("memory_forget_threshold", 0.2) or 0.2)
    st = stage_of(app_dir, cfg)
    qb = _bigrams(query)
    if not qb:
        return []
    now = time.time() if now is None else now
    try:
        conn = _connect(app_dir, cfg)
    except sqlite3.Error:
        return []
    try:
        rows = list(conn.execute(
            "select id, key, content, type, strength, created_at from memories "
            "where strength >= ?", (thr,)))
        scored = []
        for mid, key, content, mtype, strength, created in rows:
            cb = _bigrams(content)
            if not cb:
                continue
            inter = len(qb & cb)
            if inter <= 0:
                continue
            match = inter / float(max(1, min(len(qb), len(cb)) + 2))
            score = match * float(strength or 0.0)
            scored.append((score, match, mid, key, content, mtype, float(strength or 0), created))
        scored.sort(key=lambda x: (-x[0], -x[6]))
        picked = scored[:st["recall_k"]]
        add = float((cfg or {}).get("memory_reinforce", 0.1) or 0.1)
        for _s, _m, mid, _k, _c, _t, strength, _cr in picked:
            conn.execute("update memories set strength=?, last_recalled_at=?, "
                         "hits=hits+1 where id=?",
                         (round(min(1.0, strength + add), 4), now, mid))
        conn.commit()
        out = [{"content": c, "type": t, "strength": s2, "score": s, "id": mid}
               for s, _m, mid, _k, c, t, s2, _cr in picked]
        return out
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def block(app_dir, cfg, query: str) -> str:
    """拼进 system 的那一段。空 = 这轮她不额外翻记忆。"""
    items = recall(app_dir, cfg, query)
    if not items:
        return ""
    lines = ["【她记得的事(本地记忆库, 按现在的强度取前几条)】"]
    for it in items:
        tag = "事实" if it["type"] == "fact" else "事件"
        lines.append("- (%s·%.2f) %s" % (tag, it["strength"], it["content"]))
    return "\n".join(lines)


def stats(app_dir, cfg) -> dict:
    try:
        conn = _connect(app_dir, cfg)
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    try:
        out = {"ok": True, "path": str(db_path(app_dir, cfg)),
               "fact": int(conn.execute("select count(*) from memories where type='fact'")
                           .fetchone()[0] or 0),
               "event": int(conn.execute("select count(*) from memories where type='event'")
                            .fetchone()[0] or 0),
               "dormant": int(conn.execute("select count(*) from memories where strength<0.2")
                              .fetchone()[0] or 0),
               "recalled": int(conn.execute("select coalesce(sum(hits),0) from memories")
                               .fetchone()[0] or 0)}
        out.update(stage_of(app_dir, cfg))
        return out
    finally:
        conn.close()


def rebuild(app_dir, cfg, messages) -> dict:
    """删表重建(用户把索引删了/换了阈值口径时用)。TXT 才是事实源, 重建不丢东西。"""
    try:
        conn = _connect(app_dir, cfg)
        conn.execute("delete from memories where source != 'edited'")
        conn.execute("delete from meta")
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc)}
    return sync(app_dir, cfg, messages)


def forget(app_dir, cfg, contents) -> int:
    """用户人工审核里划掉的话, 索引里跟着忘掉(需求书 §4: 删 TXT 一句 = 忘一句)。"""
    keys = {_key(c) for c in (contents or []) if _norm(c)}
    if not keys:
        return 0
    try:
        conn = _connect(app_dir, cfg)
    except sqlite3.Error:
        return 0
    try:
        n = 0
        for k in keys:
            n += conn.execute("delete from memories where key=?", (k,)).rowcount or 0
        conn.commit()
        return n
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    import json
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import launcher as L
    import chatlog
    cfg = L.load_settings()
    msgs = chatlog.parse(chatlog.path_for(L.APP_DIR, cfg), cfg.get("name", "千小姐"))
    print(json.dumps(sync(L.APP_DIR, cfg, msgs), ensure_ascii=False))
    print(json.dumps(decay(L.APP_DIR, cfg), ensure_ascii=False))
    print(json.dumps(stats(L.APP_DIR, cfg), ensure_ascii=False))
    print(block(L.APP_DIR, cfg, "我上次说我想家那段")[:400])