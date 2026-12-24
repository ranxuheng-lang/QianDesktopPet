# -*- coding: utf-8 -*-
"""千小姐桌宠 · 联网查询模块  (RXH@2026 v19)

职责边界:
    只在用户说出「帮我查查 / 查一下 / 搜一下 / 上网查 / 百度一下 ...」这类**查询话术**、
    且本机**真能联网**时, 才上网搜一次; 搜索结果**只进当轮对话的上下文**,
    由 chat.py 把 format_block() 产出的文本塞给大模型 —— 本模块不落盘、不写记忆、
    不进学习/训练数据, 关掉开关(web_search_enabled=False)就彻底不触发。

风格约定(和 chat.py / learn.py 一致):
    · 只用标准库(urllib / re / json / time / html), 不引第三方;
    · 全程静默容错: 任何对外函数都不向上抛异常, 失败一律返回空 / False / "" ;
    · 每个功能块都打 RXH@2026 v19 水印注释, 方便日后定位这版改动。

RXH@2026 v23(T-B): 搜索结果轻量语义相关性排序 —— 只用标准库(zlib.crc32 hash 词袋
    + 余弦), 新增 _tokens / _bag / _cosine / rank_results; search() 在引擎聚合之后、
    截 top_n 与写缓存之前调 rank_results, 故「缓存里存的就是排好序的」; 并列保持原序
    (稳定排序), 打分链路任何异常都退回原序 —— 绝不因为排序把搜索带崩。同轮给
    web_search_cache_sec 补 TTL 护栏: 0/负数仍是「关缓存」(configui 口径), 正数一律
    钳到 [_MIN_CACHE_SEC, _MAX_CACHE_SEC] = [30, 3600] 秒。

RXH@2026 v25: 给 v23 词法排序加装可选 embedding 语义重排层 —— 新配置键
    web_search_embed_model(空串=关闭, 纯词法), api_base/api_key 沿用 cfg; 唯一网络
    接缝 _embed_fetch(model, texts, base, key, timeout) POST OpenAI 兼容 /v1/embeddings,
    rank_results 一次批量取 query+每条结果的向量后按余弦重排(稳定排序, 并列保原序);
    接缝返回 None / 条数或长度不齐 / 任何异常, 一律静默退回词法序。两参旧调用签名
    完全向后兼容, 排序链路永不抛。

对外 API(chat.py 补丁按此接线):
    search_intent(text) -> (bool命中, str查询词)
    online(cfg)         -> bool
    search(query, cfg)  -> (list[{"title","url","snippet"}], str失败原因"")
    format_block(query, items) -> str        # 注入模型的文本块
    web_ask(text, cfg, on_status=None) -> str# 一站式, 未命中话术返回 ""
    rank_results(query, items, cfg=None) -> list  # RXH@2026 v23 词法排序, v25 起可选 embedding 语义层(search 内部已接)
"""
from __future__ import annotations

import re
import time
import html
import json                          # RXH@2026 v25: embedding 接缝的 payload/响应解析用
import zlib                          # RXH@2026 v23: crc32 做稳定 hash(内置 hash() 跨进程会变)
import urllib.request
import urllib.parse

# ---------------------------------------------------------------------------
# RXH@2026 v19 —— 公共常量与小工具(所有网络调用共用一份 UA, 缺省值集中在这)
# ---------------------------------------------------------------------------

# 常见 Chrome 桌面 UA: 搜索引擎对"裸 Python-urllib"更容易返回空页/验证码
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_DEF_PROBE = 2.0      # 联网探测超时(秒)
_DEF_TIMEOUT = 8.0    # 单个引擎抓取超时(秒)
_DEF_TOP_N = 5        # 最多给几条结果
_MAX_QUERY = 80       # 查询词限长
_MAX_SNIPPET = 240    # 摘要截断长度
# RXH@2026 v20: 结果缓存 + 每小时频控 + 最近一轮来源(给 chat.py 快照用)
_DEF_CACHE_SEC = 600.0    # 同一查询词的结果缓存秒数, 0 = 关
# RXH@2026 v23: 缓存 TTL 护栏 —— 配置写飞了(几秒就过期 / 攥着好几天不放)都不该伤到搜索
_MIN_CACHE_SEC = 30.0     # 正数 TTL 下限; 0 或负数 = 关缓存, 不参与钳制
_MAX_CACHE_SEC = 3600.0   # 正数 TTL 上限(1 小时), 与 configui 滑块上界对齐
_DEF_MAX_HR = 20          # 每小时真搜索上限, <=0 = 不限
_cache = {}               # RXH@2026 v21: 归一化查询词 -> (时间戳, items, why)
_rate = []                # 真搜索发起时刻列表
_last = ("", [])          # 最近一次真搜/缓存命中的 (query, items)

# 简单黑名单: 命中即视为本站导航/广告/无意义链接, 直接丢(够用即可, 不求全)
_BAD_TOKENS = (
    "bing.com/", "microsoft.com", "microsofttranslator.com",
    "wappass.baidu.com", "passport.baidu.com", "i.baidu.com",
    "map.baidu.com", "image.baidu.com", "news.baidu.com/",
    "fanyi.baidu.com", "chrome.google.com", "webcache.googleusercontent",
)


