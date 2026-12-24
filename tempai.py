# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
r"""临时公用 AI 处理(v17) —— 需求书 §3「临时处理模式」+ §6「数据边界」。

这玩意儿默认是**关**的(temp_public_enabled=False), 三句话概括它的规矩:

  1. 只在用户明确发起、且这一项数据落在配置允许的范围内(temp_public_scopes)时才动;
     发出去之前把"将要发出去的每一个字"摊开给人看(compliance.summary_for_send),
     人确认了才发(temp_confirm_before_send)。
  2. 只发当前任务的最小信息, **不附历史上下文** —— 她平时那套对话记忆/学习档案/
     心情底色一概不带, 这是和日常对话最本质的区别。
  3. 结果三不进: 不进学习库、不进记忆抽取、不改成长阶段; 默认也不落地,
     只有 temp_result_save 开着才写进 study\result\temp\, 而且写的是"这一次的一问一答",
     不是往她的记忆里加东西。

路由(§3): 临时处理要的是公用 AI。可桌宠**从不写 CC Switch 的库** —— 路由永远是
用户在 CC Switch 里手点的。所以这里只做一件事: 现在指的若不是公用那家, 就照实
拒绝并告诉他该点谁; 用完也不"自动切回去", 只在回话里提醒一句原路是什么。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
from pathlib import Path

import chat
import chatlog
import compliance
import fileview
import quota
import router

SCOPES = {
    "text": ("我现敲的一段话", "把这段文字交给公用 AI 处理"),
    "question": ("外务查询", "问公用 AI 一个需要联网知识的问题"),
    "dialog": ("某几句对话", "让公用 AI 看看她和他说过的话"),
    "file": ("某个文件的内容", "只把这份文件的一小段摘要发出去"),
}
RESULT_SUB = "temp"
HISTORY_NAME = "临时处理记录.jsonl"
HARD_LEAKS = ("[密钥]", "[密码]", "[证件]", "[证号]", "[卡号]", "[手机]")
_TEMP_SYSTEM = "你在替一个本地桌宠处理一条临时数据。只回答被问的事, 简短, 不编造。"


def _int_cfg(cfg, key, default, lo, hi):
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return max(lo, min(hi, default))
    return max(lo, min(hi, v))


def _list_cfg(cfg, key, default):
    """和 quota.list_cfg 口径**不同**: 这里把名单统一 casefold 成小写用来做比对 —— 勿合并。"""
    raw = (cfg or {}).get(key)
    if isinstance(raw, str):
        raw = re.split(r"[,;、\s]+", raw)
    if not isinstance(raw, (list, tuple)):
        return list(default)
    out = [str(x).strip().casefold() for x in raw if str(x).strip()]
    return out or [str(x).strip().casefold() for x in default]


# ------------------------------------------------------------------ 开关与范围
def enabled(cfg) -> bool:
    return bool((cfg or {}).get("temp_public_enabled", False))


def allowed_scopes(cfg) -> list:
    """面板里勾了哪些范围(默认只有 dialog); text/question/file 得自己打开。"""
    allow = set(_list_cfg(cfg, "temp_public_scopes", ["dialog"]))
    return [s for s in SCOPES if s in allow]


def scope_ok(cfg, scope: str) -> tuple:
    """(能用吗, 为什么)。范围这一关在脱敏之前, 不给绕。"""
    if not enabled(cfg):
        return False, "临时公用 AI 处理在配置里是关着的(temp_public_enabled)"
    sc = str(scope or "").strip().casefold()
    if sc not in SCOPES:
        return False, "没这个范围: %s (能用的: %s)" % (sc or "?", "/".join(SCOPES))
    if sc not in allowed_scopes(cfg):
        return False, "「%s」不在面板允许临时处理的范围里(现在只允许: %s)" % (
            SCOPES[sc][0], "/".join(SCOPES[s][0] for s in allowed_scopes(cfg)) or "空")
    return True, ""


# ---------------------------------------------------------------------- 取数据
def gather(app_dir, cfg, scope: str, text: str) -> tuple:
    """把"要发出去的那一份原料"凑齐 -> ([(标签, 原文)], 说明)。

    scope=file 时 text 是路径: 走 fileview 的只读口(它内部只有 open(..., "rb")),
    路径必须落在 file_view_roots 里, 越界照实拒绝。
    """
    sc = str(scope or "").strip().casefold()
    body = str(text or "").strip()
    if sc in ("text", "question"):
        if not body:
            return [], "没给内容 —— 临时处理发的是你点名的那一条, 不能空着"
        return ([("任务", body)] if sc == "question" else [("原文", body)]), ""
    if sc == "dialog":
        if body:
            return [("对话", body)], ""
        p = chatlog.path_for(app_dir, cfg)
        try:
            msgs = [m for m in chatlog.parse(p, (cfg or {}).get("name", "千小姐"))
                    if m.get("role") in ("user", "assistant")]
        except OSError as exc:
            return [], "对话日志读不出来: %r" % (exc,)
        tail = msgs[-_int_cfg(cfg, "temp_dialog_lines", 2, 2, 20):]
        if not tail:
            return [], "对话日志里没话可发"
        return [(("他说" if m["role"] == "user" else "她说"), str(m.get("content") or ""))
                for m in tail], ""
    if sc == "file":
        if not body:
            return [], "没给文件 —— 「文件内容」这一项要把路径写上"
        path, why = fileview.resolve(body, cfg, app_dir)
        if not path:
            return [], "这个路径不许看: %s" % (why or "越界/不存在/是程序本体")
        excerpt, note = fileview.read_excerpt(path, cfg,
                                             _int_cfg(cfg, "temp_excerpt_chars", 600, 60, 4000))
        if not excerpt:
            return [], "这份文件读不出正文(%s) —— 只读失败就跳过, 不会去动它" % (note or "空")
        return ([(os.path.basename(path), excerpt)], "") if excerpt else ([], note)
    return [], "没这个范围"


# ---------------------------------------------------------------------- 预检
def preflight(app_dir, cfg, scope: str, text: str) -> dict:
    """发送前的一切判断都集中在这儿: 面板显示的就是它给的清单。"""
    out = {"ok": False, "scope": scope, "why": "", "confirm_required": False,
           "need_confirm": False, "leaks": [], "chars": 0, "lines": [], "body": "",
           "route": "", "route_ok": False, "route_hint": "", "task": ""}
    sc = str(scope or "").strip().casefold()
    ok, why = scope_ok(cfg, sc)
    if not ok:
        out["why"] = why
        return out
    out["task"] = SCOPES[sc][1]
    items, gwhy = gather(app_dir, cfg, sc, text)
    if not items:
        out["why"] = gwhy or "没凑出要发的内容"
        return out
    cap = _int_cfg(cfg, "temp_max_send_chars", 1200, 100, 8000)
    summ = compliance.summary_for_send(items, cfg)
    body = summ["body"]
    if len(body) > cap:
        body = body[:cap] + "…"
        out["truncated"] = True
    st = router.status(cfg or {}, router.MODE_TEMP)
    expect, target, _why = router.want_route(st, router.MODE_TEMP)
    out["route"] = router.line(cfg, router.MODE_TEMP)
    out["route_ok"] = st.get("current_kind") == "public"
    out["route_hint"] = "" if out["route_ok"] else (
        "现在路由指着「%s」, 临时处理得先请在 CC Switch 里点到「%s」—— 桌宠不替你改路由"
        % ((st.get("current") or {}).get("name") or "?", target))
    hard = [lk for lk in (summ["leaks"] or []) if lk in HARD_LEAKS]
    if hard and bool((cfg or {}).get("anonymize_check", True)):
        out["leaks"] = summ["leaks"]
        out["why"] = "脱敏后仍认得出人(%s) —— 按 §6 这种内容不许出门" % "/".join(hard[:3])
        return out
    out.update({"ok": True, "chars": len(body), "lines": summ["lines"],
                "body": body, "anonymized": summ["anonymized"],
                "leaks": summ["leaks"],
                "need_confirm": bool((cfg or {}).get("temp_confirm_before_send", True))})
    return out


def preview_text(pf: dict) -> str:
    """给人过目的那一段(界面/气泡直接显示)。"""
    if not pf.get("ok"):
        return "不能发: %s" % (pf.get("why") or "条件不满足")
    lines = ["要发给公用 AI 的 %d 字(不附历史):" % pf["chars"]]
    lines += list(pf.get("lines") or [])[:8]
    if pf.get("leaks"):
        lines.append("匿名化校验: 还残留 %s" % "/".join(pf["leaks"][:4]))
    if pf.get("route_hint"):
        lines.append(pf["route_hint"])
    lines.append("确认无误再点「确认发送」。")
    return "\n".join(lines)


# ---------------------------------------------------------------------- 发与收
def _headers(cfg) -> dict:
    key = str((cfg or {}).get("api_key") or "").strip()
    return {"Authorization": "Bearer " + key} if key else {}


def _model(cfg, base, headers, timeout) -> str:
    want = str((cfg or {}).get("temp_model") or "").strip()
    if want:
        return want
    try:
        names = chat.extract_models(chat.http_json(base + chat.MODELS_PATH, None,
                                                   timeout=min(4.0, timeout), headers=headers))
        if names:
            return names[0][0]
    except Exception:  # noqa: BLE001 - 拉不到模型列表就用兜底, 由调用去撞
        pass
    return chat.FALLBACK_MODELS[0]


def send(app_dir, cfg, body: str) -> dict:
    """只发一条最小请求, 拿回正文。路由不是公用就一口不回。"""
    base = chat.norm_base((cfg or {}).get("api_base") or chat.DEFAULT_BASE)
    headers = _headers(cfg)
    timeout = float(_int_cfg(cfg, "temp_timeout_sec", 30, 5, 600))
    payload = {"model": _model(cfg, base, headers, timeout),
               "messages": [{"role": "system",
                             "content": str((cfg or {}).get("temp_system_prompt") or _TEMP_SYSTEM)},
                            {"role": "user", "content": body}],
               "max_tokens": _int_cfg(cfg, "temp_max_tokens", 600, 32, 4096),
               "temperature": 0.3, "stream": False}
    try:
        js = chat.http_json(base + chat.CHAT_PATH, payload, timeout=timeout, headers=headers)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": "HTTP %s" % exc.code}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": "连不上代理 %s (%s)" % (base, getattr(exc, "reason", exc))}
    except TimeoutError:
        return {"ok": False, "error": "公用 AI 超时(%ds)" % int(timeout)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": repr(exc)[:160]}
    text, why, usage, fin = chat.pick_reply(js)
    if not text:
        return {"ok": False, "error": why or "没拿到正文", "usage": usage}
    return {"ok": True, "reply": chat.tidy(text, _int_cfg(cfg, "temp_reply_chars", 900, 60, 2000)),
            "usage": usage, "finish": fin}


def result_dir(app_dir, cfg=None) -> Path:
    name = str((cfg or {}).get("temp_result_dir") or RESULT_SUB).strip() or RESULT_SUB
    return quota.pool_dir(app_dir, quota.POOL_RESULT) / re.sub(r'[\\/:*?"<>|]', "_", name)


def history_path(app_dir, cfg=None) -> Path:
    return result_dir(app_dir, cfg) / HISTORY_NAME


def append_history(app_dir, cfg, rec: dict) -> bool:
    p = history_path(app_dir, cfg)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def tail_history(app_dir, cfg, lines: int = 6) -> list:
    try:
        raw = history_path(app_dir, cfg).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return []
    return raw[-max(1, int(lines)):]


def forget_history(app_dir, cfg) -> dict:
    """把临时处理的痕迹删干净 —— 只碰桌宠自己在结果池里写的那份。"""
    p = history_path(app_dir, cfg)
    try:
        size = p.stat().st_size
        p.unlink()
        return {"ok": True, "removed": str(p), "bytes": size}
    except OSError as exc:
        return {"ok": False, "error": repr(exc)[:120]}


# ------------------------------------------------------------------ 一次往返
def run(app_dir, cfg, scope: str, text: str, confirmed: bool = False) -> dict:
    """预检 -> (确认) -> 发送 -> 展示。结果默认不落地, 更不进记忆。"""
    pf = preflight(app_dir, cfg, scope, text)
    if not pf.get("ok"):
        return {"ok": False, "stage": "preflight", "error": pf.get("why"),
                "preview": pf, "reply": ""}
    if not pf["route_ok"]:
        return {"ok": False, "stage": "route", "error": pf["route_hint"],
                "preview": pf, "reply": ""}
    if pf["need_confirm"] and not confirmed:
        return {"ok": False, "stage": "confirm", "confirm_required": True,
                "error": "先把要发的内容过目, 确认了再来一次", "preview": pf, "reply": ""}
    sent = send(app_dir, cfg, pf["body"])
    rec = {"at": _now(), "scope": pf["scope"], "chars": pf["chars"],
           "anonymized": pf.get("anonymized"), "sent_summary": pf["lines"][:8],
           "ok": bool(sent.get("ok")), "reply": sent.get("reply") or "",
           "error": sent.get("error") or "", "saved": False,
           "note": "三不进: 不进学习库/不进记忆抽取/不改成长阶段"}
    if sent.get("ok") and bool((cfg or {}).get("temp_result_save", False)):
        ok, why = quota.can_write(app_dir, cfg, quota.POOL_RESULT, 4096)
        if ok:
            rec["saved"] = append_history(app_dir, cfg, rec)
            rec["save_path"] = str(history_path(app_dir, cfg))
        else:
            rec["save_error"] = why
    rec["route_after"] = router.line(cfg, router.MODE_DAILY)
    return dict(sent, preview=pf, record=rec, scope=pf["scope"])


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def stat(cfg) -> str:
    return ("temp=%s scopes=%s confirm=%s save=%s"
            % ("on" if enabled(cfg) else "off",
               "/".join(allowed_scopes(cfg)) or "-",
               "on" if bool((cfg or {}).get("temp_confirm_before_send", True)) else "off",
               "on" if bool((cfg or {}).get("temp_result_save", False)) else "off"))


def describe(app_dir, cfg) -> str:
    lines = ["临时公用 AI 处理(v17) —— %s" % stat(cfg),
             "  范围: %s" % (", ".join("%s(%s)" % (k, v[0]) for k, v in SCOPES.items()
                                        if k in allowed_scopes(cfg)) or "一个都没开")]
    for k, v in SCOPES.items():
        if k not in allowed_scopes(cfg):
            lines.append("  未开: %s -> %s" % (k, v[1]))
    lines.append("  路由: %s" % router.line(cfg, router.MODE_TEMP))
    lines.append("  结果去向: %s (默认不落地)"
                 % ("落一份到 study\\result\\temp\\ 供回看"
                    if bool((cfg or {}).get("temp_result_save", False)) else "只在屏幕上说一遍, 不写盘"))
    return "\n".join(lines)


def ipc(app_dir, cfg, body: str) -> str:
    """IPC 的 TEMP 子命令: stat / describe / preview / run / confirm / list / forget。"""
    verb, _, rest = (body or "").strip().partition(" ")
    verb = verb.strip().casefold()
    if verb in ("", "stat", "status"):
        return stat(cfg)
    if verb == "describe":
        return describe(app_dir, cfg).replace("\n", " / ")
    if verb == "list":
        rows = tail_history(app_dir, cfg, _int_cfg(cfg, "temp_list_lines", 6, 1, 50))
        return "TEMP history=%d %s" % (len(rows), " | ".join(rows[-3:]))[:900]
    if verb == "forget":
        return "TEMP " + json.dumps(forget_history(app_dir, cfg), ensure_ascii=False)
    scope, _, text = rest.partition(" ")
    if verb == "preview":
        return preview_text(preflight(app_dir, cfg, scope, text)).replace("\n", " / ")
    if verb == "run":
        r = run(app_dir, cfg, scope, text)
        if r.get("confirm_required"):
            return "TEMP NEED-CONFIRM " + preview_text(r["preview"]).replace("\n", " / ")
        if r.get("ok"):
            return "TEMP OK " + str(r.get("reply") or "")
        return "TEMP NO [%s] %s" % (r.get("stage") or "?", r.get("error") or "?")
    if verb == "confirm":
        r = run(app_dir, cfg, scope, text, confirmed=True)
        if r.get("ok"):
            return "TEMP OK " + str(r.get("reply") or "")
        return "TEMP NO [%s] %s" % (r.get("stage") or "?", r.get("error") or "?")
    return "?"


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.stdout.reconfigure(encoding="utf-8")
    import launcher as L
    cfg0 = L.load_settings()
    print(describe(L.APP_DIR, cfg0))