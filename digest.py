# -*- coding: utf-8 -*-
# RXH@2026
"""千小姐的「见闻」 —— 她从哪里看到的新鲜事, 以及她讲过哪些。

老规矩: 一切落在桌宠本体所在文件夹里的一个 TXT(默认 `千小姐见闻.txt`),
你能打开看、能改、能删。

  · 删掉某一行      = 那条她不知道, 也不会讲
  · 删掉行首的 `[讲过 ...]` = 她以为没讲过, 会再讲一次
  · `@@ 我想让她关注` 以下归你写: 她每次抓新见闻都不会动这一节, 而且会把这里
    的东西当话题(永远讲得完, 因为这一节不记"讲过")
  · 整个文件删掉    = 她没有见闻来源了, 只靠感官(电脑上的变化)搭话

格式(人眼可读):
    > 上次抓取 2026-11-05 21:03 · ithome 8 / sspai 5 / 知乎热榜 4
    - [ithome·科技] 某模型发布了新版本
    - [讲过 21:20][ithome·科技] 某手机发布了

!! 只在后台工作线程里调用 fetch() / refresh() —— 主线程发网络会被看门狗判卡死杀掉。
!! 时政类标题一律先过 SENSITIVE 黑名单: 她只转述标题 + 一句自己的反应,
   不评价立场、不表态、不编造标题里没有的细节。宁可只聊科技和趣事。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_NAME = "千小姐见闻.txt"
USER_MARK = "@@ 我想让她关注"
MAX_ITEMS = 28                 # 机器块最多留几条(超出从最老的开始丢)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

HEADER = (
    "# 千小姐 · 见闻(她主动搭话时聊的东西)\n"
    "#\n"
    "#   · 她每隔一阵子从这里挑一条讲给你听; 讲过的行首会盖上 [讲过 时间] 的戳。\n"
    "#   · 删掉某一行 = 这条她不知道也不会讲;  删掉行首的 [讲过 ...] = 她会再讲一次。\n"
    "#   · 直接删掉整个文件 = 她不再有见闻, 只能靠「感觉到电脑上的变化」来找话。\n"
    "#   · 末尾「我想让她关注」那一行往下归你写, 她抓新见闻时永远不会动那一节。\n"
    "#   · 想换话题源: settings.json 里的 digest_sources(现成 key 见 digest.py)。\n"
    "# ------------------------------------------------------------ 以下由千小姐维护\n"
)

# --------------------------------------------------------------------------- 话题源
# kind: tech 科技 / fun 生活趣味 / hot 热点(含时政) / saying 一句话 / weather 天气 / user 他写的
SOURCES = [
    {"key": "ithome", "label": "IT之家", "kind": "tech", "how": "rss",
     "url": "https://www.ithome.com/rss/", "limit": 9},
    {"key": "sspai", "label": "少数派", "kind": "fun", "how": "rss",
     "url": "https://sspai.com/feed", "limit": 6},
    {"key": "zhihu", "label": "知乎热榜", "kind": "hot",
     "url": "https://api.zhihu.com/topstory/hot-list?limit=20", "how": "zhihu", "limit": 6},
    {"key": "toutiao", "label": "头条热榜", "kind": "hot",
     "url": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
     "how": "toutiao", "limit": 6},
    {"key": "hitokoto", "label": "一句话", "kind": "saying",
     "url": "https://v1.hitokoto.cn/?c=k&c=n&c=d&c=i&c=h", "how": "hitokoto", "limit": 1},
    {"key": "weather", "label": "外面天气", "kind": "weather", "how": "weather",   # RXH@2026: 走天气专用通道
     "url": "https://wttr.in/{city}?format=%C+%t+%p", "limit": 1},
]
DEFAULT_SOURCES = ["ithome", "sspai", "zhihu", "hitokoto", "weather"]

# 时政/灾难黑名单: 命中就整条丢掉。她只适合"我看到一条新闻"这种程度的转述,
# 灾难、伤亡、政治人物、领土宗教这些一开口就危险, 直接不让她碰到。
SENSITIVE = """
乱港 港独 台独 台湾 台海 统一 分裂 疆 藏 达赖  flap 政治 国务院 中央 书记 主席 总理
人大常委会 政协 外交 中美 俄乌 俄罗斯 乌克兰 以色列 巴勒斯坦 伊朗 朝鲜 核武 导弹 军演
国防 军队 退伍 战争 袭击 空袭 轰炸 难民 抗议 示威 罢工 关税 制裁 选举 投票 总统 首相
弹劾 贪 反腐 落马 被查 双规 死刑 判刑 案件 审讯 起诉 警察 公安 监控 隐私泄露
地震 台风 洪水 洪涝 山体滑坡 矿难 爆炸 火灾 起火 空难 坠机 车祸 撞 伤亡 遇难 去世 死亡
自杀 轻生 猝死 疫情 确诊 封控 病毒爆发 校园霸凌 性侵 骚扰 虐待 拐卖 诈骗 传销 赌博
崩盘 暴雷 跳楼 裁员 倒闭 罢工 罢工 事故 抢救 住院 癌症 重疾 逝世 哀悼 悼念 忌日
"""
# 只用来"看着像广告/水贴"的软过滤
JUNK = ("广告", " promos", "下载客户端", "抽奖", "优惠券", "限时", "推广", "征文活动")

_LINE = re.compile(r"^-\s*\[([^\]]{1,40})\]\s*(.+)$")
_SPOKEN = re.compile(r"^\[讲过(?:\s+[0-9:：\- ]{1,16})?\]")


def _bad_words() -> list:
    return [w.strip() for w in re.split(r"\s+", SENSITIVE) if w.strip()]


def sensitive(title: str) -> bool:
    t = str(title or "")
    return any(w in t for w in _bad_words())


def key_of(title: str) -> str:
    """标题归一化 -> 用来判断"讲过没讲过"。改一个字就算新话题, 这是刻意的。"""
    s = re.sub(r"[\s\u3000]+", "", str(title or ""))
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s).lower()
    return s[:60]


# ------------------------------------------------------------------ 路径 / 读写
def path_for(app_dir, cfg=None) -> Path:
    name = str((cfg or {}).get("digest_file_name") or DEFAULT_NAME).strip() or DEFAULT_NAME
    name = re.sub(r'[/\\?*:"<>|]', "", name)
    if not name.lower().endswith(".txt"):
        name += ".txt"
    return Path(app_dir) / name


def stat(path) -> tuple:
    try:
        st = Path(path).stat()
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return (0, 0)


# 两份 split_zones 长得像但不能合并: USER_MARK 的字面量就是分区依据 ——
# digest 用「@@ 我想让她关注」, learn 用「@@ 我自己补充」。合了就把用户的分区标记换了。
def split_zones(raw: str) -> tuple:
    t = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    idx = t.find(USER_MARK)
    if idx < 0:
        return t.strip(), ""
    return t[:idx].strip(), t[idx:].strip()


def parse_items(machine: str) -> list:
    """机器块 -> [{key,src,kind,title,spoken}]。认不出的行直接忽略。"""
    out = []
    for line in (machine or "").split("\n"):
        s = line.strip()
        if not s.startswith("-"):
            continue
        s = s.lstrip("-").lstrip()
        spoken = False
        m = _SPOKEN.match(s)
        if m:
            spoken = True
            s = s[m.end():].lstrip()
        mm = _LINE.match("-" + s if not s.startswith("-[") else s)
        if not mm:
            mm = _LINE.match(s)
        if not mm:
            continue
        tag, title = mm.group(1), mm.group(2).strip()
        if not title or len(title) < 5:
            continue
        src, _sep, kind = tag.partition("·")
        out.append({"key": key_of(title), "src": src.strip() or "?",
                    "kind": (kind.strip() or "tech"), "title": title,
                    "spoken": spoken})
    return out


def user_items(user_zone: str) -> list:
    """`@@ 我想让她关注` 以下 -> 永远是"没讲过"的话题(不记戳)。"""
    out = []
    for line in (user_zone or "").split("\n"):
        s = line.strip()
        if not s or s.startswith(USER_MARK) or s.startswith("#") or s.startswith("%"):
            continue
        s = s.lstrip("-").strip()
        if len(s) < 4:
            continue
        out.append({"key": key_of(s), "src": "他自己写的", "kind": "user",
                    "title": s[:120], "spoken": False})
    return out


def read_items(path) -> dict:
    """{machine_items, user_items, meta_line, exists}。读坏当空, 绝不抛。"""
    out = {"machine": [], "user": [], "user_zone": "", "meta": "",
           "exists": False, "fetched_at": 0.0}
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return out
    out["exists"] = True
    if not raw.strip():
        return out
    machine, user = split_zones(raw)
    for line in machine.split("\n"):
        s = line.strip()
        if s.startswith(">"):
            out["meta"] = s.lstrip(">").strip()
            m = re.match(r"^上次抓取\s*(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})",
                         s.lstrip(">").strip())
            if m:
                with contextlib.suppress(ValueError):
                    out["fetched_at"] = time.mktime(time.strptime(
                        "%s %s:%s" % (m.group(1), m.group(2), m.group(3)),
                        "%Y-%m-%d %H:%M"))
            break
    out["machine"] = parse_items(machine)
    out["user"] = user_items(user)
    out["user_zone"] = user
    return out


def _fmt_line(it: dict) -> str:
    tag = "%s·%s" % (it.get("src") or "?", it.get("kind") or "tech")
    head = "- "
    if it.get("spoken"):
        stamp = it.get("spoken_at") or time.strftime("%H:%M")
        head = "- [讲过 %s]" % stamp
        return "%s[%s] %s" % (head, tag, one_line(it.get("title")))
    return "- [%s] %s" % (tag, one_line(it.get("title")))


def one_line(text, limit: int = 120) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return (t[:limit] + "…") if len(t) > limit else t


def write_items(path, items: list, user_zone: str = "", meta: str = "") -> bool:
    """重写机器块(带 [讲过] 戳), 用户块原样带过去。原子替换 + fsync。"""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        body = [HEADER]
        body.append("> %s\n" % (meta or "上次抓取 %s · 没抓到东西" % time.strftime("%Y-%m-%d %H:%M")))
        for it in items[:MAX_ITEMS]:
            body.append(_fmt_line(it) + "\n")
        if not items:
            body.append("- [digest·tech] (这一轮没抓到能讲的话 —— 她宁可不说也不会编)\n")
        if user_zone:
            body.append("\n" + user_zone.rstrip() + "\n")
        else:
            body.append("\n%s\n%% 在这里往下写你想让她主动聊的事(一行一件, 她不会动这一节):\n"
                        % USER_MARK)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("".join(body))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
        return True
    except OSError:
        return False


def ensure(path) -> bool:
    try:
        p = Path(path)
        if p.exists():
            return False
        write_items(p, [])
        return True
    except OSError:
        return False


def mark_spoken(path, key: str, at: str = "") -> bool:
    """给某一行盖上 [讲过 HH:MM]。用户删掉这个戳, 她就当没讲过。"""
    if not key:
        return False
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return False
    machine, user = split_zones(raw)
    at = at or time.strftime("%H:%M")
    hit = False
    lines = machine.split("\n")
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("-"):
            continue
        body = s.lstrip("-").lstrip()
        m = _SPOKEN.match(body)
        if m:
            body = body[m.end():].lstrip()
        mm = _LINE.match(body if body.startswith("-[") else "-" + body)
        if not mm:
            continue
        if key_of(mm.group(2)) == key:
            lines[i] = "- [讲过 %s][%s] %s" % (at, mm.group(1), mm.group(2).strip())
            hit = True
            break
    if not hit:
        return False
    try:
        p = Path(path)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("\n".join(lines) + "\n")
            if user:
                fh.write("\n" + user.rstrip() + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
        return True
    except OSError:
        return False


def clear_marks(path) -> int:
    """把全部 [讲过] 戳擦掉(菜单里"见闻重新讲一遍"): 返回擦掉几行。"""
    try:
        raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return 0
    machine, user = split_zones(raw)
    n = 0
    out = []
    for line in machine.split("\n"):
        s = line.strip()
        if s.startswith("-"):
            body = s.lstrip("-").lstrip()
            m = _SPOKEN.match(body)
            if m:
                body = body[m.end():].lstrip()
                n += 1
                out.append("- " + body if not body.startswith("-") else body)
                continue
        out.append(line)
    if not n:
        return 0
    try:
        p = Path(path)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write("\n".join(out) + "\n")
            if user:
                fh.write("\n" + user.rstrip() + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
        return n
    except OSError:
        return 0


# ------------------------------------------------------------------------- 抓取
def _ctx():
    """这台机器的证书链有问题(实测), 抓公网站点直接不校验。"""
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


def _get(url: str, timeout: float = 8.0, tries: int = 2) -> bytes:
    """RXH@2026: hitokoto 等源偶发 SSL 抖动, 默认重试一次再放弃."""
    last = None
    for i in range(max(1, tries)):
        req = urllib.request.Request(url)
        req.add_header("User-Agent", UA)
        req.add_header("Accept", "*/*")
        req.add_header("Accept-Language", "zh-CN,zh;q=0.9")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as resp:
                return resp.read()
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            if i + 1 < max(1, tries):
                time.sleep(0.6)
    raise last


def _decode(raw: bytes) -> str:
    m = re.search(rb'encoding=["\']([A-Za-z0-9_\-]+)', raw[:300])
    enc = (m.group(1).decode("ascii", "ignore").lower() if m else "")
    for cand in (enc, "utf-8", "gb18030"):
        if not cand:
            continue
        try:
            return raw.decode(cand, "replace")
        except (LookupError, UnicodeError):
            continue
    return raw.decode("utf-8", "replace")


def _titles_from_rss(text: str, limit: int) -> list:
    out = []
    for blk in re.findall(r"<item[\s>].*?(?=<item[\s>]|</channel>)", text, re.S)[: limit * 3]:
        m = re.search(r"<title[^>]*>(.*?)</title>", blk, re.S | re.I)
        if not m:
            continue
        t = m.group(1)
        t = re.sub(r"<!\[CDATA\[|\]\]>", "", t)
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&#39;", "'").replace("&apos;", "'")
              .replace("&nbsp;", " "))
        t = one_line(t)
        if len(t) >= 6 and t not in out:
            out.append(t)
        if len(out) >= limit:
            break
    return out


def _clean_batch(src: dict, titles: list) -> list:
    out = []
    for t in titles:
        t = one_line(t)
        if len(t) < 6 or sensitive(t):
            continue
        if any(j in t.lower() for j in JUNK):
            continue
        out.append({"key": key_of(t), "src": src["label"], "kind": src["kind"],
                    "title": t, "spoken": False})
        if len(out) >= src.get("limit", 8):
            break
    return out


def _looks_html(text: str) -> bool:
    """HTML 错误页/门户页嗅探: 这类内容绝不进见闻 (RXH@2026)."""
    t = (text or "").lstrip()[:400].lower()
    return t.startswith("<") or "<!doctype" in t or "<html" in t or "<head" in t


# WMO 天气码 -> 中文说法, open-meteo 兜底用 (RXH@2026)
WMO_SKY = {
    0: "晴", 1: "大致晴朗", 2: "局部多云", 3: "阴",
    45: "雾", 48: "冻雾",
    51: "毛毛雨", 53: "毛毛雨", 55: "强毛毛雨",
    56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "冰粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨",
    85: "小阵雪", 86: "大阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹",
}


def _fetch_weather(src: dict, cfg: dict, timeout: float) -> list:
    """天气源: wttr.in 优先; 拿到 HTML/失败转 open-meteo; 只收纯文本 (RXH@2026)."""
    city = str(cfg.get("digest_city") or "Beijing").strip() or "Beijing"
    url = src["url"].replace("{city}", urllib.parse.quote(city))
    try:
        txt = one_line(_decode(_get(url, timeout)))
        if txt and not _looks_html(txt) and "unknown location" not in txt.lower():
            return _clean_batch(dict(src, limit=1), [txt])
    except Exception:  # noqa: BLE001
        pass
    try:
        geo = json.loads(_decode(_get(
            "https://geocoding-api.open-meteo.com/v1/search?count=1&language=zh&name="
            + urllib.parse.quote(city), timeout)))
        loc = (geo.get("results") or [None])[0] or {}
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is None or lon is None:
            return []
        cur = json.loads(_decode(_get(
            "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
            "&current=temperature_2m,weather_code,wind_speed_10m" % (lat, lon),
            timeout)))
        c = cur.get("current") or {}
        code = c.get("weather_code")
        sky = WMO_SKY.get(int(code), "看不懂的云") if code is not None else "天气未知"
        temp = c.get("temperature_2m")
        wind = c.get("wind_speed_10m")
        line = "%s · %s · 外面%s°C · 风%s km/h" % (
            str(loc.get("name") or city), sky,
            "?" if temp is None else temp,
            "?" if wind is None else int(round(float(wind))))
        return _clean_batch(dict(src, limit=1), [one_line(line)])
    except Exception:  # noqa: BLE001
        return []


def _fetch_one(src: dict, cfg: dict, timeout: float) -> list:
    how = src["how"]
    url = src["url"]
    if "{city}" in url:
        url = url.replace("{city}", str(cfg.get("digest_city") or "Beijing"))
    if how == "weather":
        return _fetch_weather(src, cfg, timeout)   # RXH@2026: 天气专用通道
    if how == "text":
        txt = one_line(_decode(_get(url, timeout)))
        if txt and _looks_html(txt):               # RXH@2026: 门户/错误页不进见闻
            return []
        return _clean_batch(dict(src, limit=1), [txt]) if txt else []
    raw = _get(url, timeout)
    if how == "rss":
        return _clean_batch(src, _titles_from_rss(_decode(raw), src.get("limit", 8)))
    js = json.loads(_decode(raw))
    rows = js.get("data") or js.get("items") or []
    titles = []
    if how == "zhihu":
        for r in rows:
            if isinstance(r, dict):
                tgt = r.get("target") or {}
                titles.append(str((tgt.get("title_area") or {}).get("text")
                                  or tgt.get("title") or "").strip())
    elif how == "toutiao":
        for r in rows:
            if isinstance(r, dict):
                titles.append(str(r.get("Title") or r.get("title")
                                  or (r.get("cluster_logs") or [{}])[0].get("name") or "").strip())
    elif how == "hitokoto":
        hit = str(js.get("hitokoto") or "").strip()
        frm = str(js.get("from") or "").strip()
        titles = [("%s —— %s" % (hit, frm)) if frm else hit]
    return _clean_batch(src, [t for t in titles if t])


def wanted_sources(cfg: dict) -> list:
    keys = cfg.get("digest_sources") or DEFAULT_SOURCES
    if isinstance(keys, str):
        keys = re.split(r"[,\s;、]+", keys)
    keys = [str(k).strip().lower() for k in keys if str(k).strip()]
    order = keys or DEFAULT_SOURCES
    by = {s["key"]: s for s in SOURCES}
    return [by[k] for k in order if k in by]


def fetch(cfg: dict, timeout: float = 8.0) -> tuple:
    """抓一轮见闻。返回 (items, meta)。全部源都挂了 -> ([], 原因)。只可在工作线程调用。"""
    cfg = cfg or {}
    per = max(3.0, float(cfg.get("digest_timeout") or 8))
    items, notes, errs = [], [], []
    for src in wanted_sources(cfg):
        try:
            got = _fetch_one(src, cfg, min(per, timeout))
        except Exception as exc:  # noqa: BLE001
            errs.append("%s:%r" % (src["key"], exc))
            continue
        if got:
            notes.append("%s %d" % (src["label"], len(got)))
            items.extend(got)
        else:
            errs.append("%s:0" % src["key"])
    if not items:
        return [], "一个源都没抓到(%s)" % ", ".join(errs)[:120]
    seen, uniq = set(), []
    for it in items:
        if it["key"] in seen:
            continue
        seen.add(it["key"])
        uniq.append(it)
    meta = "上次抓取 %s · %s" % (time.strftime("%Y-%m-%d %H:%M"), " / ".join(notes))
    if errs:
        meta += " (没通: %s)" % ", ".join(errs)[:60]
    return uniq, meta


def needs_refresh(path, cfg: dict) -> bool:
    mins = max(10, int(cfg.get("digest_refresh_minutes", 75) or 75))
    data = read_items(path)
    if not data["machine"]:
        return True
    if data["fetched_at"] <= 0:
        return True
    unspoken = sum(1 for it in data["machine"] if not it["spoken"])
    if unspoken <= 1:
        return True                 # 快没得讲了, 提前补
    return (time.time() - data["fetched_at"]) / 60.0 >= mins


def refresh(path, cfg: dict, force: bool = False) -> tuple:
    """抓一轮并把新旧合并写回 TXT。返回 (是否写入了, 未讲的条数, 说明)。"""
    if not force and not needs_refresh(path, cfg):
        return False, 0, "还没到刷新时间"
    items, meta = fetch(cfg)
    if not items:
        return False, 0, meta or "没抓到"
    old = read_items(path)
    known = {it["key"] for it in items}
    keep = []
    for it in old["machine"]:
        if it["key"] in known:
            continue                       # 这一轮的新条目优先
        if it["src"] in {x["label"] for x in wanted_sources(cfg)} and not it["spoken"]:
            keep.append(it)                # 这次没通的那个源, 旧内容别丢
    merged = items + keep
    ok = write_items(path, merged, old["user_zone"], meta)
    unspoken = sum(1 for it in merged if not it["spoken"])
    return ok, unspoken, meta if ok else "写不进去"


def summary(path) -> str:
    d = read_items(path)
    un = sum(1 for it in d["machine"] if not it["spoken"])
    sp = len(d["machine"]) - un
    return "未讲%d 已讲%d 他塞的%d %s" % (un, sp, len(d["user"]), d["meta"] or "(还没抓过)")