def _num(cfg, key, default):
    """把 cfg[key] 安全读成 float, 缺失/坏值都退回 default。"""
    try:
        return float((cfg or {}).get(key, default))
    except Exception:  # noqa: BLE001 —— 配置脏了就兜底, 绝不抛
        return float(default)


def _pos_int(cfg, key, default):
    """把 cfg[key] 安全读成正整数, 非正/坏值退回 default。"""
    try:
        v = int((cfg or {}).get(key, default))
        return v if v > 0 else int(default)
    except Exception:  # noqa: BLE001
        return int(default)


def _headers(cookie=""):
    """构造一份像浏览器的请求头, 可选带上 Cookie。"""
    hd = {
        "User-Agent": _UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    }
    if cookie:
        hd["Cookie"] = cookie
    return hd


def _strip_tags(s):
    """去标签 + 反转义, 得到纯文本。"""
    try:
        return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()
    except Exception:  # noqa: BLE001
        return (s or "").strip()


def _norm_url(u):
    """URL 归一化, 用于去重: 去 fragment、大小写化 scheme/host、去尾部斜杠。"""
    try:
        parts = urllib.parse.urlsplit(u)
        netloc = parts.netloc.lower()
        path = parts.path.rstrip("/")
        return urllib.parse.urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))
    except Exception:  # noqa: BLE001
        return u


def _is_bad(u):
    """是否为要丢弃的链接(非 http、命中黑名单)。注意保留 baidu.com/link?url= 这类正常跳转。"""
    if not u or not u.startswith("http"):
        return True
    low = u.lower()
    for tok in _BAD_TOKENS:
        if tok in low:
            return True
    return False


def _status(on_status, msg):
    """安全触发状态回调: 回调可能为 None, 也可能自己炸, 全吞掉。"""
    try:
        if callable(on_status):
            on_status(msg)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— 话术识别 search_intent: 命中才搜, 否定/过去式不搜
# ---------------------------------------------------------------------------

# 触发话术(动词性短语), 按长度降序匹配, 保证「帮我查查」优先于「查查」
_TRIGGER_WORDS = [
    "帮我查查", "帮我查一下", "帮我查一查", "帮我查下", "帮我查查", "帮我搜一下",
    "帮我搜索", "帮我查", "帮我搜", "帮我看看", "帮忙查查", "帮忙查",
    "上网查查", "联网查查", "上网查", "联网查", "上网搜", "联网搜", "网上查",
    "查一查", "查一下", "查查看", "查查", "查下", "查查看看",
    "搜索一下", "搜一下", "搜一搜", "搜搜", "搜下", "搜索",
    "百度一下", "谷歌一下", "google一下", "google 一下", "bing一下", "bing 一下",
    "去查", "去搜", "上上网查",
]

# 否定 / 过去式 / 劝退: 出现即判不命中, 防误触发
_NEGATIVE_WORDS = [
    "我查过", "你查过", "他查过", "她查过", "我们查过", "已经查", "刚才查", "之前查",
    "刚刚查", "早查", "查过了", "不是查", "别查", "不用查", "无需查", "不必查",
    "不要查", "没查", "不用上网", "不用联网", "不用搜", "别搜", "无需搜", "不要搜",
]

# RXH@2026 v20: 紧贴触发词左侧的否定前缀(查 2 字窗口), 命中即判不触发
_NEG_BEFORE = ("别", "勿", "莫", "不要", "不用", "不需", "无需", "不必", "不准", "禁止")

# 礼貌前缀: 动词后为空时, 用整句去掉这些前缀当查询词
_POLITE_PREFIXES = [
    "麻烦你", "麻烦", "能不能帮我", "能不能", "你能不能", "你可以帮我", "你可以", "你能",
    "帮我", "帮忙", "请你", "请", "你去", "你", "我", "上网", "联网", "上网上", "去",
]

_TRIGGER_RE = re.compile(
    "|".join(re.escape(w) for w in sorted(_TRIGGER_WORDS, key=len, reverse=True)),
    re.IGNORECASE,
)


def _trim_query(s):
    """压掉首尾标点/空白, 限长 80 字。"""
    s = (s or "").strip()
    s = re.sub(r"^[\s，,。.、！!？?：:；;~～\-—·\"'“”‘’()（）\[\]【】]+", "", s)
    s = re.sub(r"[\s，,。.、！!？?：:；;~～\-—·\"'“”‘’()（）\[\]【】]+$", "", s)
    return s[:_MAX_QUERY].strip()


