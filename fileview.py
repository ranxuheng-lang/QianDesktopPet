# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
r"""千小姐的只读眼睛(v14) —— 允许她翻 D 盘和桌面上的文件, 用来回答他的问题。

这个模块存在的全部意义就是"边界", 所以把规矩写在最上面:

  1. **只读**。本模块里不出现任何写/删/改名/移动/执行的调用, 也不给别的模块
     开这个口子; 连打开文件都只用 "rb"。测试里有一条专门扫本模块源码,
     见到 open(...,"w") / os.remove / shutil.move 之类就直接红。
  2. **只准看 settings.json 里 file_view_roots 列出的根**(默认 D:\ 和桌面)。
     路径先展开、再 realpath(顺带把符号链接/junction 解析到真身), 然后做
     大小写不敏感的前缀判定; 判不出来就是越界, 一律拒。
  3. **只在他开口问文件时才翻**。主动搭话永远不带文件上下文 —— 她不该趁他
     没问的时候偷偷去读他的硬盘。没命中"文件类意图"就返回空串, 一个字都不
     往 system 里塞。
  4. **有预算**: 扫描时间 / 条目数 / 读取字节 / 注入字符 四个上限, 超了就停,
     并且在上下文里如实写明"没扫完"。硬盘再大也不能让她一次提问卡住半分钟。
  5. **密钥类内容进上下文之前先打码**, 顺手在上下文里声明打了几个。
  6. 回收站、卷信息、AppData、符号链接名、私钥凭据这类东西硬拒, 他指名道姓
     要读也不给。

对外就三个入口: wants_look(这句话要不要翻) / probe(翻完给 system 的一段话) /
status_line(给 IPC 和日志看的一行状态)。
"""
from __future__ import annotations

import os
import re
import shutil
import time
from collections import deque

import quota    # 名单类配置的唯一实现住在 quota(它顶层只 import 标准库, 不构成环)

try:                                        # 只有 Windows 有, 拿不到就当没注册表
    import winreg
except ImportError:                         # pragma: no cover - 非 Windows
    winreg = None

# ------------------------------------------------------------------ 默认边界
DEFAULT_ROOTS = ["D:\\", "desktop"]         # "desktop" 是别名, 见 desktop_dir()
DEFAULT_MAX_BYTES = 200000                  # 单个文件最多读这么多字节
DEFAULT_MAX_CHARS = 1600                    # 注入 system 的整段上限(字符)
DEFAULT_SCAN_MS = 1500                      # 一次提问最多扫这么久
DEFAULT_MAX_ENTRIES = 20000                 # 最多看过这么多条目(时间先到还是条数先到, 都会如实写进上下文)
DEFAULT_MAX_DEPTH = 6                       # 目录树最多往下走这么深
DEFAULT_LIST_ITEMS = 24                     # 列目录最多报几条
DEFAULT_SEARCH_HITS = 12                    # 搜索/最近/内容命中最多报几条
DEFAULT_EXCERPT_CHARS = 700                 # 单个文件正文最多摘这么多字

# 只肯读正文的扩展名。不在表里的(图片/视频/压缩包/二进制)只报名字、大小、时间。
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json",
    ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".xml", ".html", ".htm", ".css", ".js", ".mjs", ".ts", ".jsx", ".tsx",
    ".py", ".pyi", ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp",
    ".hpp", ".cs", ".php", ".swift", ".m", ".sh", ".bash", ".zsh", ".ps1",
    ".psm1", ".bat", ".cmd", ".sql", ".srt", ".vtt", ".ass", ".lrc", ".tex",
    ".bib", ".gitignore", ".editorconfig", ".properties",
}

# 硬拒： 他指名道姓要读也不给（名字匹配, 大小写不敏感）。
HARD_DENY_NAMES = {
    "$recycle.bin", "system volume information", "config.msi", "msocache",
    "appdata", "local settings", ".ssh", "id_rsa", "id_ed25519", "id_dsa",
    "id_ecdsa", "known_hosts", "authorized_keys", ".netrc", ".pgpass",
    ".git-credentials", ".npmrc", ".yarnrc",
    # 常见凭据存放点： 名字撞上就不翻（宁可少看, 不可漏看）。
    ".env", ".env.production", ".aws", ".azure", ".gnupg", ".docker", ".kube",
    "credentials", "credentials.json", "secrets.json", "secret.json",
    "secrets.yaml", "logins.json", "key3.db", "key4.db", "places.sqlite",
    "cookies", "cookies.sqlite",
}
# 硬拒的扩展名: 密钥/凭据/钥匙串这类, 一律不读正文
HARD_DENY_EXT = {".key", ".pem", ".p12", ".pfx", ".jks", ".keystore", ".kdbx",
                 ".ppk", ".rdp", ".ovpn", ".csc", ".credentials", ".creds"}

# 批量扫描时跳过的目录(不是禁读, 只是不值得把预算花在里头; 指名要读照样读)
SKIP_WALK_NAMES = {
    "node_modules", ".git", ".hg", ".svn", ".tox", ".venv", "venv", "env",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea",
    ".vscode", ".gradle", ".cargo", "target", "dist", "build", "_internal",
    "program files", "program files (x86)", "programdata", "windows",
    "windowsold", "perflogs", "temp", "tmp", "$recycle.bin",
    "system volume information", "recovery", "boot", "efi",
    "microsoft", "windowsapps", "apps", "sdk", "models", "cache",
}

