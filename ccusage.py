# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""读取 CC Switch 本地数据库, 统计最近 24 小时的 token 消耗。

CC Switch (>= v3.x) 会把每一条经过它代理的请求写进
~/.cc-switch/cc-switch.db 的 proxy_request_logs 表;
本模块只以只读方式打开该数据库, 不会写入任何数据。
"""
from __future__ import annotations

import contextlib
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

DEFAULT_DB_PATH = Path.home() / ".cc-switch" / "cc-switch.db"


@dataclass
class ModelUsage:
    model: str = ""
    app_type: str = ""
    provider: str = ""
    requests: int = 0
    input_tokens: int = 0      # 净输入(已扣除缓存读取)
    cache_read: int = 0
    cache_creation: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total(self) -> int:
        return self.input_tokens + self.cache_read + self.cache_creation + self.output_tokens


@dataclass
class UsageReport:
    ok: bool = False
    error: str = ""
    db_path: str = ""
    generated_at: float = 0.0
    hours: int = 24
    source: str = ""
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    cost_usd: float = 0.0
    hourly: List[int] = field(default_factory=list)      # 旧 -> 新, 每格 1 小时
    models: List[ModelUsage] = field(default_factory=list)
    last_request_at: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read + self.cache_creation

    @property
    def cache_hit_rate(self) -> float:
        prompt_side = self.input_tokens + self.cache_read
        return (self.cache_read / prompt_side) if prompt_side else 0.0


def _provider_names(conn: sqlite3.Connection) -> Dict[str, str]:
    try:
        return {pid: name for pid, name in conn.execute("select id, name from providers")}
    except sqlite3.Error:
        return {}


def _from_request_logs(conn, since: float, app_type: str) -> List[tuple]:
    sql = ("select created_at, app_type, provider_id, model, input_tokens, output_tokens, "
           "cache_read_tokens, cache_creation_tokens, input_token_semantics, total_cost_usd "
           "from proxy_request_logs where created_at >= ?")
    args: list = [since]
    if app_type and app_type != "all":
        sql += " and app_type = ?"
        args.append(app_type)
    return list(conn.execute(sql + " order by created_at asc", args))


def _from_daily_rollups(conn, since: float, app_type: str) -> List[tuple]:
    """老版本 / 未开代理时的兜底: 只有按天聚合的数据。"""
    sql = ("select date, app_type, provider_id, model, input_tokens, output_tokens, "
           "cache_read_tokens, cache_creation_tokens, input_token_semantics, total_cost_usd "
           "from usage_daily_rollups where date >= date(?)")
    args: list = [time.strftime("%Y-%m-%d", time.localtime(since))]
    if app_type and app_type != "all":
        sql += " and app_type = ?"
        args.append(app_type)
    rows = []
    for d, app, pid, model, i, o, cr, cc, sem, cost in conn.execute(sql, args):
        ts = time.mktime(time.strptime(d, "%Y-%m-%d")) + 12 * 3600  # 近似到当天中午
        rows.append((ts, app, pid, model, i, o, cr, cc, sem, cost))
    return rows


def read_usage(db_path=DEFAULT_DB_PATH, hours: int = 24,
               app_type: str = "all", now: float | None = None) -> UsageReport:
    """返回最近 hours 小时的用量汇总。"""
    path = Path(db_path)
    now = time.time() if now is None else now
    rep = UsageReport(db_path=str(path), generated_at=now, hours=hours,
                      hourly=[0] * hours)
    if not path.exists():
        rep.error = "找不到 CC Switch 数据库: %s" % path
        return rep
    try:
        conn = sqlite3.connect(path.as_uri().replace("file:///", "file:") + "?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(str(path), timeout=2.0)
        except sqlite3.Error as exc:
            rep.error = "无法打开数据库: %s" % exc
            return rep
    try:
        conn.execute("pragma busy_timeout=2000")
        names = _provider_names(conn)
        since = now - hours * 3600
        rows, source = [], ""
        try:
            rows = _from_request_logs(conn, since, app_type)
            source = "proxy_request_logs"
        except sqlite3.Error:
            rows, source = [], ""
        if not rows:
            try:
                rows = _from_daily_rollups(conn, since, app_type)
                source = "usage_daily_rollups"
            except sqlite3.Error:
                rows, source = [], ""
        bucket: Dict[tuple, ModelUsage] = {}
        for ts, app, pid, model, itok, otok, crtok, cctok, sem, cost in rows:
            itok = int(itok or 0)
            otok = int(otok or 0)
            crtok = int(crtok or 0)
            cctok = int(cctok or 0)
            # semantics=1: input_tokens 已包含缓存读取 (OpenAI/Codex 风格)
            net_in = max(0, itok - crtok) if int(sem or 0) == 1 else itok
            row_total = net_in + crtok + cctok + otok
            rep.requests += 1
            rep.input_tokens += net_in
            rep.output_tokens += otok
            rep.cache_read += crtok
            rep.cache_creation += cctok
            with contextlib.suppress(TypeError, ValueError):
                rep.cost_usd += float(cost or 0)
            idx = int((now - float(ts)) // 3600)
            if 0 <= idx < hours:
                rep.hourly[hours - 1 - idx] += row_total
            key = (model or "?", app or "?")
            mu = bucket.get(key)
            if mu is None:
                mu = ModelUsage(model=key[0], app_type=key[1],
                                provider=names.get(pid, pid or ""))
                bucket[key] = mu
            mu.requests += 1
            mu.input_tokens += net_in
            mu.output_tokens += otok
            mu.cache_read += crtok
            mu.cache_creation += cctok
            with contextlib.suppress(TypeError, ValueError):
                mu.cost_usd += float(cost or 0)
            rep.last_request_at = max(rep.last_request_at, float(ts))
        rep.models = sorted(bucket.values(), key=lambda m: -m.total)
        rep.ok = True
        rep.source = source
        return rep
    except sqlite3.Error as exc:
        rep.error = "读取失败: %s" % exc
        return rep
    finally:
        conn.close()


def fmt_compact(n: float) -> str:
    """12345 -> 1.23万 ; 适合中文界面。"""
    if n >= 1e8:
        return "%.2f亿" % (n / 1e8)
    if n >= 1e4:
        return "%.2f万" % (n / 1e4)
    return "{:,}".format(int(n))


if __name__ == "__main__":
    r = read_usage()
    print("ok=%s source=%s error=%s" % (r.ok, r.source, r.error))
    print("24h total=%s req=%s cost=$%.4f cache_hit=%.1f%%"
          % (fmt_compact(r.total_tokens), r.requests, r.cost_usd, r.cache_hit_rate * 100))
    print("in=%s out=%s cache_read=%s cache_write=%s"
          % (fmt_compact(r.input_tokens), fmt_compact(r.output_tokens),
             fmt_compact(r.cache_read), fmt_compact(r.cache_creation)))
    for m in r.models[:8]:
        print("  %-24s %-7s %8s tok  $%.4f  %s" % (m.model, m.app_type, fmt_compact(m.total), m.cost_usd, m.provider))