def search_intent(text) -> tuple:
    """判定一句话是否是「让我去查」的话术。

    命中返回 (True, 查询词); 否则返回 (False, "")。查询词 = 动词后的内容,
    若动词后为空, 退化为「整句去掉礼貌前缀」。绝不抛异常。
    """
    try:
        raw = text if isinstance(text, str) else ("" if text is None else str(text))
        if not raw.strip():
            return (False, "")

        # 1) 否定/过去式防线: 命中任意一条直接判否
        for neg in _NEGATIVE_WORDS:
            if neg in raw:
                return (False, "")

        # 2) 必须出现查询话术, 否则算陈述句 → 不命中
        m = _TRIGGER_RE.search(raw)
        if not m:
            return (False, "")

        # RXH@2026 v20: 触发词紧贴否定前缀(别/不要/不用/无需/不必/勿/莫/不准/禁止/不需)
        # 也判不命中 —— 堵「别帮我查X」这类 v19 列表漏掉的写法; 「能不能帮我查」不受影响,
        # 因为拦的是"以否定词收尾"的前缀, "不能"不在其列。
        pre = raw[max(0, m.start() - 2):m.start()]
        for x in _NEG_BEFORE:
            if pre.endswith(x):
                return (False, "")

        # 3) 动词后的内容即查询词
        query = _trim_query(raw[m.end():])
        if query:
            return (True, query)

        # 4) 动词后为空(如「帮我查查」后面啥也没说) → 用整句去掉礼貌前缀 & 触发词
        cand = raw
        for w in sorted(_TRIGGER_WORDS, key=len, reverse=True):
            cand = cand.replace(w, "")
        for pre in _POLITE_PREFIXES:
            cand = cand.replace(pre, "")
        query = _trim_query(cand) or _trim_query(raw)
        return (True, query)
    except Exception:  # noqa: BLE001 —— 识别失败一律当不命中
        return (False, "")


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— 联网判断 online: 先微软探测, 再必应兜底; 任一超时用 probe 秒
# ---------------------------------------------------------------------------

def online(cfg) -> bool:
    """真联网判断。先读 msftconnecttest.txt, 失败再探 cn.bing.com。永不抛。"""
    probe = _num(cfg, "web_search_probe_sec", _DEF_PROBE)

    # 探针 1: 微软连接测试(能读到指定字样即真联网)
    try:
        req = urllib.request.Request(
            "http://www.msftconnecttest.com/connecttest.txt",
            headers={"User-Agent": _UA},
        )
        with urllib.request.urlopen(req, timeout=probe) as r:
            body = r.read(256).decode("utf-8", "replace")
        if "Microsoft Connect Test" in body:
            return True
    except Exception:  # noqa: BLE001 —— 探针 1 失败, 走兜底
        pass

    # 探针 2: 必应首页兜底
    try:
        req = urllib.request.Request("https://cn.bing.com", headers=_headers())
        with urllib.request.urlopen(req, timeout=probe) as r:
            code = getattr(r, "status", 200)
            got = r.read(256)
        if 200 <= int(code) < 400 and got:
            return True
    except Exception:  # noqa: BLE001
        pass

    return False


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— 各引擎抓取 + 解析(单站失败返回空列表, 交给上层换下一个)
# ---------------------------------------------------------------------------

def _parse_bing(page):
    """解析 <li class="b_algo">…<h2><a href>TITLE</a></h2>…<p>SNIPPET</p>。"""
    items = []
    if not page:
        return items
    try:
        blocks = re.findall(
            r"(?s)<li\b[^>]*b_algo[^>]*>.*?(?=<li\b[^>]*b_algo|</ol>|$)", page)
        for blk in blocks:
            m = re.search(r"(?s)<h2[^>]*>\s*<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", blk)
            if not m:
                continue
            url = m.group(1).strip()
            title = _strip_tags(m.group(2))
            pm = re.search(r"(?s)<p[^>]*>(.*?)</p>", blk)
            snippet = _strip_tags(pm.group(1))[:_MAX_SNIPPET] if pm else ""
            if title and url.startswith("http"):
                items.append({"title": title, "url": url, "snippet": snippet})
    except Exception:  # noqa: BLE001
        return items
    return items


def _parse_baidu(page):
    """备胎引擎, 尽力解析 <h3>…<a href>TITLE</a>; 解析不出就空。摘要非必需。"""
    items = []
    if not page:
        return items
    try:
        # 每条结果取到下一个 <h3 之前, 顺带在块内找一段正文当摘要(拿不到就算了)
        blocks = re.findall(r"(?s)<h3\b.*?(?=<h3\b|</div>\s*</div>\s*</div>|$)", page)
        for blk in blocks:
            m = re.search(r"(?s)<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", blk)
            if not m:
                continue
            url = m.group(1).strip()
            if url.startswith("/"):
                url = "https://www.baidu.com" + url
            title = _strip_tags(m.group(2))
            sm = re.search(r"(?s)<span[^>]*content-right[^>]*>(.*?)</span>", blk)
            if not sm:
                sm = re.search(r"(?s)<div[^>]*c-span-last[^>]*>(.*?)</div>", blk)
            snippet = _strip_tags(sm.group(1))[:_MAX_SNIPPET] if sm else ""
            if title and url.startswith("http"):
                items.append({"title": title, "url": url, "snippet": snippet})
    except Exception:  # noqa: BLE001
        return items
    return items