# ------------------------------------------------------------------ 小工具
def _int_cfg(cfg, key, default, lo, hi):
    try:
        v = int((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _float_cfg(cfg, key, default):
    try:
        return float((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def _list_cfg(cfg, key, default):
    """名单类配置: 逐字相同的这几份从 v18.2 起只留一份实现, 口径见 quota.list_cfg。"""
    return quota.list_cfg(cfg, key, default)


def human_size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d%s" % (n, unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024.0
    return "?"


def human_age(ts, now=None) -> str:
    """把 mtime 说成人话: 刚刚 / 40 分钟前 / 3 天前 / 2026-09-11。"""
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return "?"
    now = now if now is not None else time.time()
    d = max(0.0, now - ts)
    if d < 90:
        return "刚刚"
    if d < 5400:
        return "%d 分钟前" % int(d // 60)
    if d < 172800:
        return "%d 小时前" % int(d // 3600)
    if d < 2592000:
        return "%d 天前" % int(d // 86400)
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def snip(s: str, limit: int) -> str:
    """掐到 limit 个字符以内(省略号也算在里头)。"""
    s = str(s or "")
    if len(s) <= limit:
        return s
    return s[:max(1, limit - 1)] + "…"


def one_line(text, limit=120) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return snip(s, limit)


# ------------------------------------------------------------------ 根目录
def desktop_dir() -> str:
    """真实桌面。企业/OneDrive 重定向过的桌面也在注册表里, 优先认它。"""
    if winreg is not None:
        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
                    ) as key:
                raw, _ = winreg.QueryValueEx(key, "Desktop")
            path = os.path.expandvars(str(raw))
            if os.path.isdir(path):
                return os.path.realpath(path)
        except OSError:
            pass
    for cand in (os.path.join(os.path.expanduser("~"), "Desktop"),
                 os.path.join(os.path.expanduser("~"), "桌面")):
        if os.path.isdir(cand):
            return os.path.realpath(cand)
    return ""


def home_dir() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _norm(p: str) -> str:
    """前缀判定用的形态: 统一分隔符、去尾部分隔符、大小写折叠。"""
    s = str(p or "").replace("/", "\\").strip()
    s = s.rstrip("\\")
    return s.casefold()


def roots(cfg) -> list:
    """把配置里的根解析成真实目录, 去重, 不存在的丢掉。一个都不剩就是没权限。"""
    out = []
    for item in _list_cfg(cfg, "file_view_roots", DEFAULT_ROOTS):
        key = item.strip()
        low = key.lower()
        if low in ("desktop", "桌面", "桌面的"):
            key = desktop_dir()
        elif low in ("home", "~", "用户目录"):
            key = home_dir()
        elif low in ("none", "off", ""):
            key = ""
        if not key:
            continue
        try:
            real = os.path.realpath(os.path.abspath(os.path.expandvars(
                os.path.expanduser(key))))
        except OSError:
            continue
        if not os.path.isdir(real):
            continue
        if _norm(real) not in [_norm(x) for x in out]:
            out.append(real)
    return out


def enabled(cfg) -> bool:
    return bool((cfg or {}).get("file_view_enabled", True))


def root_label(cfg) -> str:
    rs = roots(cfg)
    if not rs:
        return "没开(或没有可用的根)"
    desk = _norm(desktop_dir())
    names = []
    for r in rs:
        if _norm(r) == desk:
            names.append("桌面")
        else:
            names.append(r.rstrip("\\") + "\\")
    return " 和 ".join(names)

# ------------------------------------------------------------------ 路径守卫
_TRAIL = " \t\r\n,，。.;；:：、!！?？\"'“”‘’「」『』《》<>()（）[]"


def clean_target(raw: str) -> str:
    """把他话里的路径碎片洗成能用的形态。"""
    s = str(raw or "").strip()
    s = s.strip("`").strip()
    for _ in range(2):
        s = s.strip(_TRAIL)
    s = re.sub(r"^[\"'“”「『《]+", "", s)
    s = s.replace("\\\\", "\\")
    s = os.path.expandvars(os.path.expanduser(s))
    return s.strip()


def _parts(path: str) -> list:
    return [p for p in str(path).replace("/", "\\").split("\\") if p]


_APP_DIR = [""]            # 进程级的"她自己的家"; set_app_dir() 开机时写一次


def set_app_dir(app_dir) -> str:
    """记下她自己那个文件夹, 让不走 resolve 的读正文那条路也认得规矩。"""
    if app_dir:
        _APP_DIR[0] = str(app_dir)
    return _APP_DIR[0]


def _own_homes(app_dir=None) -> list:
    r"""她自己的几个家: 运行目录, 以及看着像"另一份她的安装"的上一级。

    exe 装在 <源码>\千小姐桌宠 里时, 上一级(还有它下面的 _build\stash)放着
    同一份 settings.json / chat_history.json / pet.log —— 那些也是她的配置。
    """
    raw = str(app_dir or _APP_DIR[0] or "").strip()
    if not raw:
        return []
    try:
        home = _norm(os.path.realpath(os.path.abspath(raw)))
    except OSError:
        return []
    out = [home]
    parent = _norm(os.path.dirname(home))
    if parent and parent != home and os.path.isdir(
            os.path.join(parent, "assets")) and os.path.isfile(
                os.path.join(parent, "settings.json")):
        out.append(parent)
    return out


def _sec_denied(path: str) -> str:
    """RXH@2026 安全铁闸: 凭据类路径一律拒读, 写死不可配置。

    判定能力拿不到时按最保守口径拒绝; 本模块的其它规矩(只读/边界/预算)一字未改。
    """
    try:
        import launcher as _L
        ok, why = _L.sec_guard_path(path)
        return "" if ok else (why or "这个文件装着凭据, 我写死了不碰。")
    except Exception:                               # noqa: BLE001
        try:
            import secretguard as _sg
            ok, why = _sg.guard_path(path)
            return "" if ok else (why or "这个文件装着凭据, 我写死了不碰。")
        except Exception:                           # noqa: BLE001
            return "安全模块不可用, 这个文件我不打开。"


def _hard_denied(path: str, app_dir=None) -> str:
    """硬拒: 命中就回一句拒绝理由, 没命中回空串。"""
    _sd = _sec_denied(path)
    if _sd:
        return _sd
    names = [p.casefold() for p in _parts(path)]
    for n in names:
        if n in HARD_DENY_NAMES:
            return "那里头有她不该翻的东西(%s), 她不去" % n
        if n.startswith("$"):
            return "系统保留目录她不看"
    ext = os.path.splitext(names[-1] if names else "")[1]
    if ext in HARD_DENY_EXT:
        return "这类文件(%s)存的是密钥或凭据, 她只读正文会出事, 所以不读" % ext
    base = names[-1] if names else ""
    if base in ("settings.json", "chat_history.json", "pet.log",
                "install.log") or base.endswith(".bak") or ".备份" in base:
        for home in _own_homes(app_dir):
            if _norm(path).startswith(home):
                return "那是她自己的配置和日志, 里头可能有凭据, 她不往上下文里念"
    return ""


def _under(path: str, rs: list) -> str:
    """path 真身落在哪个根底下; 不在任何根里回空串。"""
    n = _norm(path)
    for r in rs:
        m = _norm(r)
        if n == m or n.startswith(m + "\\"):
            return r
    return ""


def _looks_like_app_self(path: str, app_dir) -> bool:
    """路径是不是干脆就在她自己的文件夹里(报越界之前先给她一句像人的理由)。"""
    if not app_dir:
        return False
    s = clean_target(str(path or ""))
    if not s or re.match(r"^[A-Za-z]:[\\/]", s):
        return False
    return bool(_hard_denied(_norm(os.path.join(str(app_dir), s)), app_dir))


def resolve(raw: str, cfg, app_dir=None, must_exist: bool = True,
            roots_only: bool = False) -> tuple:
    """把一个"他嘴里的路径"洗成安全可用的绝对路径。

    返回 (路径, "") 或 (None, 拒绝理由)。越界 / 带 .. / UNC / 符号链接跳到根外
    / 硬拒名单, 全部在这里挡掉。roots_only=True 时连她自己那份文件夹也不算
    (只拿来认他给的片段, 免得随便一个词就撞进她自己的目录)。
    """
    raw0 = str(raw or "").strip()
    if raw0.startswith("\\\\") or raw0.startswith("//"):
        # 洗字符串会把 D:\\x 这种双斜杠压回单斜杠, UNC 得在它压之前先拦掉
        return None, "网络位置(\\\\开头)不在她能看的范围里"
    s = clean_target(raw)
    if not s:
        return None, "没听清是哪个文件或文件夹"
    if ".." in _parts(s):
        return None, "路径里的 .. 她不走, 免得走着走着就出界了"
    base_rs = roots(cfg)
    if not base_rs:
        return None, "现在一个文件夹都不许她看(settings 里 file_view_roots 是空的)"
    rs = list(base_rs)
    ad = ""
    if app_dir and not roots_only:
        # 她自己的文件夹不算"许可能翻的根"(不列、不搜、不进统计),
        # 但她指名念到自己家门口的普通文件时不该被当成越界
        try:
            ad = _norm(os.path.realpath(os.path.abspath(str(app_dir))))
        except OSError:
            ad = ""
        if ad and not any(_norm(r).startswith(ad) for r in rs):
            rs = rs + [ad]

    cands = []
    if re.match(r"^[A-Za-z]:[\\/]", s):
        cands.append(s)
    else:
        stripped = re.sub(r"^(桌面|desktop|D盘|d盘)[的里下中]?[\\/:：\s]*", "", s,
                          flags=re.I).strip(_TRAIL)
        rel = [s] if len(stripped) < 1 else [stripped, s]
        for r in rs:
            for item in rel:
                if item:
                    cands.append(os.path.join(r, item))
    seen = set()
    in_root = ""
    for cand in cands:
        try:
            real = os.path.realpath(os.path.abspath(cand))
        except OSError:
            continue
        if _norm(real) in seen:
            continue
        seen.add(_norm(real))
        # 硬拒名单先判: 哪怕还没确认越不越界, 密钥凭据这类也不该去试
        deny = _hard_denied(real, app_dir)
        if deny:
            return None, deny
        if not _under(real, rs):
            continue
        in_root = real
        if must_exist and not os.path.exists(real):
            continue
        return real, ""
    # 一个都没落进根里: 给一句有用的解释, 而不是干巴巴的"不行"
    if ad and _looks_like_app_self(s, app_dir):
        return None, _hard_denied(_norm(os.path.join(str(app_dir), s)), app_dir)
    if in_root:
        # 范围是对的, 只是她翻遍也没见到这个东西
        return None, "没找到 %s (她只许看 %s, 且得是真存在的)" % (
            one_line(s, 60), root_label(cfg))
    m = re.match(r"^([A-Za-z]):", s)
    if m:
        letter = _norm(m.group(1).upper() + ":")
        if not any(_norm(r).startswith(letter) for r in base_rs):
            return None, "%s盘不在她能看的范围里, 她只看 %s" % (
                m.group(1).upper(), root_label(cfg))
        # 同一块盘上的别处: 说清是"范围外", 不能糊成"没找到"
        return None, "%s 不在她能看的范围里, 她只看 %s" % (
            one_line(s, 60), root_label(cfg))
    return None, "那个位置不在她能看的范围里, 她只看 %s" % root_label(cfg)


def drive_free(path: str) -> str:
    """盘符剩余空间, 只读调用。"""
    try:
        total, used, free = shutil.disk_usage(path or "C:\\")
        return "总共 %s / 已用 %s / 还剩 %s" % (
            human_size(total), human_size(used), human_size(free))
    except OSError:
        return "读不到盘符用量"

# ------------------------------------------------------------------ 有预算的遍历
class _Budget:
    """一次提问的扫描预算: 时间到了或条目数到了就停, 并记下为什么停。"""

    __slots__ = ("deadline", "entries", "used", "dirs", "stopped")

    def __init__(self, ms: float, entries: int):
        self.deadline = time.time() + max(30.0, float(ms)) / 1000.0
        self.entries = int(entries)
        self.used = 0
        self.dirs = 0
        self.stopped = ""

    def room(self) -> bool:
        if self.stopped:
            return False
        if self.used >= self.entries:
            self.stopped = "看过 %d 个条目就到数了" % self.used
            return False
        if time.time() >= self.deadline:
            self.stopped = "扫描时间到上限了"
            return False
        return True

    def add(self, n: int = 1) -> bool:
        self.used += n
        return self.room()


def _is_reparse(entry) -> bool:
    """符号链接 / junction: 一律不跟。跟进去就可能从根里绕到根外。"""
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    try:
        attrs = int(entry.stat(follow_symlinks=False).st_file_attributes)
        return bool(attrs & 0x400)          # FILE_ATTRIBUTE_REPARSE_POINT
    except (OSError, AttributeError, ValueError):
        return False


def walk(starts, budget, max_depth: int = DEFAULT_MAX_DEPTH, skip_bulk: bool = True):
    """广度优先往下走, 产出 (path, is_dir, entry_or_None)。超预算就自己停。

    只读: 全程 scandir + stat, 不碰任何写接口。
    """
    queue = deque()
    for s in starts:
        try:
            if os.path.isdir(s):
                queue.append((s, 0))
        except OSError:
            continue
    while queue:
        path, depth = queue.popleft()
        if not budget.room():
            return
        budget.dirs += 1
        try:
            it = os.scandir(path)
        except OSError:                       # 没权限/正在被删/路径太长
            continue
        with it:
            for entry in it:
                if not budget.add():
                    return
                name = entry.name
                low = name.casefold()
                if low in HARD_DENY_NAMES or low.startswith("$"):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if _is_reparse(entry):
                    continue
                yield entry.path, is_dir, entry
                if is_dir and depth + 1 < max_depth:
                    if skip_bulk and low in SKIP_WALK_NAMES:
                        continue
                    queue.append((entry.path, depth + 1))


# ------------------------------------------------------------------ 读正文
_SECRET_PATS = [
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{8,}"), "密钥串"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "云访问密钥"),
    # Bearer 后面那串(jwt)整条都要挡掉, 但 "Authorization: Bearer" 这个词组本身留着,
    # 免得下面那条通用规则把 "Bearer" 当成值打掉、反而把真令牌漏在后头
    (re.compile(r"(?i)\b(authorization\s*[:=]\s*)?"
                r"(bearer\s+)([A-Za-z0-9_\-\.=]{8,})"), r"\1\2***"),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|access[_-]?key|secret[_-]?key|"
                r"client[_-]?secret|password|passwd|pwd|token|authorization)\b"
                r"(\s*[:=]\s*)([\"\'`]?)(?!(?:Bearer\b))([^\s,;\"\'`]{4,})"), r"\1\2\3***"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "GitHub 令牌"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "Slack 令牌"),
]


def redact(text: str) -> tuple:
    """把像密钥的东西打码, 返回 (正文, 打了几处)。宁可打错, 不可漏过。"""
    n = 0
    out = text
    for pat, rep in _SECRET_PATS:
        out, hit = pat.subn(rep, out)
        n += hit
    return out, n


def collapse(text: str) -> str:
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp936", "big5"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def read_excerpt(path: str, cfg, chars: int = 0) -> tuple:
    """读一个文本文件的头一段。返回 (正文, 说明); 读不了就 (空, 理由)。

    只以 "rb" 打开 —— 这个模块里不许出现别的打开方式。
    """
    cap = chars or _int_cfg(cfg, "file_view_excerpt_chars", DEFAULT_EXCERPT_CHARS,
                            80, 4000)
    max_bytes = _int_cfg(cfg, "file_view_max_bytes", DEFAULT_MAX_BYTES, 1024,
                         4000000)
    deny = _hard_denied(path)
    if deny:
        return "", deny
    ext = os.path.splitext(path)[1].casefold()
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return "", "读不到大小: %s" % exc.__class__.__name__
    if size == 0:
        return "", "这是个空文件(0 字节)"
    if ext not in TEXT_EXT:
        return "", "她只肯读文本类文件; %s 这种她只能报名字和大小" % (ext or "无扩展名")
    if size > max_bytes:
        note_extra = "文件 %s, 比她单次许读的 %s 大, 只读了开头" % (
            human_size(size), human_size(max_bytes))
        want = max_bytes
    else:
        note_extra = "全文 %s, 她整份读完了" % human_size(size)
        want = size
    try:
        with open(path, "rb") as fh:          # noqa: S501 - 只读, 这是本模块的底线
            head = fh.read(min(want, 8192))
            if b"\x00" in head:
                return "", "看着是二进制文件(开头就有 NUL), 她读不出内容"
            fh.seek(0)
            body = fh.read(want)
    except OSError as exc:
        return "", "打不开: %s" % exc.__class__.__name__
    text = collapse(_decode(body))
    if not text:
        return "", "解出来是空的(编码不认识或内容全是被过滤掉的字符)"
    text, hits = redact(text)
    note = note_extra
    if hits:
        note += " · 顺手把 %d 处像密钥的东西打码了" % hits
    if len(text) > cap:
        return text[:cap], note + " · 只摘前 %d 字, 后头 %d 字没带进来" % (
            cap, len(text) - cap)
    return text, note

# ------------------------------------------------------------------ 他这句话是不是在问文件
_PATH_PAT = re.compile(r"[A-Za-z]:[\\/][^\s,，。;；:：\"\'<>|?？!！]{1,200}")
_DRIVE_PAT = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z])\s*盘")
_DESKTOP_PAT = re.compile(r"(?i)桌面|desktop")
_NOUN_PAT = re.compile(r"文件|文件夹|目录|资料|清单|路径|盘|桌面|desktop|文件夹里|"
                       r"\.(?:txt|md|py|json|csv|log|yaml|yml|toml|ini|png|jpg|"
                       r"jpeg|pdf|zip|docx?|xlsx?|pptx?|ipynb|srt)\b")
_READ_V = re.compile(r"打开|读一下|读读|看看内容|看下内容|念一下|摘录|内容")
_FIND_V = re.compile(r"找找|搜一下|搜|搜索|哪个文件|哪份|叫什么|有没有叫|"
                     r"在哪儿|在哪里|放哪|路径是|[找寻]")
_CONTENT_V = re.compile(r"内容里|正文|提到|写了什么|写的是|哪句话|说了什么|关键词|"
                        r"出现.{0,4}次|grep|搜正文|里写着|里头写")
_RECENT_V = re.compile(r"最近|新下载|刚存|刚建|新加的|改动|改过|动过|修改过|最新|"
                       r"昨天|前天|这周|本周")
_SIZE_V = re.compile(r"多大|占多少|占用|多少空间|剩余|还剩|几个|多少|大小|容量|满了")
_STOPWORDS = re.compile(r"(帮我|麻烦|你|她|我|的|了|吗|呢|吧|啊|呀|哦|嗯|请|可以|能|"
                        r"能不能|是不是|看看|看下|瞧|一下|那个|这个|这些|那些|什么|怎么|"
                        r"多少|几个|哪里|在哪|还有|以及|然后|现在|今天|昨天|前天|最近|"
                        r"文件|文件夹|目录|里面|里头|内容|路径|清单|列|搜|找|读|打开|"
                        r"桌面|盘|是不是|有没有|一个|两个|哪些|哪个|哪份|叫|名字|"
    r"正文|内容|提到|写着|写了|说过|出现|讲|讲讲|说|名称|"
                        r"多大|占用|剩余|还剩|空间|大小|多少|几个|一下下)")


def wants_look(text: str) -> bool:
    """他这句话值不值得她去翻文件。

    规矩: 光有"看看"这种动词不算, 必须出现文件类名词 / 显式路径 / 盘符 / 桌面,
    否则就当她是在跟他闲聊, 一个字都不去看。
    """
    s = str(text or "")
    if not s.strip():
        return False
    if _PATH_PAT.search(s) or _DESKTOP_PAT.search(s) or _DRIVE_PAT.search(s):
        return True
    return bool(_NOUN_PAT.search(s))


_STOP_TAIL = ("文件", "文件夹", "目录", "资料", "清单", "名字", "名称", "的", "了",
              "吗", "呢", "吧", "啊", "呀", "哦", "嗯", "里", "中", "上", "下",
              "头", "面", "边", "内", "部", "叫", "为")
_JUNK = {"", "上有", "里有", "里带", "带", "的", "了", "什么", "有", "哪些", "哪个",
         "哪份", "名字", "名称", "叫", "文件", "文件夹", "目录", "清单", "资料",
         "路径", "多少", "多大", "几个", "最近", "改动", "改过", "动过", "修改",
         "内容", "正文", "写了", "写", "看看", "看下", "打开", "读", "找", "搜",
         "桌面", "盘", "空间", "占用", "还剩", "剩余", "大小", "一些", "东西",
         "这个", "那个", "这些", "那些", "怎么", "怎样", "如何", "现在", "今天",
         "昨天", "前天", "这周", "本周", "一个", "两个", "是不是", "有没有"}
# 这些是"东西的类别", 不是名字: 拿它去搜文件名一定搜了个空, 不如老实列目录。
_CATEGORY = {"图片", "照片", "截图", "视频", "电影", "音乐", "歌曲", "文档", "资料",
             "表格", "代码", "程序", "软件", "应用", "游戏", "压缩包", "安装包",
             "电子书", "笔记", "备份", "素材", "文件们", "东西们"}


def _tail_strip(tok: str) -> str:
    """把「桌宠的文件」这种尾巴上的虚词一片片削掉 -> 「桌宠」。"""
    t = str(tok or "")
    changed = True
    while changed and len(t) > 1:
        changed = False
        for tail in _STOP_TAIL:
            if t.endswith(tail) and len(t) > len(tail):
                t = t[: -len(tail)]
                changed = True
                break
    return t


def _keyword(text: str) -> str:
    """从问句里抠出一个用来搜名字的关键词。

    顺序: 引号里的 > 「带X/叫X/名为X/关键词X/搜X/找X」这类明示 > 去掉停用词后
    挑最长的实义片段。抠不准就别抠 —— 宁可回落到"列目录", 也别拿一个虚词
    去全盘搜文件名, 那才是真打扰。
    """
    s = str(text or "")
    m = re.search(r"[「『\"“]([^」』\"”]{1,40})[」』\"”]", s)
    if not m:
        m = re.search(r"《([^》]{1,40})》", s)
    if m:
        return m.group(1).strip()
    for pat in (r"带\s*([^\s,，。?？!！]{1,30})", r"叫\s*(?:做|叫)?\s*([^\s,，。?？!！]{1,30})",
                r"名为\s*([^\s,，。?？!！]{1,30})", r"关键词\s*[:：]?\s*([^\s,，。?？!！]{1,30})",
                r"搜\s*(?:一下|索)?\s*([^\s,，。?？!！]{1,30})",
                r"找\s*(?:一下)?\s*([^\s,，。?？!！]{1,30})",
                r"关于\s*([^\s,，。?？!！的]{1,30})"):
        mm = re.search(pat, s)
        if mm:
            tok = mm.group(1).strip().strip(_TRAIL)
            tok = _tail_strip(tok)
            if len(tok) >= 2 and tok.casefold() not in _JUNK:
                return tok[:40]
    s = _PATH_PAT.sub(" ", s)
    s = _STOPWORDS.sub(" ", s)
    s = re.sub(r"[^\w\u4e00-\u9fff.\-+ ]+", " ", s)
    best = ""
    for tok in s.split():
        tok = _tail_strip(tok.strip(".-+"))
        if (len(tok) < 2 or tok.casefold() in _JUNK or tok in _CATEGORY
                or _FILLER_ONLY.match(tok)):
            continue
        if re.fullmatch(r"[\d.]+", tok):
            continue
        if len(tok) > len(best):
            best = tok
    return best[:40]


# 他指着某个地方说话: 「桌宠文件夹里」「work 目录下」「D盘上」。
# 方位词前面那一段就是位置, 后面那半句才是他真正想要的东西。
_LOC_LONG = ("文件夹里面", "文件夹里", "文件夹内", "文件夹中", "文件夹下", "文件夹",
             "目录里面", "目录里", "目录内", "目录中", "目录下", "目录",
             "里面", "里头", "内部", "下面", "底下", "上头", "上面")
_LOC_SHORT = ("里", "内", "中", "下", "上")
# 单字方位词前后都得像断句才认: 「这里」「中文」「上传一下」不能当位置。
# 「一/了」压在方位词前面是动补("上传一下""看了一遍"), 不是"某个东西下面"。
_LOC_BAD_BEFORE = "这那哪以各该此当就还跟一了"
_LOC_OK_AFTER = re.compile(r"(?:[有是在放都存写叫摆挂留剩缺]|什么|多少|多大|最近|最新|"
                           r"哪|几|怎么|[，,。？?！!；;：:\s]|$)", re.I)
_LOC_FILLER = re.compile(r"^(?:帮我|麻烦|请问|请|你|她|我|想|要|去|到|在|给|看看|看下|"
                         r"瞧瞧|瞧|打开|读|搜|找|列出|列|一下|那个|这个|那些|这些|的)+|"
                         r"(?:的|这个|那个|这|那)+$")
# 纯虚词拼出来的片段不当关键词用: 「都有」「什么东西」这种搜出去一定空。
_FILLER_ONLY = re.compile(r"^[有啥都哪些个东西叫是讲说写放存摆来去就还又也都能看不"
                          r"的啦呀呢吧啊哦嗯哈只一路下点次样儿种块份批]+$")


def _loc_split(sentence: str) -> tuple:
    """「桌宠文件夹里有哪些 py 文件」-> ("桌宠", "有哪些 py 文件")。

    切不出来就返回 ("", 原句)。两字以上的方位词直接切; 单字(里/内/中/上/下)
    要前后都对得上才算, 免得把「这里」「中文」「上传」切成位置。
    """
    s = str(sentence or "")
    if not s:
        return "", ""
    best = None
    for word in _LOC_LONG + _LOC_SHORT:
        start = 0
        while True:
            i = s.find(word, start)
            if i < 0:
                break
            start = i + 1
            if word in _LOC_SHORT:
                if i == 0 or s[i - 1] in _LOC_BAD_BEFORE:
                    continue
                if not _LOC_OK_AFTER.match(s[i + len(word):]):
                    continue
            elif not s[:i].strip():
                continue
            if best is None or (i, -len(word)) < best:
                best = (i, -len(word))
    if best is None:
        return "", s
    i, nlen = best[0], -best[1]
    loc = _LOC_FILLER.sub("", s[:i]).strip().strip("，,。？?！!；;：:、 ").strip()
    if len(loc) < 2:
        return "", s
    return loc, s[i + nlen:]


def _match_root(frag: str, rs) -> str:
    """他喊的是不是某个根本身: 「桌宠文件夹」认到桌宠那个根, 「D盘」认到那块盘, 「桌面」认到真桌面。

    resolve() 只会把片段当根底下的子路径去拼, 所以喊的正是根的名字时得在这儿
    认下来, 不然就一路掉回"整块盘"去了。
    """
    f = str(frag or "").strip().strip("的").strip()
    if not f or not rs:
        return ""
    low = f.casefold()
    m = re.fullmatch(r"([a-z])(?:盘|:|:\\?)?", low)
    if m:
        want = _norm(m.group(1) + ":\\")
        for r in rs:
            if _norm(r).startswith(want):
                return r
        return ""
    if low in ("桌面", "desktop", "我的桌面"):
        desk = _norm(desktop_dir())
        for r in rs:
            if _norm(r) == desk:
                return r
        return ""
    if len(f) < 2:
        return ""
    base = _norm(f)
    for r in rs:
        if _norm(_name_of(r)) == base:
            return r
    # 松一点的"名字对得上个头"只留给光秃秃一个词: 「桌宠的 work」「桌宠\work」
    # 里头还带着下一层, 认成根就把那一层丢了, 那种交给 _frag_path 去拼。
    if re.search(r"[\\/\s的]", f):
        return ""
    for r in rs:
        nm = _norm(_name_of(r))
        if nm and (nm.startswith(base) or base.startswith(nm)):
            return r
    return ""


def _frag_forms(loc: str) -> list:
    """「桌宠的 work」这种带连接词的: 整段和拆开后的每一段都值得试一遍。"""
    out = []
    raw = str(loc or "").strip()
    if not raw:
        return out
    out.append(raw)
    for part in re.split(r"[的\s]+", raw):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out[:4]


def _frag_path(frag: str, cfg, app_dir, rs) -> tuple:
    """把一个当位置说的片段落成真实路径。返回 (路径, 没落到的那一层名)。

    三条路依次试: ① 他写得像条路径(绝对路径 / 根底下的子路径) 就交给 resolve;
    ② 光一个词, 正好是某个根本身的名字(「桌宠文件夹」喊的就是根) 就落到那个根;
    ③ 前半截认得出一个地方(某个根的名字, 或根底下一个真存在的文件夹)、后半截还
    有一层(「桌宠的 work」「桌宠 work」) 就拼到那底下去看; 他要的那一层确实不在,
    就退回上一层, 把缺的那个名字带出去, 让她能说"你说的那层我没找到"。
    自己拼出来的那段路照样过闸: 想爬出上一层的不认, 撞进密钥凭据那一类的也不认。
    """
    f = str(frag or "").strip()
    if not f:
        return "", ""
    cand, _why = resolve(f, cfg, app_dir, roots_only=True)
    if cand:
        return cand, ""
    r = _match_root(f, rs)
    if r:
        return r, ""
    parts = [p for p in re.split(r"[的\s]+|[\\/]+", f) if p]
    if len(parts) >= 2 and ".." not in parts:
        head = _match_root(parts[0], rs)
        if not head:
            # 「桌宠」一般不是根, 只是根底下的一个文件夹(她真身在 X:\QianDemo)
            head = resolve(parts[0], cfg, app_dir, roots_only=True)[0] or ""
        if head:
            deep = os.path.normpath(os.path.join(head, *parts[1:]))
            if _under(deep, [head]) and not _hard_denied(deep, app_dir):
                if os.path.isdir(deep) or os.path.isfile(deep):
                    return deep, ""
                if os.path.isdir(head):
                    return head, parts[-1]
    return "", ""


_FRAG_TAIL = re.compile(r"^\s*(?:这个|那个|那|这)?\s*(?:文件夹|目录|文件夹里|目录里)?"
                        r"\s*(?:里面|里头|里|内|中|下面|底下|下头|那头|这边|那边)"
                        r"(?:\s*(?:有|放|都|是|多大|多少|最近|什么|$|[^\u4e00-\u9fffA-Za-z0-9]))",
                        re.I)


def _frag_hit(sentence: str, kw: str) -> bool:
    """他是不是拿这个片段当一个位置说: 「sub 里有什么」「桌宠文件夹里都有啥」。"""
    s = str(sentence or "")
    k = str(kw or "")
    if not k:
        return False
    i = s.lower().find(k.lower())
    if i < 0:
        return False
    return bool(_FRAG_TAIL.search(s[i + len(k): i + len(k) + 14]))


def _frag_only(sentence: str, cfg, app_dir, rs) -> tuple:
    """"sub 里有什么"这种只给一个片段的说法: 拼不进允许的根里就不认。

    返回 (路径, 片段, 方位词之后那半句话, 没落到的那一层名) 或 (None, "", "", "")。
    先照方位词切出来的那一段找位置(「桌宠文件夹里」-> 「桌宠」), 认不着再退回老办法
    从整句抠一个词; 都认不着就当没这回事, 让 plan() 按原来的动词分类走。后半句话
    单独抠关键词, 省得「桌宠文件夹里有哪些 py 文件」把「夹里有」当成要搜的文件名。
    """
    if not rs:
        return None, "", "", ""
    loc, rest = _loc_split(sentence)
    for form in _frag_forms(loc):
        cand, miss = _frag_path(form, cfg, app_dir, rs)
        if cand:
            return cand, form, rest, miss
    k = _keyword(sentence)
    if not k or not _frag_hit(sentence, k):
        return None, "", "", ""
    # 光是一个词("心里""关注"这种)不算路径线索: 得长得像名字才算
    if not re.search(r"[\\/]", k) and not re.search(
            r"[A-Za-z0-9_.\-]{2,}|[\u4e00-\u9fff]{2,}", k):
        return None, "", "", ""
    cand, miss = _frag_path(k, cfg, app_dir, rs)
    return (cand, k, "", miss) if cand else (None, "", "", "")


def _ext_filter(text: str) -> str:
    m = re.search(r"\.([A-Za-z][A-Za-z0-9]{0,6})\b", str(text or ""))
    if not m:
        return ""
    return "." + m.group(1).casefold()


def _kind_for(path: str, sentence: str, kw: str = "") -> str:
    """定了目标之后, 用他这句话里的动词决定动作(六件事共用这一个口子)。

    指名到某一份文件就是"读正文": 他要的是这份文件里写了什么, 不是去别处搜词。
    """
    if os.path.isfile(path):
        return "read"
    if _SIZE_V.search(sentence):
        return "stats"
    if _RECENT_V.search(sentence):
        return "recent"
    if _CONTENT_V.search(sentence) and kw:
        return "content"              # 在这个目录的正文里找某个词
    if kw and (_FIND_V.search(sentence) or "带" in sentence):
        return "search"               # 他要的是名字里带某个词的东西
    return "list"


def plan(question: str, cfg, app_dir=None) -> dict:
    """把他的一句话翻译成一次动作。返回 None = 不该翻。

    kind: read / list / search / content / recent / stats
    """
    s = str(question or "")
    if not s.strip():
        return None
    rs = roots(cfg)
    if not wants_look(s):
        # 话里既没路径也没"文件/盘/桌面"这类词: 只有"sub 里有什么"这种把
        # 一个片段当位置说的才试一下, 而且必须真对得上号, 否则一个字不翻。
        cand, fk, rest, miss = _frag_only(s, cfg, app_dir, rs)
        if cand is None:
            return None
        fkw = _keyword(rest) if rest else ""
        return {"kind": _kind_for(cand, s, ""), "path": cand, "kw": fkw,
                "ext": _ext_filter(s), "frag": fk, "miss": miss}
    if not rs:
        return {"kind": "denied", "why": "现在一个文件夹都不许她看"}

    m = _PATH_PAT.search(s)
    if m:
        path, why = resolve(m.group(0), cfg, app_dir)
        if path:
            return {"kind": _kind_for(path, s, kw=_keyword(s)), "path": path,
                    "kw": _keyword(s), "ext": _ext_filter(s)}
        if _DRIVE_PAT.search(s) or _DESKTOP_PAT.search(s):
            return {"kind": "denied", "why": why}
        return {"kind": "denied", "why": why}

    # 只提到盘符/桌面, 没给具体路径 -> 作用在对应根上
    scope = None
    dm = _DESKTOP_PAT.search(s)
    if dm:
        desk = _norm(desktop_dir())
        for r in rs:
            if _norm(r) == desk:
                scope = r
                break
        if scope is None:
            return {"kind": "denied",
                    "why": "桌面不在她许可能翻的根里(现在是 %s)" % root_label(cfg)}
    else:
        gm = _DRIVE_PAT.search(s)
        if gm:
            want = _norm(gm.group(1) + ":\\")
            for r in rs:
                if _norm(r).startswith(want):
                    scope = r
                    break
            if scope is None:
                return {"kind": "denied",
                        "why": "%s盘不在她能看的范围里, 她只看 %s" % (
                            gm.group(1).upper(), root_label(cfg))}
        else:
            scope = rs[0]

    kw = _keyword(s)
    ext = _ext_filter(s)
    # 他只给了个片段("sub 里有什么"): 能拼进许可能看的根而且真存在, 就照着走。
    # 拼不进去(越界/硬拒/没这个东西)就当没这回事, 仍旧按原来的动词分类处理。
    cand, fk, rest, miss = _frag_only(s, cfg, app_dir, rs)
    if cand:
        # 位置是方位词前面那一段 -> 关键词改从后半句抠, 别把「桌宠」又当名字搜一遍
        fkw = _keyword(rest) if rest else ""
        return {"kind": _kind_for(cand, s, fkw), "path": cand,
                "kw": fkw, "ext": ext, "frag": fk, "miss": miss}
    kind = _kind_for(scope, s, kw)
    if kind == "list" and _READ_V.search(s) and kw:
        kind = "content"              # "打开桌宠看看里头讲了什么" -> 搜正文
    return {"kind": kind, "path": scope, "kw": kw, "ext": ext}

# ------------------------------------------------------------------ 具体动作
def _name_of(path: str) -> str:
    base = os.path.basename(str(path).rstrip("\\")) or str(path)
    return base


def _desc(path: str, is_dir: bool, now: float) -> str:
    """一个条目的口头描述。stat 失败也不能让整次翻查废掉。"""
    try:
        st = os.stat(path)
    except OSError:
        return _name_of(path) + ("/" if is_dir else "")
    if is_dir:
        return "%s/ (%s)" % (_name_of(path), human_age(st.st_mtime, now))
    return "%s  %s · %s" % (_name_of(path), human_size(st.st_size),
                            human_age(st.st_mtime, now))


def act_list(path, cfg, budget, kw="", ext="") -> list:
    now = time.time()
    limit = _int_cfg(cfg, "file_view_list_items", DEFAULT_LIST_ITEMS, 4, 200)
    dirs, files, skipped = [], [], 0
    try:
        for entry in os.scandir(path):
            if not budget.add():
                break
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                p = entry.path
            except OSError:
                continue
            low = entry.name.casefold()
            if low in HARD_DENY_NAMES or low.startswith("$"):
                skipped += 1
                continue
            if kw and kw.casefold() not in low:
                skipped += 1
                continue
            if ext and not is_dir and os.path.splitext(low)[1] != ext:
                skipped += 1
                continue
            try:
                m = entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                m = 0.0
            (dirs if is_dir else files).append((m, p))
    except OSError as exc:
        return ["她进不去 %s: %s" % (path, exc.__class__.__name__)]
    dirs.sort(reverse=True)
    files.sort(reverse=True)
    items = dirs + files
    head = ["目录 %s: 文件夹 %d 个, 文件 %d 个%s" % (
        path, len(dirs), len(files),
        (", 另有 %d 个不相关或被挡的她没报" % skipped) if skipped else "")]
    out = head
    for _m, p in items[:limit]:
        out.append(_desc(p, os.path.isdir(p), now))
    if len(items) > limit:
        out.append("(还有 %d 条没列出来)" % (len(items) - limit))
    if not items:
        out.append("这里头没有符合的东西")
    return out


def act_search(path, cfg, budget, kw, ext="") -> list:
    if not kw:
        return ["他没说要找什么, 她没动手"]
    hits = []
    depth = _int_cfg(cfg, "file_view_max_depth", DEFAULT_MAX_DEPTH, 1, 12)
    for p, is_dir, _e in walk([path], budget, depth):
        if is_dir:
            continue
        low = os.path.basename(p).casefold()
        if kw.casefold() not in low:
            continue
        if ext and os.path.splitext(low)[1] != ext:
            continue
        try:
            st = os.stat(p)
            hits.append((st.st_mtime, p, st.st_size))
        except OSError:
            hits.append((0.0, p, 0))
        if len(hits) >= 200:
            break
    hits.sort(reverse=True)
    cap = _int_cfg(cfg, "file_view_search_hits", DEFAULT_SEARCH_HITS, 3, 60)
    now = time.time()
    out = ["在 %s 里找名字带「%s」的文件: 找到 %d 个%s" % (
        path, kw, len(hits), ("(先报最近的)" if len(hits) > cap else ""))]
    for m, p, size in hits[:cap]:
        out.append("%s  %s · %s  (%s)" % (_name_of(p), human_size(size),
                                          human_age(m, now),
                                          os.path.dirname(p)))
    if not hits:
        out.append("一个都没有 —— 她只扫到 %s" % (budget.stopped or "扫完为止"))
    return out


def act_content(path, cfg, budget, kw, ext="") -> list:
    if not kw:
        return ["他没说正文里找什么, 她没动手"]
    max_bytes = min(_int_cfg(cfg, "file_view_max_bytes", DEFAULT_MAX_BYTES,
                             1024, 4000000), 60000)
    opens = 0
    hits = []
    depth = _int_cfg(cfg, "file_view_max_depth", DEFAULT_MAX_DEPTH, 1, 12)
    for p, is_dir, _e in walk([path], budget, depth):
        if is_dir or not budget.room():
            continue
        pe = os.path.splitext(p)[1].casefold()
        if pe not in TEXT_EXT or (ext and pe != ext):
            continue
        if _hard_denied(p):
            continue
        try:
            if os.path.getsize(p) > max_bytes:
                continue
            with open(p, "rb") as fh:          # 只读
                raw = fh.read(max_bytes)
            m = os.path.getmtime(p)
        except OSError:
            continue
        opens += 1
        if b"\x00" in raw[:2048]:
            continue
        text = collapse(_decode(raw))
        idx = text.lower().find(kw.casefold())
        if idx < 0:
            continue
        lo = max(0, idx - 60)
        snippet = redact(text[lo:idx + len(kw) + 140])[0]
        hits.append((m, p, snippet))
        if opens >= 240 or len(hits) >= 60:
            budget.stopped = budget.stopped or "正文只翻了 240 个文件就到数了"
            break
    hits.sort(reverse=True)
    cap = _int_cfg(cfg, "file_view_search_hits", DEFAULT_SEARCH_HITS, 3, 60)
    out = ["在 %s 的正文里找「%s」: 翻了 %d 个文本文件, 命中 %d 个" % (
        path, kw, opens, len(hits))]
    for _m, p, snippet in hits[:cap]:
        out.append("%s 里写着: …%s…" % (p, one_line(snippet, 150)))
    if not hits:
        out.append("正文里没有 —— 她翻了 %d 个文件(%s)" % (
            opens, budget.stopped or "扫完了"))
    return out


def act_recent(path, cfg, budget, ext="") -> list:
    depth = _int_cfg(cfg, "file_view_max_depth", DEFAULT_MAX_DEPTH, 1, 12)
    cap = _int_cfg(cfg, "file_view_search_hits", DEFAULT_SEARCH_HITS, 3, 60)
    now = time.time()
    got = []
    for p, is_dir, entry in walk([path], budget, depth):
        if is_dir:
            continue
        if ext and not os.path.basename(p).casefold().endswith(ext):
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        got.append((st.st_mtime, p, st.st_size))
    got.sort(reverse=True)
    out = ["%s 里最近动过的文件(扫过 %d 个条目, %s):" % (
        path, budget.used, budget.stopped or "全扫完了")]
    for m, p, size in got[:cap]:
        out.append("%s  %s · %s  (%s)" % (_name_of(p), human_size(size),
                                          human_age(m, now), os.path.dirname(p)))
    if not got:
        out.append("没看到什么文件")
    return out


def act_stats(path, cfg, budget) -> list:
    depth = _int_cfg(cfg, "file_view_max_depth", DEFAULT_MAX_DEPTH, 1, 12)
    n_files = n_dirs = 0
    total = 0
    big = []
    exts = {}
    for p, is_dir, entry in walk([path], budget, depth):
        if is_dir:
            n_dirs += 1
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        n_files += 1
        total += st.st_size
        e = os.path.splitext(p)[1].casefold() or "(无扩展名)"
        exts[e] = exts.get(e, 0) + 1
        big.append((st.st_size, p))
    big.sort(reverse=True)
    top = sorted(exts.items(), key=lambda kv: -kv[1])[:6]
    out = ["%s: 文件 %d 个, 子目录 %d 个, 合计 %s; 盘符 %s" % (
        path, n_files, n_dirs, human_size(total), drive_free(path))]
    if big:
        out.append("最大的几个: " + " | ".join(
            "%s %s" % (_name_of(p), human_size(s)) for s, p in big[:5]))
    if top:
        out.append("按数量数扩展名: " + " | ".join(
            "%s×%d" % (k, v) for k, v in top))
    out.append("(以上是她在预算内看到的, %s)" % (
        budget.stopped or "这一遍是扫完的"))
    return out

# ------------------------------------------------------------------ 对外: 翻一次
KIND_TEXT = {
    "read": "他想看某个文件的正文",
    "list": "他想看看那个文件夹里有什么",
    "search": "他想找名字里带某个词的文件",
    "content": "他想找正文里写过某个词的文件",
    "recent": "他想知道最近动过哪些文件",
    "stats": "他想知道占了多少地方",
}

_LAST = {"at": 0.0, "kind": "", "target": "", "hits": 0, "ms": 0, "why": ""}

RULES = (
    "用法要求: 这些是她刚刚实时读到的, 可以直接答他; 但别把清单整段念完, "
    "挑他要的那几条说。可以提文件名和所在目录, 别成段复述文件正文。"
    "她只看了 %s, 别的地方一概没看, 也没改没删; 问到范围外的就直说看不了。"
    "内容里被打码成 *** 的东西(密钥/密码)一律不要念出来。"
)

ACTS = {
    "list": lambda p, cfg, b: act_list(p["path"], cfg, b, p.get("kw", ""),
                                       p.get("ext", "")),
    "search": lambda p, cfg, b: act_search(p["path"], cfg, b, p.get("kw", ""),
                                           p.get("ext", "")),
    "content": lambda p, cfg, b: act_content(p["path"], cfg, b, p.get("kw", ""),
                                             p.get("ext", "")),
    "recent": lambda p, cfg, b: act_recent(p["path"], cfg, b, p.get("ext", "")),
    "stats": lambda p, cfg, b: act_stats(p["path"], cfg, b),
}


def _do_read(p, cfg):
    path = p["path"]
    text, note = read_excerpt(path, cfg)
    try:
        st = os.stat(path)
        meta = "大小 %s · 上次改动 %s" % (human_size(st.st_size),
                                        human_age(st.st_mtime))
    except OSError:
        meta = ""
    head = "文件 %s (%s%s)" % (path, meta, (" · " + note) if note else "")
    if not text:
        return [head, "她没读到正文: " + (note or "读不出内容")]
    return [head, "正文节选: <<<" + text + ">>>"]


def probe(question: str, cfg, app_dir=None, log=None) -> str:
    """他问了一句, 该不该翻 / 翻到什么。返回要塞进 system 的一段话(可以空)。

    任何异常都吞掉返回空串 —— 硬盘再怪也不能把他的提问带崩。
    """
    t0 = time.time()
    set_app_dir(app_dir)
    if not enabled(cfg):
        return ""
    try:
        p = plan(question, cfg, app_dir)
    except Exception as exc:                   # noqa: BLE001
        if log:
            log("翻文件意图解析失败: %r" % (exc,))
        return ""
    if not p:
        return ""
    kind = p.get("kind") or ""
    if kind == "denied":
        why = p.get("why") or "那不在她许可能看的范围里"
        _LAST.update({"at": t0, "kind": "denied", "target": "", "hits": 0,
                      "ms": int((time.time() - t0) * 1000), "why": why})
        return "\n".join([
            "【他想让她看文件, 但她被规矩挡住了】",
            "她没去看任何东西。理由: " + why,
            "回他的时候就照实说看不了、以及看不了哪儿, 别装作知道内容。",
        ])
    budget = _Budget(_float_cfg(cfg, "file_view_scan_ms", DEFAULT_SCAN_MS),
                     _int_cfg(cfg, "file_view_max_entries", DEFAULT_MAX_ENTRIES,
                              50, 200000))
    try:
        if kind == "read":
            lines = _do_read(p, cfg)
        else:
            fn = ACTS.get(kind)
            if fn is None:
                return ""
            lines = fn(p, cfg, budget)
    except Exception as exc:                   # noqa: BLE001
        if log:
            log("翻文件失败(%s): %r" % (kind, exc))
        _LAST.update({"at": t0, "kind": kind, "target": str(p.get("path") or ""),
                      "hits": 0, "ms": int((time.time() - t0) * 1000),
                      "why": repr(exc)[:80]})
        return ""
    ms = int((time.time() - t0) * 1000)
    target = p.get("path") or ""
    hits = max(0, len(lines) - 1)
    _LAST.update({"at": t0, "kind": kind, "target": target, "hits": hits,
                  "ms": ms, "why": budget.stopped})
    if log:
        log("她翻了文件: %s · %s · %d 条 · %dms%s" % (
            kind, one_line(target, 60), hits, ms,
            (" · " + budget.stopped) if budget.stopped else ""))
    cap = _int_cfg(cfg, "file_view_max_chars", DEFAULT_MAX_CHARS, 200, 12000)
    head = ["【她刚刚只读地翻了翻他的文件(没有改, 没有删)】",
            "他想干什么: " + KIND_TEXT.get(kind, kind),
            "范围: 只有 %s · 这次看过 %d 个条目, 用了 %d 毫秒%s" % (
                root_label(cfg), budget.used, ms,
                (" · 提前停了: " + budget.stopped) if budget.stopped else "")]
    if p.get("miss"):
        # 他点名的那一层没落着, 她退到了上一层: 这件事得说明白, 别让他以为她在敷衍
        head.append("他说的「%s」在 %s 里没找到, 她列的是上一层" % (
            one_line(p["miss"], 40), p.get("path") or ""))
    body = []
    used = sum(len(x) + 1 for x in head)
    tail = RULES % root_label(cfg)
    room = cap - used - len(tail) - 20
    for ln in lines:
        add = len(ln) + 1
        if used + add > room:
            body.append("(后面还有 %d 行没带进来)" % (len(lines) - len(body)))
            break
        body.append("- " + ln)
        used += add
    return "\n".join(head + body + [tail])


def status_line(cfg, app_dir=None) -> str:
    if not enabled(cfg):
        return "开=0 (settings 里 file_view_enabled=false, 她一个字都不看)"
    last = ""
    if _LAST["at"]:
        last = " 上次=%s %s %d条 %dms%s" % (
            time.strftime("%H:%M:%S", time.localtime(_LAST["at"])),
            _LAST["kind"] or "-", _LAST["hits"], _LAST["ms"],
            (" 停了:" + one_line(_LAST["why"], 24)) if _LAST["why"] else "")
    return "开=1 范围=%s 上限=%s字/%s每文件 扫描=%dms/%d条 深度=%d%s" % (
        root_label(cfg),
        _int_cfg(cfg, "file_view_max_chars", DEFAULT_MAX_CHARS, 200, 12000),
        human_size(_int_cfg(cfg, "file_view_max_bytes", DEFAULT_MAX_BYTES,
                            1024, 4000000)),
        _int_cfg(cfg, "file_view_scan_ms", DEFAULT_SCAN_MS, 50, 20000),
        _int_cfg(cfg, "file_view_max_entries", DEFAULT_MAX_ENTRIES, 50, 200000),
        _int_cfg(cfg, "file_view_max_depth", DEFAULT_MAX_DEPTH, 1, 12), last)

# ------------------------------------------------------------------ IPC 调试入口
def _clip(text: str, limit: int = 460) -> str:
    """IPC 一行回得下就一行, 超了就掐(客户端只 recv 2048 字节)。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return snip(s, limit)


def _ipc_gate(cfg, app_dir) -> str:
    """四个调试口共用同一起手式: 记住她自己的目录, 总闸关了连调试口也一并停。

    回空串 = 可以继续; 否则这一行就是该回给客户端的话。
    """
    set_app_dir(app_dir)
    if not enabled(cfg):
        return "OFF 她没被允许看文件(settings 里 file_view_enabled=false), 调试口也一并停"
    return ""


def _ipc_target(arg: str, cfg, app_dir) -> tuple:
    """调试口里的路径一律过同一个安全口子: 不回空就带着拒绝理由。"""
    path, why = resolve(arg, cfg, app_dir)
    return (path, "") if path else (None, "DENIED " + _clip(why, 200))


def _ipc_gate_and_target(arg: str, cfg, app_dir) -> tuple:
    """FILES / FILEREAD 共用的起手式: 先过总闸, 再把她嘴里的路径落到实处。

    回 (路径, "") 就能接着干; 回 (None, 该行) 就把这句直接还给客户端。
    """
    off = _ipc_gate(cfg, app_dir)
    if off:
        return None, off
    return _ipc_target(arg, cfg, app_dir)


def _ipc_budget(cfg) -> "_Budget":
    return _Budget(_float_cfg(cfg, "file_view_scan_ms", DEFAULT_SCAN_MS),
                   _int_cfg(cfg, "file_view_max_entries", DEFAULT_MAX_ENTRIES,
                            50, 200000))


def ipc_probe(arg: str, cfg, app_dir=None) -> str:
    """FILEPROBE <一句话>: 把她真会注入的那段话原样打出来。"""
    off = _ipc_gate(cfg, app_dir)
    if off:
        return off
    block = probe(arg, cfg, app_dir=app_dir)
    if not block:
        return "NONE 这句话没触发翻文件"
    return _clip(block.replace("\n", " ⏎ "))


def ipc_list(arg: str, cfg, app_dir=None) -> str:
    """FILES <路径>: 列一个目录(等价她真去 list 那一下)。"""
    path, why = _ipc_gate_and_target(arg, cfg, app_dir)
    if not path:
        return why
    if os.path.isfile(path):
        path = os.path.dirname(path)
    return _clip(" | ".join(act_list(path, cfg, _ipc_budget(cfg))))


def ipc_read(arg: str, cfg, app_dir=None) -> str:
    """FILEREAD <文件>: 读正文那一截(打码后)。"""
    path, why = _ipc_gate_and_target(arg, cfg, app_dir)
    if not path:
        return why
    if not os.path.isfile(path):
        return "NOTFILE 那是个目录, 用 FILES 看内容"
    text, note = read_excerpt(path, cfg)
    return _clip("NOTE: %s | 正文: %s" % (note, text or "(没读到)"))


def ipc_search(arg: str, cfg, app_dir=None) -> str:
    """FILESEARCH <关键词>: 在每个允许的根里按名字搜一遍。"""
    off = _ipc_gate(cfg, app_dir)
    if off:
        return off
    kw = clean_target(arg)
    if not kw:
        return "用法: FILESEARCH <关键词>"
    rs = roots(cfg)
    if not rs:
        return "OFF 没有可用的根"
    budget = _ipc_budget(cfg)
    out = []
    for r in rs:
        out.append(act_search(r, cfg, budget, kw))
        if not budget.room():
            break
    return _clip(" ⏎ ".join(x for grp in out for x in grp))