def _parse_ddg(page):
    """DuckDuckGo html 版: result__a / result__snippet。国内直连常超时, 属正常。"""
    items = []
    if not page:
        return items
    try:
        blocks = re.findall(
            r"(?s)<div[^>]*class=\"[^\"]*result__body[^\"]*\"[^>]*>.*?(?=<div[^>]*class=\"[^\"]*result__body|</div>\s*</div>\s*</div>|$)",
            page)
        if not blocks:
            blocks = [page]
        for blk in blocks:
            m = re.search(r"(?s)<a[^>]*class=\"[^\"]*result__a[^\"]*\"[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", blk)
            if not m:
                continue
            url = urllib.parse.unquote(m.group(1).strip())
            title = _strip_tags(m.group(2))
            sm = re.search(r"(?s)class=\"[^\"]*result__snippet[^\"]*\"[^>]*>(.*?)</a>", blk)
            if not sm:
                sm = re.search(r"(?s)class=\"[^\"]*result__snippet[^\"]*\"[^>]*>(.*?)</", blk)
            snippet = _strip_tags(sm.group(1))[:_MAX_SNIPPET] if sm else ""
            if title and url.startswith("http"):
                items.append({"title": title, "url": url, "snippet": snippet})
    except Exception:  # noqa: BLE001
        return items
    return items


def _fetch(url, timeout, cookie=""):
    """GET 一个网页, utf-8 解码返回(失败返回空串)。"""
    try:
        req = urllib.request.Request(url, headers=_headers(cookie))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def _engine_bing(query, timeout):
    """必应: 先访问首页抓一次性 Cookie 再搜, 拿到空页就在预算内多试几次(递增退避+重新预热)。"""
    q = urllib.parse.quote(query)
    base = "https://cn.bing.com/search?q=" + q + "&setlang=zh-hans&mkt=zh-CN"
    cookie = ""
    try:
        req = urllib.request.Request("https://cn.bing.com/", headers=_headers())
        with urllib.request.urlopen(req, timeout=min(3.0, timeout)) as r:
            for sc in (r.headers.get_all("Set-Cookie") or []):
                cookie += (cookie and "; " or "") + sc.split(";", 1)[0]
            r.read(4096)
    except Exception:  # noqa: BLE001 —— 预热失败也继续直接搜
        cookie = ""

    page = ""
    tries = 0
    while tries < 4:                 # 必应空页是瞬时限流/缺 Cookie, 多试并递增退避
        tries += 1
        page = _fetch(base, timeout, cookie)
        if "b_algo" in page:
            break
        time.sleep(0.4 * tries)
        try:                         # 重新预热首页, 换一组新 Cookie 再战
            req2 = urllib.request.Request("https://cn.bing.com/", headers=_headers())
            with urllib.request.urlopen(req2, timeout=min(3.0, timeout)) as r2:
                ck = ""
                for sc in (r2.headers.get_all("Set-Cookie") or []):
                    ck += (ck and "; " or "") + sc.split(";", 1)[0]
                r2.read(2048)
                if ck:
                    cookie = ck
        except Exception:  # noqa: BLE001
            pass
    return _parse_bing(page)


def _engine_baidu(query, timeout):
    q = urllib.parse.quote(query)
    return _parse_baidu(_fetch("https://www.baidu.com/s?wd=" + q, timeout))


def _engine_ddg(query, timeout):
    q = urllib.parse.quote(query)
    return _parse_ddg(_fetch("https://html.duckduckgo.com/html/?q=" + q, timeout))


# ---------------------------------------------------------------------------
# RXH@2026 v23 —— 轻量语义相关性排序: hash 词袋 + 余弦(纯标准库, 打分链路绝不抛)
#
# 为什么自己排: 引擎给的顺序掺了 SEO/广告/站点权重, 跟「她到底问了什么」关系不大;
# 这里不引第三方、不加载模型, 只做一层极便宜的词袋余弦。排完仍是原来那批条目对象
# (不增不删键、不丢条目), 所以 search() 对外结构一字未改, chat.py 那边完全无感。
# ---------------------------------------------------------------------------

# 切词口径: 英文/数字连续段(已小写) 或 一整段连续中文; 其余字符一律当分隔符丢掉
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")

# 噪声表(保守版): 只过滤最泛的单字虚词/短英文词; 双字组合一律保留 ——
# 「为什么」「多少」这类成词信号正是排序要用的, 宁可漏杀不可错杀。
_STOP_CHARS = frozenset("的了是在和与也都很就呢吗吧啊这那之其为个么什有")
_STOP_WORDS = frozenset(("a", "an", "the", "of", "to", "in", "is", "are", "and",
                         "or", "for", "on", "at", "by", "it", "as", "be"))

# RXH@2026 v23: 排序实际用的词袋维度 —— 256 维时「无关但长」的条目容易和查询词撞槽
# (几条重复字就能凑出假分数), 放到 1024 维碰撞率降到 1/4, 开销仍是微秒级。
_BAG_DIM = 1024


def _tokens(s) -> list:
    """粗切词: 英文数字词(小写) + 中文单字 + 中文相邻双字; 垃圾入参一律回 []。"""
    out = []
    try:
        low = s if isinstance(s, str) else ("" if s is None else str(s))
        low = low.lower()
    except Exception:  # noqa: BLE001 —— 连 str() 都炸的东西, 当没有文本
        return out
    try:
        for m in _TOKEN_RE.finditer(low):
            seg = m.group(0)
            head = seg[0]
            if ("a" <= head <= "z") or ("0" <= head <= "9"):
                if seg not in _STOP_WORDS:      # 英文/数字: 整段就是一个词
                    out.append(seg)
                continue
            n = len(seg)
            for i in range(n):
                if seg[i] not in _STOP_CHARS:   # 中文单字: 太泛的就别占维度了
                    out.append(seg[i])
                if i + 1 < n:                   # 相邻双字: 「海拔」「气温」成词率高
                    out.append(seg[i:i + 2])
    except Exception:  # noqa: BLE001 —— 切词失败顶多是没特征, 不许冒泡到搜索
        return out
    return out


def _bag(tokens, dim=256) -> list:
    """定长 hash 词袋: 槽位 = zlib.crc32(token) % dim, 同词同槽可跨进程复现。"""
    try:
        size = int(dim)
    except Exception:  # noqa: BLE001
        size = 256
    if size <= 0:
        size = 256
    vec = [0.0] * size
    try:
        for tok in (tokens or []):
            try:
                slot = zlib.crc32(str(tok).encode("utf-8")) % size
            except Exception:  # noqa: BLE001 —— 单个脏 token 跳过就好
                continue
            vec[slot] += 1.0
    except Exception:  # noqa: BLE001 —— tokens 压根不可迭代: 交零向量回去
        return vec
    return vec


def _cosine(u, v) -> float:
    """余弦相似度: 维度不齐按短的算; 零向量/脏数据一律 0.0, 绝不抛。"""
    try:
        n = min(len(u), len(v))
        dot = 0.0
        na = 0.0
        nb = 0.0
        for i in range(n):
            a = float(u[i])
            b = float(v[i])
            dot += a * b
            na += a * a
            nb += b * b
        if na <= 0.0 or nb <= 0.0:
            return 0.0
        return dot / ((na ** 0.5) * (nb ** 0.5))
    except Exception:  # noqa: BLE001
        return 0.0


# ---------------------------------------------------------------------------
# RXH@2026 v25 —— 可选 embedding 语义重排: 唯一网络接缝 _embed_fetch + 排序助手 _semantic_order
# ---------------------------------------------------------------------------

_EMBED_TIMEOUT = 6.0   # RXH@2026 v25: embedding 批量调用超时(秒), 定值, 不受 cfg 影响


def _embed_fetch(model, texts, base, key, timeout):
    """RXH@2026 v25: 唯一 embedding 网络接缝 —— POST OpenAI 兼容 /v1/embeddings。

    base 规整: 去首尾空白与尾部斜杠; 已以 /v1 结尾则拼 /embeddings, 否则拼
    /v1/embeddings。key 非空才带 Authorization: Bearer。响应按返回顺序取
    data[i].embedding。参数不齐 / 非 200 / 结构不对 / 任何异常 → 返回 None,
    绝不外抛 —— rank 路径上除本函数外不许再有别的网络调用。
    """
    try:
        if not model or not texts:
            return None
        url = str(base or "").strip().rstrip("/")
        if not url:
            return None
        if url.endswith("/v1"):
            url += "/embeddings"
        else:
            url += "/v1/embeddings"
        headers = {
            "User-Agent": _UA,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if key:
            headers["Authorization"] = "Bearer %s" % (key,)
        payload = json.dumps({"model": model, "input": list(texts)})
        req = urllib.request.Request(url, data=payload.encode("utf-8"),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.getcode() != 200:
                return None
            body = json.loads(resp.read().decode("utf-8", "replace"))
        out = []
        for row in body["data"]:
            emb = row["embedding"]
            if not isinstance(emb, (list, tuple)):
                return None
            out.append([float(x) for x in emb])
        return out
    except Exception:  # noqa: BLE001 —— 接缝只许静默失败, 调用方落回词法序
        return None


def _semantic_order(query, items, cfg):
    """RXH@2026 v25: 批量取 embedding 并按余弦重排; 排不动返回 None 交回词法。

    未配置 / cfg 非 dict-like / 接缝 None / 条数不齐 / 空向量 / 长度不一 /
    数值脏 / 任何异常 —— 一律 None。注意 _bag 是定长词袋而 embedding 向量
    长度以实际模型输出为准, _cosine 对维度不齐只按短的截断算 —— 混长度会
    算出错误分数, 所以这里先要求全体等长, 不等长直接视为失败退词法。
    排序键 (-余弦, 原下标): 并列保原序, 条目原样透传(非 dict 按空文本垫底,
    沿用 v23 口径)。
    """
    try:
        if cfg is None or not hasattr(cfg, "get"):
            return None
        # RXH@2026 v25: 总开关 web_search_embed(默认 False)不打开就不谈,
        # 打开还要求嵌入模型名非空 —— 缺一样直接让位词法, 一次网络都不发。
        if not cfg.get("web_search_embed", False):
            return None
        model = str(cfg.get("web_search_embed_model", "") or "").strip()
        if not model:
            return None
        qtext = query if isinstance(query, str) else str(query or "")
        texts = [qtext]
        for it in items:
            text = ""
            try:
                text = "%s %s" % (it.get("title") or "", it.get("snippet") or "")
            except Exception:  # noqa: BLE001 —— 非 dict 条目按空文本(沿用 v23 口径)
                text = ""
            texts.append(text)
        vecs = _embed_fetch(model, texts, cfg.get("api_base", ""),
                            cfg.get("api_key", ""), _EMBED_TIMEOUT)
        if not isinstance(vecs, list) or len(vecs) != len(texts):
            return None
        clean = []
        dims = set()
        for v in vecs:
            if not isinstance(v, (list, tuple)) or not v:
                return None
            f = [float(x) for x in v]   # 脏数值在这炸掉, 由外层兜底成 None
            dims.add(len(f))
            clean.append(f)
        if len(dims) != 1:              # 向量长度不齐: 视为失败, 不赌 _cosine 截断
            return None
        keyed = [(-_cosine(clean[0], clean[1 + i]), i, it)
                 for i, it in enumerate(items)]
        keyed.sort()                    # 分数降序, 同分看原下标 → 稳定
        return [t[2] for t in keyed]
    except Exception:  # noqa: BLE001 —— 语义层任何磕绊, 整体让位给词法序
        return None


def rank_results(query, results, cfg=None) -> list:
    """RXH@2026 v23: 按「与查询词的语义相关度」重排搜索结果, 并列保原序。

    打分 = query 词袋 与 (title + snippet) 词袋 的余弦, 降序; 用 (-分数, 原下标)
    排序天然稳定。条目对象原样透传(不复制不改造), 空查询 / 无信号 / 非法条目 /
    内部任何异常都退回原序 —— 排序只是加分项, 不许把搜索本身搞砸。

    RXH@2026 v25: 可选第三参 cfg —— web_search_embed_model 非空时先试 embedding
    余弦重排, 排不动静默落回上述词法流程; 不传 cfg = v23 行为一字不变。
    """
    try:
        if not isinstance(results, (list, tuple)):
            return []
        items = list(results)
        if len(items) < 2:
            return items
        # RXH@2026 v25: cfg 指定了 embed 模型就先试语义重排(一次批量拿全部向量);
        # 返回 None 代表未开/取数失败, 继续走下面 v23 词法打分 —— 两参调用
        # (cfg=None) 完全不经过这层, 行为与 v23 一字不动。
        sem = _semantic_order(query, items, cfg)
        if sem is not None:
            return sem
        qvec = _bag(_tokens(query), _BAG_DIM)
        if not any(qvec):                 # 查询词切不出东西: 没依据排, 原序交回
            return items
        keyed = []
        for i, it in enumerate(items):
            text = ""
            try:
                text = "%s %s" % (it.get("title") or "", it.get("snippet") or "")
            except Exception:  # noqa: BLE001 —— 不是 dict 的条目按空文本垫底
                text = ""
            keyed.append((-_cosine(qvec, _bag(_tokens(text), _BAG_DIM)), i, it))
        keyed.sort()                      # 分数降序, 同分看原下标 → 稳定
        return [t[2] for t in keyed]
    except Exception:  # noqa: BLE001 —— 兜底: 排序出错就当没排
        try:
            return list(results)
        except Exception:  # noqa: BLE001
            return []


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— search: 按 engines 顺序逐个试, 带总预算 deadline, 去重/黑名单/取 top_n
# ---------------------------------------------------------------------------

def _parse_engines(cfg):
    """解析 web_search_engines(字符串或 list), 用 [,;，、空格] 切, 只认 bing/baidu/ddg。"""
    raw = (cfg or {}).get("web_search_engines", "bing,baidu")
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[,;，、\s]+", str(raw))
    out = []
    for x in parts:
        x = x.strip().lower()
        if x == "duckduckgo":
            x = "ddg"
        if x in ("bing", "baidu", "ddg") and x not in out:
            out.append(x)
    return out or ["bing", "baidu"]


def _remember(query, items):
    """RXH@2026 v20: 记下最近一轮拿到的条目, 供 last_sources() 查。"""
    global _last
    try:
        _last = (str(query), [dict(it) for it in (items or [])])
    except Exception:  # noqa: BLE001 - 记账失败不影响搜索本身
        pass


def last_sources() -> list:
    """RXH@2026 v20: 最近一次联网搜索的条目列表(拷贝), 只读数据管道; 绝不抛。"""
    try:
        return [dict(it) for it in _last[1]]
    except Exception:  # noqa: BLE001
        return []


def format_sources(items, max_lines=2, max_chars=30) -> list:
    """RXH@2026 v21: 把搜索条目压成给 UI 看的短行 —— 纯格式化, 不联网、不落盘、绝不抛。

    items 即 search()/_last 里那套条目(dict, 键 title/url/snippet), 每条拼成
    "标题 · https://host": host 用 urllib 解析 netloc(只留 scheme://站点, 丢掉又长又脏的
    query/fragment); 解析不出 netloc 就退 scheme://+路径截断, 连 scheme 都没有就截原串。
    标题超 max_chars 截断加省略号 …; 最多产出 max_lines 行; items 为 None/垃圾一律回 []。
    中途任何异常都吞掉, 把已拼好的部分(或 [])交回去 —— UI 不该被搜索模块炸到。
    """
    out = []
    try:
        try:
            nlines = int(max_lines)          # RXH@2026 v21: 参数垃圾化也要有兜底
        except Exception:  # noqa: BLE001
            nlines = 2
        try:
            width = int(max_chars)
        except Exception:  # noqa: BLE001
            width = 30
        if nlines <= 0 or width <= 0:
            return out
        for it in (items or []):
            try:
                if not isinstance(it, dict):
                    continue
                title = str(it.get("title") or "").strip()
                url = str(it.get("url") or "").strip()
                if len(title) > width:       # RXH@2026 v21: 超长标题截断加省略号
                    title = title[:max(1, width - 1)] + "…"
                site = ""
                if url:
                    try:                     # RXH@2026 v21: 站点串只取 netloc, 长路径/参数不进 UI
                        parts = urllib.parse.urlsplit(url)
                        netloc = (parts.netloc or "").lower()
                        scheme = (parts.scheme or "").lower()
                        if netloc:
                            site = "%s://%s" % (scheme or "http", netloc)
                        elif scheme:
                            site = "%s://%s" % (scheme, (parts.path or "")[:24])
                        else:
                            site = url[:40]
                    except Exception:  # noqa: BLE001 - URL 脏到解析不动: 退原串截断
                        site = url[:40]
                if title and site:
                    line = "%s · %s" % (title, site)
                else:
                    line = title or site     # RXH@2026 v21: 缺一条腿也照样给一行
                if line:
                    out.append(line)
                    if len(out) >= nlines:   # RXH@2026 v21: 行数上限
                        break
            except Exception:  # noqa: BLE001 - 单条烂数据不连带其它条目
                continue
    except Exception:  # noqa: BLE001 - 兜底: 拼成什么样就交什么样, 永不抛
        return out
    return out


def search(query, cfg) -> tuple:
    """上网搜索, 返回 (结果列表, 失败原因"")。

    按 engines 顺序逐个引擎试; 每引擎单独 timeout, 并受总预算
    (web_search_timeout_sec * 引擎数 + probe 秒) 封顶, 超时弃后续。
    永不抛异常; 全空时 why="没搜到像样的结果"。
    """
    try:
        query = (query or "").strip()
        if not query:
            return ([], "没有查询词")

        now = time.time()
        # RXH@2026 v21: 缓存键归一化(去掉所有空白 + 统一小写) —— 防「明天 上海」与「明天上海」
        # 这类只差个空格的同义查询各占一格白白绕开缓存; _rate 频控与真搜逻辑一律不动。
        qkey = "".join(query.split()).lower()
        # RXH@2026 v20: 先查 TTL 缓存 —— 命中就原样回, 不占网络也不占频控额度
        cache_sec = _num(cfg, "web_search_cache_sec", _DEF_CACHE_SEC)
        # RXH@2026 v23: TTL 护栏 —— 0/负数仍是「关缓存」(configui: 0=每次都真搜),
        # 只要是正数就钳进 [30, 3600]: 太小等于没缓存白忙, 太大怕她把旧闻当新闻。
        if cache_sec > 0:
            cache_sec = min(max(cache_sec, _MIN_CACHE_SEC), _MAX_CACHE_SEC)
        if cache_sec > 0:
            hit = _cache.get(qkey)
            if hit and (now - hit[0]) < cache_sec:
                _remember(query, hit[1])
                return ([dict(it) for it in hit[1]], hit[2])
        # RXH@2026 v20: 每小时真搜索频控; 超限直接回话术, 一次网络都不碰
        max_hr = int(_num(cfg, "web_search_max_per_hour", _DEF_MAX_HR))
        if max_hr > 0:
            _rate[:] = [t for t in _rate if now - t < 3600.0]
            if len(_rate) >= max_hr:
                return ([], "最近搜得太频繁, 先歇会儿")
        # 真搜一发就记账, 不管成没成
        _rate.append(now)

        top_n = _pos_int(cfg, "web_search_top_n", _DEF_TOP_N)
        per_timeout = _num(cfg, "web_search_timeout_sec", _DEF_TIMEOUT)
        probe = _num(cfg, "web_search_probe_sec", _DEF_PROBE)
        engines = _parse_engines(cfg)
        deadline = time.time() + per_timeout * max(1, len(engines)) + probe

        items, seen = [], set()
        for eng in engines:
            remaining = deadline - time.time()
            if remaining <= 0.2:            # 总预算见底: 丢弃后续引擎
                break
            et = min(per_timeout, remaining)
            try:
                if eng == "bing":
                    got = _engine_bing(query, et)
                elif eng == "baidu":
                    got = _engine_baidu(query, et)
                else:
                    got = _engine_ddg(query, et)
            except Exception:  # noqa: BLE001 —— 单引擎彻底炸掉也不影响换下一个
                got = []

            for it in got or []:
                # RXH@2026 v24: 脏条目逐条跳过 —— 非 dict 会让 it.get 抛 AttributeError,
                # 被外层 try 整个吞掉, 连累同轮好条目一起丢
                if not isinstance(it, dict):
                    continue
                url = it.get("url", "")
                title = (it.get("title", "") or "").strip()
                if not title or _is_bad(url):
                    continue
                key = _norm_url(url)
                if key in seen:
                    continue
                seen.add(key)
                items.append({"title": title, "url": url,
                              "snippet": (it.get("snippet", "") or "").strip()})
            if len(items) >= top_n:
                break

        # RXH@2026 v23: 引擎聚合完先按语义相关度重排, 再截 top_n —— 这样进缓存的、
        # 进 last_sources 的、最后注入模型的, 都是同一份排好序的条目(结构不变)。
        # RXH@2026 v25: 把 cfg 传下去 —— embed 开启时这一轮排序一次性批量取全部向量
        items = rank_results(query, items, cfg)[:top_n]
        why = "" if items else "没搜到像样的结果"
        if cache_sec > 0:
            # 只缓存有货的; 顺手清掉过期条目, 防止字典无限胖
            for k in [k for k, v in _cache.items() if now - v[0] >= cache_sec]:
                _cache.pop(k, None)
            if len(_cache) >= 32:
                _cache.clear()
            _cache[qkey] = (now, [dict(it) for it in items], why)
        if items:
            _remember(query, items)
        return (items, why)
    except Exception:  # noqa: BLE001 —— 兜底: 搜索整体出错也不抛
        return ([], "搜索过程出错了")


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— format_block: 把结果拼成注入模型的说明块(host 从 url 提)
# ---------------------------------------------------------------------------

def format_block(query, items) -> str:
    """生成给大模型看的「联网查询」注入文本。纯字符串拼接, 不联网, 不抛。"""
    try:
        lines = ["【联网查询】我刚在网上搜了「%s」, 这是几条实时结果(原文照录, 不是我的记忆):"
                 % (query or "")]
        got = 0
        for i, it in enumerate(items or [], 1):
            title = (it.get("title") or "").strip()
            url = (it.get("url") or "").strip()
            snippet = (it.get("snippet") or "").strip()
            if not title:
                continue
            try:
                host = urllib.parse.urlparse(url).netloc or url
            except Exception:  # noqa: BLE001
                host = url
            got += 1
            lines.append("%d. %s — %s: %s" % (i, title, host, snippet))
        if not got:
            lines.append("（这次没抓到可用结果）")
        lines.append("回答时自然引用, 结果没写的别编, 拿不准就说不确定并建议他自己点开链接看看。")
        return "\n".join(lines)
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# RXH@2026 v19 —— web_ask: 一站式入口(命中话术 + 开关 + 联网 + 搜索 + 成块)
# ---------------------------------------------------------------------------

def _say_offline():
    return "【联网查询】我试了, 这会儿没连上互联网, 搜不动; 如实告诉他没查到, 别编。"


def sec_query_block(query):
    """RXH@2026 安全铁闸: 「帮我查查我的浏览器密码」这类查询词不得发往搜索引擎。

    命中返回一段写死的说明块(不发任何网络请求); 放行返回 ""。
    判定模块不可用时同样按拒绝处理 —— 联网这条腿宁可闭嘴, 不能把凭据类关键词撒出去。
    """
    try:
        import launcher as _L
        ok, msg = _L.sec_guard_text(query)
    except Exception:                               # noqa: BLE001
        try:
            import secretguard as _sg
            ok, msg = _sg.guard_text(query)
        except Exception:                           # noqa: BLE001
            ok, msg = False, ""
    if ok:
        return ""
    return ("【安全铁闸】这句查询要的是密钥/密码/凭据一类的东西, 我写死了不去搜、不去读、"
            "也不外发, 面板里没有开关能改; 原始请求已挡下(%s)。如实告诉他这一条我不查, "
            "也别拿记忆编。" % (" ".join(str(msg or "").split())[:120],))


def web_ask(text, cfg, on_status=None) -> str:
    """一句话 → 若命中查询话术且开关允许则搜一次, 返回注入块; 否则 ""。

    "" 表示"没触发, 别插话"。离线 / 无结果则返回"如实告知"说明块。绝不抛。
    """
    try:
        # 开关: 显式关掉就彻底不触发(web_search_enabled 缺省 True)
        if not (cfg or {}).get("web_search_enabled", True):
            return ""

        hit, query = search_intent(text)
        if not hit:
            return ""
        if not query:
            query = _trim_query(text if isinstance(text, str) else str(text or ""))

        # RXH@2026 安全铁闸: 查询词出门前的最后一道, 命中就不碰网络
        _blk = sec_query_block(query) or sec_query_block(text)
        if _blk:
            _status(on_status, "这个不查")
            return _blk

        _status(on_status, "上网上网查查…")

        if not online(cfg):
            return _say_offline()

        items, why = search(query, cfg)
        if items:
            _status(on_status, "查到了%d条, 组织答案…" % len(items))
            return format_block(query, items)

        return ("【联网查询】我搜了「%s」, 但%s; 如实告诉他这次没查到, 别编。"
                % (query, why or "没搜到像样的结果"))
    except Exception:  # noqa: BLE001 —— 兜底: 出错就当没触发, 不打扰对话
        return ""


if __name__ == "__main__":  # RXH@2026 v19 冒烟: 真联网跑一条查询
    print(web_ask("帮我查查珠峰海拔多少米", {}, None)[:400])