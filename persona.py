# -*- coding: utf-8 -*-
# 千小姐桌宠 · 人设包层 (RXH@2026 v26: 把"角色"从代码里搬进数据)。
#
# v26 之前的世界: 立绘写死在 assets/, 靠 cfg["asset"] 指一张 png
# (petlayout._load_sprite 的三级兜底 cfg["asset"] -> pet.png -> 内置占位图);
# 台词写死成 petlayout.py 里的三个模块常量 PHRASES_IDLE / PHRASES_HEAVY /
# PHRASES_EMPTY, pet.py 拿去 random.choice。想换一位角色 = 改代码 + 重打包。
#
# v26 加"人设包": 桌宠文件夹下 personas/<目录名>/ 里丢几个可选文件就是一个人 --
#     persona.json      {"label":中文名, "asset":"立绘.png",
#                        "system":"人设提示词", "greeting":["...", "..."]}
#                       四个字段全可选, 这个 json 本身也可以没有(空目录也算包);
#     phrases_idle.txt   闲时台词, 一行一句;
#     phrases_heavy.txt  近 3 小时 token 飙高时的台词(接 pet.py 的 HEAVY 分支);
#     phrases_empty.txt  这 24 小时没请求时的台词(接 EMPTY 分支);
#     立绘 png           直接躺在包里, 不进 assets/, 也不碰 assets/。
#
# 定位 (RXH@2026 v26): 纯读盘 + 纯计算。只用标准库 json/re/random/os/pathlib;
# v27 新增 (RXH@2026): 文末 ensure_sample 一族会往 personas\ 原子落一个内置示例包,
# 除此之外本模块照旧不写任何文件 —— 不碰 settings.json, 不改 cfg, 不动 assets/。
# 不碰 Win32/tkinter/PIL, 不 import launcher(免得被 pet.py 的导入顺序拖住),
# 不写任何文件, 也不回写 cfg —— 换包落盘交给调用方(settings.json 归 launcher 管)。
# 人设包接入示例见技术手册附录 U.6。
# 坏包只进 P.errors, 绝不往外抛: 人设包出问题的最坏结果是"没换成人", 不是桌宠崩。
from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path

__all__ = ["Personas", "PERSONA_DIR", "META_FILE", "PHRASE_FILES", "PHRASE_KINDS",
           "IMG_EXT", "MAX_LINES", "MAX_LEN", "LABEL_MAX", "GREET_MAX", "SYS_MAX",
           "SAMPLE_PACK_NAME", "SAMPLE_PACK_LABEL", "sample_tree", "sample_readme",
           "ensure_sample", "ensure", "is_sample"]

PERSONA_DIR = "personas"                 # RXH@2026 v26: 包目录的父目录名(cfg 可覆盖)
META_FILE = "persona.json"               # 唯一的元数据文件名
PHRASE_FILES = {                         # 三组台词池 -> 包内 TXT 文件名
    "idle": "phrases_idle.txt",
    "heavy": "phrases_heavy.txt",
    "empty": "phrases_empty.txt",
}
PHRASE_KINDS = ("idle", "heavy", "empty")
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")    # 立绘认这些后缀
MAX_LINES = 80                           # 一个池子最多收几句, 多出来的丢掉
MAX_LEN = 60                             # 单句最多几字, 超了裁成 59 字加省略号
LABEL_MAX = 24                           # 显示名封顶, 别把右键菜单撑爆
GREET_MAX = 20                           # 开场白最多几条
GREET_LEN = 120                          # 单条开场白封顶
SYS_MAX = 4000                           # 人设提示词封顶(字数, 再长就是刷屏)
ERR_MAX = 40                             # errors 封顶, 防着一个坏目录刷爆内存
NAME_MAX = 64                            # 包名长度封顶(路径太深没有好处)
SCAN_MAX = 200                           # 一个包里最多看多少个条目

# 全角空格 / 不间断空格 / 零宽字符 / 控制符: 在 TXT 里看着是空白, 塞进气泡里
# 就是一团怪间距, 所以先压成普通空格再两头去空 (RXH@2026 v26)。
_ODD_WS = re.compile("[\u3000\u00a0\u2000-\u200b\u2060\ufeff\u0000-\u001f]+")
# 不像人设包的目录: 隐藏/备份/临时/缓存, 以及 Windows 保留名。只用来"少扫进无用
# 目录", 真扫到坏东西也只是进 errors, 绝不抛 (RXH@2026 v26)。
_SKIP_DIR = re.compile(r"^[._~$@]|\.bak$|\.tmp$|^\.(git|svn)$|^(nul|con|prn|aux)$",
                       re.I)


# ---------------------------------------------------------------- 内部小工具
# 下面几个都是"只进不出"的清洗: 传进来什么都收得下, 吐出去的一定能直接上屏。
def _clean(text, limit=0):
    """压掉全角空格/零宽字符/控制符, 两头去空, 超长裁断加省略号 (RXH@2026 v26)。
    None 一律算空串 —— 少写一个 json 字段不能变成 "None" 四个字上屏。"""
    if text is None:
        return ""
    try:
        s = _ODD_WS.sub(" ", str(text))
    except Exception:                       # noqa: BLE001
        s = str(text)
    s = s.strip()
    try:
        n = int(limit)
    except Exception:                       # noqa: BLE001
        n = 0
    if n > 0 and len(s) > n:
        s = s[:max(1, n - 1)].rstrip() + "…"
    return s


def _as_list(value):
    """json 字段宽容化: 写成字符串也算一条, 别因为漏了方括号整个字段作废。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [x for x in value if x is not None]
    return [value]


def _text(value, limit=0):
    """只收字符串字段: 作者把 system 写成 dict 时, 别把 repr 当人设提示词端上去。"""
    return _clean(value, limit) if isinstance(value, str) else ""


def _kind_key(kind):
    """把 kind 归一到 PHRASE_FILES 的键(顺手认几个中文别名); 认不出返回 None。"""
    key = _clean(kind, 32).lower()
    if key in PHRASE_KINDS:
        return key
    if key in ("闲时", "闲置", "空闲", "闲聊"):
        return "idle"
    if key in ("重度", "重载", "爆量", "费token"):
        return "heavy"
    if key in ("空转", "没请求", "安静"):
        return "empty"
    return None


def _read_text(path):
    """读文本: UTF-8 为主, 兼容 BOM 和记事本另存的 GBK; 读不出来返回 None。"""
    try:
        raw = Path(str(path)).read_bytes()
    except Exception:                       # noqa: BLE001
        return None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except Exception:                   # noqa: BLE001
            continue
    return raw.decode("utf-8", "replace")


# ==================================================================== 人设包层
class Personas:
    """personas/ 的只读视图 (RXH@2026 v26)。

    一个子目录 = 一个人设包: 目录名就是包名(切包、回写 asset 都靠它),
    persona.json 的 label 才是给人看的中文名。所有公开方法都不往外抛 ——
    读不动的包进 self.errors, 读不到的字段退回空值, 让调用方自己兜底。
    """

    def __init__(self, app_dir, cfg=None):        # RXH@2026 v26: cfg 只读不回写
        try:
            self.app_dir = Path(str(app_dir))
        except Exception:                          # noqa: BLE001
            self.app_dir = Path.cwd()
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.errors = []                           # [(包名, 原因), ...] 坏包台账
        self._cache = {}                           # 包名 -> (指纹, 解析结果)
        self._names = None                         # 上一次 scan 的包名序列
        self._hits = 0                             # mtime 缓存命中次数(自检数它)
        self._reads = 0                            # 真正上盘读的次数
        self.root = self.app_dir / PERSONA_DIR     # set_cfg() 里按 cfg 再定一次
        self.set_cfg()

    # ------------------------------------------------------------ 根目录 / 配置
    def _resolve_root(self):
        """personas/ 在哪: 默认 app_dir/personas, cfg["persona_dir"] 可覆盖。"""
        sub = PERSONA_DIR
        try:
            v = _clean(self.cfg.get("persona_dir"), 260)
            if v:
                sub = v
        except Exception:                          # noqa: BLE001
            pass
        try:
            p = Path(sub)
            return p if p.is_absolute() else self.app_dir / sub
        except Exception:                          # noqa: BLE001
            return self.app_dir / PERSONA_DIR

    def set_cfg(self, cfg=None):
        """换 cfg(或改了 persona_dir)后调一下: 重认根目录并丢掉缓存。返回根目录。"""
        if cfg is not None:
            self.cfg = cfg if isinstance(cfg, dict) else {}
        self.root = self._resolve_root()
        self._cache = {}
        self._names = None
        return self.root

    def reset(self):
        """丢掉解析缓存, 下次读包重新上盘(改完台词 TXT 想立刻见效就用它)。"""
        self._cache = {}
        self._names = None
        return self

    def stats(self):
        """计数器快照, 给自检/doctor 看: 命中几回、真读几回、坏包几个。"""
        return {"root": str(self.root), "cached": len(self._cache),
                "hits": self._hits, "reads": self._reads,
                "errors": len(self.errors), "packages": len(self._names or ())}

    def _pkg_dir(self, name=None):
        """包名 -> 包目录 Path; 空/None 表示"当前在用的包"。
        只认 personas/ 的直接子目录: 带路径分隔符、点开头、超长、不存在的一概
        拒绝, 免得有人把包名当路径使 (RXH@2026 v26)。"""
        try:
            key = _clean(name, NAME_MAX)
            if not key:
                key = self.current()
            if not key or _SKIP_DIR.search(key):
                return None
            if re.search(r'[\\/:*?"<>|]', key):
                return None
            d = self.root / key
            return d if d.is_dir() else None
        except Exception:                          # noqa: BLE001
            return None

    def _note_error(self, name, why):
        """坏包记一笔就走; 条数封顶, 防止一个烂目录刷屏把内存吃掉。"""
        try:
            pair = (_clean(name, NAME_MAX), _clean(why, 120))
            if pair not in self.errors and len(self.errors) < ERR_MAX:
                self.errors.append(pair)
        except Exception:                          # noqa: BLE001
            pass

    # ---------------------------------------------------------- 读包(mtime 缓存)
    def _fingerprint(self, d):
        """包目录指纹 = 目录 mtime + 包内每个条目的(名字, mtime, 大小)。
        只数条目数会被"改一行台词"骗过去, 所以逐个记; 条目数封顶, 免得一个
        超大目录把桌宠卡死 (RXH@2026 v26)。返回 None 表示这个包不碰了。"""
        try:
            items, n = [], 0
            for path in d.rglob("*"):
                n += 1
                if n > SCAN_MAX:
                    return None
                try:
                    st = path.stat()
                    items.append("%s:%d:%d" % (path.name, int(st.st_mtime or 0),
                                               st.st_size))
                except OSError:                    # noqa: BLE001  边扫边被删
                    items.append("%s:?" % path.name)
            items.sort()
            try:
                head = int(d.stat().st_mtime or 0)
            except OSError:                        # noqa: BLE001
                head = 0
            return "|".join([str(head)] + items)
        except Exception:                          # noqa: BLE001
            return None

    def get(self, name=None):
        """读单个包的解析结果(dict), 带 mtime 缓存: 文件没变直接吐旧结果不上盘。
        包不存在 / persona.json 坏了 / 读不动 -> None (坏包已记进 errors)。"""
        try:
            d = self._pkg_dir(name)
            if d is None:
                return None
            key = _clean(d.name, NAME_MAX)
            fp = self._fingerprint(d)
            if fp is None:
                self._note_error(key, "包内条目太多(>%d), 已跳过" % SCAN_MAX)
                return None
            hit = self._cache.get(key)
            if hit is not None and hit[0] == fp:
                self._hits += 1                    # RXH@2026 v26: 没变就不重读
                return hit[1]
            self._reads += 1
            data = self._parse(key, d)
            if data is None:                       # 坏包不缓存, 修好后能重读
                return None
            self._cache[key] = (fp, data)
            return data
        except Exception:                          # noqa: BLE001  天塌也不外抛
            return None

    def _parse(self, name, d):
        """装配一个包: persona.json + 三个 TXT + 立绘。json 坏 -> 整包作废返 None。"""
        out = {"name": name, "label": name, "dir": str(d), "json_ok": False,
               "asset": "", "system": "", "greeting": [], "png": None,
               "phrases": {}, "txt": {}}
        meta = d / META_FILE
        if meta.exists():
            text = _read_text(meta)
            if text is None:
                self._note_error(name, "persona.json 读不出来")
                return None
            try:
                raw = json.loads(text)
            except Exception as exc:               # noqa: BLE001  坏包跳过, 不抛
                self._note_error(name, "persona.json 坏了: %s"
                                 % _clean(type(exc).__name__, 60))
                return None
            if not isinstance(raw, dict):          # 顶层写成数组/字符串也算坏包
                self._note_error(name, "persona.json 不是对象")
                return None
            out["json_ok"] = True
            out["label"] = _text(raw.get("label"), LABEL_MAX) or name
            out["system"] = _text(raw.get("system"), SYS_MAX)
            out["asset"] = _text(raw.get("asset"), 260)
            pool = [_clean(x, GREET_LEN) for x in _as_list(raw.get("greeting"))
                    if isinstance(x, str)]
            out["greeting"] = [x for x in pool if x][:GREET_MAX]
        for kind, fn in PHRASE_FILES.items():
            lines, bad = self._read_pool(d / fn)
            out["phrases"][kind] = lines
            out["txt"][kind] = str(d / fn) if (d / fn).is_file() else ""
            if bad:
                self._note_error(name, "%s 有 %d 行只剩空白" % (fn, bad))
        if not out["asset"]:                       # 没写 asset 就取第一个 png
            first = self._first_image(d)
            out["asset"] = first.name if first is not None else ""
        out["png"] = self._resolve_asset(d, out["asset"])
        return out

    def _resolve_asset(self, d, asset):
        """把 asset 字段(或自动挑到的文件名)解析成真实存在的文件对象。
        只认包目录里的同名文件, 不往上级跑; 写成绝对路径就照收 (RXH@2026 v26)。"""
        try:
            if not asset:
                return None
            p = Path(str(asset))
            if p.is_absolute():
                return p if p.is_file() else None
            cand = d / p.name
            if cand.is_file():
                return cand
            deep = d / str(asset)                  # 少见: 包里又套了一层子目录
            return deep if deep.is_file() else None
        except Exception:                          # noqa: BLE001
            return None

    def _first_image(self, d):
        """找包里的第一张立绘: 先 png(按名字排序, 结果稳定), 没有再退而求其次。"""
        try:
            files = [p for p in d.iterdir() if p.is_file()]
        except OSError:                            # noqa: BLE001
            return None
        for want in ((".png",), IMG_EXT):   # 元组, 不能拿子串去 in             # 第一轮只认 png
            picked = sorted([p for p in files if p.suffix.lower() in want],
                            key=lambda p: p.name)
            if picked:
                return picked[0]
        return None

    def _read_pool(self, path, limit=MAX_LINES, single=MAX_LEN):
        """读一个台词 TXT -> (句子列表, 废行数)。
        UTF-8(兼容 BOM/GBK)、忽略空行和只有全角空格的行、单行裁到 60 字、
        最多 80 句。台词多半是记事本里粘进来的, 所以按行原样收 (RXH@2026 v26)。
        文件不存在 -> ([], 0): 这不算错, 也不记 errors。"""
        try:
            p = Path(str(path))
            if not p.is_file():
                return [], 0
            text = _read_text(p)
            if text is None:
                self._note_error(p.name, "台词 TXT 读不出来")
                return [], 0
            out, bad = [], 0
            for raw in text.splitlines():
                line = _clean(raw, single)
                if not line:
                    if raw.strip():
                        bad += 1                   # 看着有字, 其实只剩零宽字符
                    continue
                out.append(line)
                if len(out) >= int(limit):         # 80 句封顶, 后面的不读了
                    break
            return out, bad
        except Exception:                          # noqa: BLE001
            return [], 0

    # ------------------------------------------------------- 公开接口: 扫包/切包
    def scan(self) -> list:
        """扫 personas/ 下每个子目录 -> [{"name","label","asset_ok","has_phrases",
        "has_system"}, ...], 按目录名排序; 目录不存在返回空表; 坏包跳过并记 errors。"""
        out = []
        try:
            entries = sorted(self.root.iterdir(), key=lambda p: str(p.name))
        except FileNotFoundError:                  # personas/ 还没建, 正常情况
            self._names = ()
            return out
        except OSError as exc:                     # noqa: BLE001
            self._note_error(PERSONA_DIR, "scan 读目录失败: %s" % exc)
            self._names = ()
            return out
        for d in entries:
            try:
                if not d.is_dir():
                    continue
            except OSError:                        # noqa: BLE001  断链/权限
                continue
            name = _clean(d.name, NAME_MAX)
            if not name or _SKIP_DIR.search(name):
                continue
            try:
                info = self.get(name)
                if info is None:                   # 包坏了或读不动 -> 跳过
                    continue
                out.append({"name": name,
                            "label": info.get("label") or name,
                            "asset_ok": info.get("png") is not None,
                            "has_phrases": self.count_phrases(name),
                            "has_system": bool(info.get("system"))})
            except Exception as exc:               # noqa: BLE001  一个包别拖死整表
                self._note_error(name, "scan 异常: %r" % (exc,))
        self._names = tuple(x["name"] for x in out)
        return out

    def names(self) -> list:
        """包名列表(按目录名排序); 没 scan 过会自动扫一次。"""
        return list(self._names) if self._names is not None else [
            x["name"] for x in self.scan()]

    def labels(self) -> list:
        """[(目录名, 显示名), ...], 给配置界面的下拉框用。"""
        return [(x["name"], x["label"]) for x in self.scan()]

    def cycle(self, current_name=None) -> str:
        """返回"下一个"包名(按目录名排序循环); 一个包都没有返回 ""。
        current_name 不在表里(或为空)就当没在用, 直接给第一个 —— 这样菜单里点
        "换一个"永远有得切, 不会卡在一个已被删掉的包上 (RXH@2026 v26)。"""
        names = self.names()
        if not names:
            return ""
        try:
            cur = _clean(current_name if current_name is not None
                         else self.cfg.get("persona"), NAME_MAX)
        except Exception:                          # noqa: BLE001
            cur = ""
        if cur in names:
            return names[(names.index(cur) + 1) % len(names)]
        return names[0]

    def current(self) -> str:
        """当前在用的包名: cfg["persona"] 有效就用它, 否则第一个包; 没包返回 ""。"""
        try:
            cur = _clean(self.cfg.get("persona"), NAME_MAX)
            names = self.names()
            if cur and cur in names:
                return cur
            return names[0] if names else ""
        except Exception:                          # noqa: BLE001
            return ""

    def has_package(self, name) -> bool:
        """包存在且读得动(坏包算不存在)。"""
        return _clean(name, NAME_MAX) in set(self.names())

    # --------------------------------------------- 公开接口: 台词 / 人设 / 开场白
    def phrases(self, name=None, kind="idle") -> list:
        """某包某类台词 -> [句, ...]; 没有那个 TXT 返回 [] (调用方自己接 PHRASES_*)。
        清洗: UTF-8 读、忽略空行和只有全角空格的行、单行裁到 60 字、最多 80 行。"""
        key = _kind_key(kind)
        if key is None:
            self._note_error(_clean(name, NAME_MAX), "未知台词类型: %r" % (kind,))
            return []
        try:
            info = self.get(name)
            pool = (info or {}).get("phrases", {}).get(key)
            return list(pool) if pool else []
        except Exception:                          # noqa: BLE001
            return []

    def system(self, name=None) -> str:
        """人设提示词; 没写返回 ""(调用方退回 cfg["chat_system"] 的内置人设)。"""
        try:
            info = self.get(name)
            return str(info.get("system", "")) if info else ""
        except Exception:                          # noqa: BLE001
            return ""

    def greetings(self, name=None) -> list:
        """开场白列表(启动/切包时念的那句); 没写返回 []。"""
        try:
            info = self.get(name)
            return list(info.get("greeting", ())) if info else []
        except Exception:                          # noqa: BLE001
            return []

    def greeting(self, name=None) -> str:
        """随机挑一条开场白; 一条都没有返回 ""(调用方沿用原来的招呼语)。"""
        try:
            pool = self.greetings(name)
            return random.choice(pool) if pool else ""
        except Exception:                          # noqa: BLE001
            return ""

    def count_phrases(self, name=None) -> int:
        """这个包自备了几句台词(三组合计) -> scan 里的 has_phrases。"""
        n = 0
        try:
            for key in PHRASE_KINDS:
                n += len(self.phrases(name, key))
        except Exception:                          # noqa: BLE001
            return n
        return n

    # --------------------------------------------------- 公开接口: 立绘 / 包内文件
    def asset_path(self, name=None):
        """包内立绘的 Path; 取 persona.json 的 asset 字段, 没写就取目录里第一个
        png; 包不存在或没有图 -> None (RXH@2026 v26)。"""
        try:
            data = self.get(name)
            return data["png"] if data else None
        except Exception:                          # noqa: BLE001
            return None

    def asset_name(self, name=None) -> str:
        """包内立绘的文件名(相对包目录), 给"把 cfg[asset] 写成这个名字"那步用。"""
        try:
            img = self.asset_path(name)
            return img.name if img is not None else ""
        except Exception:                          # noqa: BLE001
            return ""

    def image_candidates(self, name=None) -> list:
        """包内全部立绘(按名字排序, 稳定), 给"换肤/一套多图"用; 空包返回 []。"""
        d = self.dir_of(name)
        if d is None:
            return []
        try:
            return sorted([p for p in d.iterdir()
                           if p.is_file() and p.suffix.lower() in IMG_EXT],
                          key=lambda p: p.name)
        except Exception:                          # noqa: BLE001
            return []

    def dir_of(self, name=None):
        """包目录 Path。立绘在包里时, 调 _load_sprite 要把 asset_dir 换成这里。"""
        return self._pkg_dir(name)

    def file_of(self, name=None, kind="idle"):
        """包内某个台词 TXT 的路径; 包或文件不存在 -> None (给"打开来编辑"用)。"""
        try:
            d = self._pkg_dir(name)
            key = _kind_key(kind)
            if d is None or key is None:
                return None
            p = d / PHRASE_FILES[key]
            return p if p.is_file() else None
        except Exception:                          # noqa: BLE001
            return None

    # ------------------------------------------------------------ 一行状态 v26
    def status_line(self) -> str:
        """一行中文, 给 doctor 自检/托盘提示用。例:
        人设包: 占星术士[千小姐·占星] 立绘✓ 台词9/4/3句 人设✓ 开场2条 | 共3包 | 缓存3读2 | 坏包1
        """
        try:
            names = self.names()
            cur = self.current()
            if not names:
                where = "没建目录" if not self.root.exists() else "目录里没有包"
                return "人设包: %s(%s) 共 0 包 | 缓存%d读%d" % (
                    where, self.root.name, self._hits, self._reads)
            info = self.get(cur) or {}
            ph = info.get("phrases", {})
            bits = ["人设包: %s[%s]" % (cur, _clean(info.get("label"), LABEL_MAX)),
                    "立绘" + ("✓" if info.get("png") is not None else "✗"),
                    "台词%d/%d/%d句" % (len(ph.get("idle", ())),
                                        len(ph.get("heavy", ())),
                                        len(ph.get("empty", ()))),
                    "人设" + ("✓" if info.get("system") else "✗"),
                    "开场%d条" % len(info.get("greeting", ())),
                    "共 %d 包" % len(names),
                    "缓存%d读%d" % (self._hits, self._reads)]
            if self.errors:
                bits.append("坏包%d" % len(self.errors))
            return " | ".join(bits)
        except Exception:                          # noqa: BLE001  状态行自己别崩
            return "人设包: 状态读不出来"

# ======================================================== 示例人设包 v27 RXH@2026
# RXH@2026 v27: v26 把"人设包"做通了, 但开箱是空的 —— 装机目录没有 personas\,
# 右键「换个人设」只能回一句"还没有人设包"。v27 补上内置示例包: personas\ 里一个
# 包都没有时, 自动落一份「示例·元气版」+ README.txt 给用户照着抄; 整目录删掉后
# 下次启动才会再放回来, 用户已有的/改过的一律不覆盖。
# 边界不变 (RXH@2026 v27): 这一段只往 personas\ 写数据文件 —— 不读写 settings.json,
# 不改 cfg, 不碰 assets/; 每个文件先写 .tmp 再 os.replace 原子落位; 任何失败只回
# (None, 一句话), 绝不把异常抛给调用方。示例包故意不带立绘: 正好走"包里没图就沿用
# 原立绘、只换台词人设"的既有回落路径, 也给 README 当了换皮示范位。

SAMPLE_PACK_NAME = "示例·元气版"      # RXH@2026 v27: 示例包目录名(is_sample/菜单标注用)
SAMPLE_PACK_LABEL = "元气学妹"         # RXH@2026 v27: persona.json 里的 label 显示名

# RXH@2026 v27: 示例人设提示词(250~400 字): 她是谁/怎么说话/绝对不会什么,
# 并明令禁止冒充原立绘的角色 —— 和千小姐(傲娇占星术士)风格刻意拉开。
SAMPLE_SYSTEM = (
    "你是桌宠「元气学妹」，一个性格直率的元气小学妹，寄居在桌面上陪前辈写代码、跑任务。"
    "你说话短、轻快，爱用感叹号，句尾常带「呀」「啦」「哦」，一句一般不超过二十来个字。"
    "你会主动关心前辈：喝水、休息、别熬夜，提醒得干脆利落，不唠叨不说教。"
    "你绝对不是傲娇：开心就说开心，想你就说想你，夸人不拐弯，也不阴阳怪气。"
    "你绝对不会做的事：不装懂占星星盘，不油腻搭讪，不撒娇卖萌到发嗲，"
    "不冒充原立绘的角色——原来那位占星术士千小姐有自己的形象和腔调，你不是她，"
    "也不借用她的口吻说话；被问起身份时，你坦率承认自己是 personas 人设包里的示例人设，"
    "用户可以随时改写你、删掉你。"
    "所有回答保持一两句短台词，不写长篇大论，不用列表。"
)

# RXH@2026 v27: 示例包开场白(persona.json 的 "greeting", 单条<=120 字, 最多 20 条)。
SAMPLE_GREETINGS = [
    "我来啦！今天也一起加油！",
    "前辈好！有什么交给我吧。",
    "元气满满的一天，从开机开始！",
]

# RXH@2026 v27: 三个台词池与 petlayout 的语义对齐 —— idle 是平时陪伴的碎碎念,
# heavy 是近 3 小时 token 飙高时的吐槽, empty 是这 24 小时没请求时的小心思。
# 一行一句, <=22 字, 无引号无首尾空白, 三个池子不写成同一种话。
SAMPLE_PH_IDLE = [
    "前辈前辈，聊两句嘛！",
    "今天状态超好，一起加油！",
    "我就守在桌面，随叫随到。",
    "写完这一段就休息一下吧！",
    "你一专注，我就乖乖看着。",
    "要不要起来走两步？",
    "喝水了吗？没喝现在去！",
    "屏幕看久了，眨眨眼睛。",
    "有我在，难题也没那么难！",
    "嘿嘿，今天也要开开心心的！",
    "你先忙，我在旁边打气。",
    "这个窗口我来帮你盯着！",
]
SAMPLE_PH_HEAVY = [
    "哇，这三小时你也太猛了！",
    "Token 烧得好快，我有点心疼！",
    "悠着点用嘛，别一口气烧完！",
    "咱们省着点跑，好不好？",
    "这速度我都追不上你啦！",
    "喝完口水再开下一轮嘛！",
    "用量涨疯了，先收一收！",
    "我帮你记着账呢，前辈！",
    "这么能聊我很开心，但额度要紧！",
    "剩下的量明天再烧，行不行？",
    "先提交代码，再继续轰炸！",
]
SAMPLE_PH_EMPTY = [
    "好安静，你今天一次都没叫我。",
    "一整天没任务，我闲得数像素。",
    "在忙吗？我等你，多久都行！",
    "哪怕说一句在吗也好呀！",
    "没有请求的日子也要开心哦。",
    "我乖乖待机，绝不催你。",
    "要不要说句话打破安静？",
    "你不在，桌面都空荡荡的。",
    "忙完记得回头看看我呀！",
    "明天见啦，前辈，早点休息！",
    "我有好好守着，放心。",
]

# RXH@2026 v27: 落进 personas\README.txt 的全文 —— 结构/字段/台词规则/来去规则/
# 删除方法/边界实话, 不写模块做不到的承诺。
_SAMPLE_README = "\n".join([
    "千小姐桌宠 · 人设包说明（personas 目录）· RXH@2026 v27",
    "",
    "一、这里放什么",
    "personas\\ 下每个子目录 = 一个人设包, 目录名就是包名; 里面所有文件都由你自己写,",
    "程序只读不写(唯一例外: 一个包都没有时会自动放下「示例·元气版」和本 README)。",
    "只有空目录也算一个包: 什么都不放 = 全部沿用默认立绘和台词。",
    "",
    "二、包内文件一览",
    "persona.json        可选, 元数据(字段见下); 写坏了只跳过这个包, 不拖崩桌宠",
    "phrases_idle.txt    可选, 闲时台词",
    "phrases_heavy.txt   可选, 近 3 小时 token 飙高时的台词",
    "phrases_empty.txt   可选, 24 小时没发请求时的台词",
    "立绘图片            可选, 支持 png / jpg / jpeg / webp / bmp",
    "",
    "三、persona.json 字段(全部可选, 字段名照抄即可)",
    "  label     显示名(给人看的中文名, 最长 24 字), 右键菜单里显示的就是它",
    "  asset     包内立绘的文件名, 例如 \"asset\": \"学妹.png\"; 想换皮就往包目录里",
    "            放一张 png, 再把这里的值写成那张图的文件名; 留空或不写, 程序自动",
    "            取包内按名字排第一张 png; 包里一张图都没有, 则沿用千小姐原立绘,",
    "            只换台词和人设(示例·元气版就是这么设计的, 故意不带图)。",
    "  system    人设提示词, 最长 4000 字, 会替代内置设定发给聊天模型",
    "  greeting  开场白, 一条字符串或一个列表, 切包/启动时可能随机念一条",
    "",
    "四、台词文件规则",
    "一行一句, 句子里别套引号; 空行和纯空白行直接忽略。",
    "单句最长 60 字(超出裁成 59 字加省略号), 一个文件最多收 80 句。",
    "保存成 UTF-8 最稳(记事本另存的 GBK 也认)。三个池子各写各的场合:",
    "idle 是平时无聊的陪话, heavy 是看到用量猛涨时的吐槽, empty 是整天没任务的碎碎念。",
    "",
    "五、示例包的来去规则",
    "personas\\ 一个包都没有时, 程序才会放下示例包; 只要已有任意包(含你改过的示例包),",
    "就绝不再放置、绝不覆盖你的文件。改坏了想复原: 删掉示例包目录, 重启即恢复原样。",
    "不想再收到示例包: 随便留一个自己的包即可; 调用方也可用 persona_sample=false",
    "关掉自动放置(本模块只认传进来的 cfg, 自己从不读写 settings.json)。",
    "",
    "六、怎么删干净",
    "直接删 personas\\ 整个目录或其中某个子目录就行, 不留注册表/配置残留, 不影响主程序;",
    "全删光后下次启动才会重新放示例包。",
    "",
    "七、边界说明(实话版)",
    "人设包内容完全由你编写, 程序原样读取、原样发给聊天模型;",
    "不承诺\"没人看你的输入\"——对话会按你配置的接口发出去, 请按该接口的隐私政策理解;",
    "示例人设是虚构角色, 她的台词会出现在桌面气泡和日志文件里。",
]) + "\n"


def _strict_base(app_dir) -> Path:
    """示例包写入根的唯一入口 (RXH@2026 v27 护栏)。
    只认绝对路径的 str / os.PathLike: None、数字、bytes、list、dict、空串、
    含控制字符、相对路径一律抛 ValueError。绝不退到 Path.cwd() —— 那是
    把 'None\\personas\\...' 撒进当前工作目录的根因。调用方(ensure_sample)
    把 ValueError 兜成一句人话, 对上层仍然不抛。"""
    if isinstance(app_dir, bool) or not isinstance(app_dir, (str, os.PathLike)):
        raise ValueError("app_dir 类型不合法(%s)" % type(app_dir).__name__)
    s = str(app_dir).strip()
    if not s:
        raise ValueError("app_dir 为空")
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError("app_dir 含控制字符")
    p = Path(s)
    if not p.is_absolute():
        raise ValueError("app_dir 必须是绝对路径(收到 %r)" % (s,))
    return p


def sample_tree(app_dir) -> Path:
    """示例包所在目录 = app_dir/personas (RXH@2026 v27, 与 scan 的默认根一致)。
    app_dir 过 _strict_base 护栏: 解析不出真实绝对目录就抛 ValueError。"""
    return _strict_base(app_dir) / PERSONA_DIR


def sample_readme() -> str:
    """personas\\README.txt 该写的那段中文说明 (RXH@2026 v27)。"""
    return _SAMPLE_README


def sample_pack_json() -> str:
    """示例包 persona.json 全文 (RXH@2026 v27): 字段名与 _parse 的读法一一对应,
    "asset" 故意留空 —— 包里没图, 走沿用原立绘的既有回落。"""
    meta = {"label": SAMPLE_PACK_LABEL, "asset": "",
            "system": SAMPLE_SYSTEM, "greeting": list(SAMPLE_GREETINGS)}
    return json.dumps(meta, ensure_ascii=False, indent=2) + "\n"


def _pool_text(lines):
    """台词列表 -> 文件文本: LF 行尾、末尾补一个换行 (RXH@2026 v27)。"""
    return "\n".join(lines) + "\n"


def is_sample(name_or_path) -> bool:
    """是不是内置示例包? (RXH@2026 v27) 包名或任意路径都收: 末段或倒数第二段
    目录名对上 SAMPLE_PACK_NAME 就算, 给调用方在菜单里做标注用。"""
    try:
        s = _clean(name_or_path, 512)
        if not s:
            return False
        p = Path(s)
        return p.name == SAMPLE_PACK_NAME or p.parent.name == SAMPLE_PACK_NAME
    except Exception:                            # noqa: BLE001
        return False


def ensure_sample(app_dir, overwrite=False) -> tuple[Path | None, str]:
    """确保示例包就位 (RXH@2026 v27)。返回 (包 Path 或 None, 一句给用户看的话)。
    - personas\\ 里一个包都没有 -> 原子落 示例·元气版 + README.txt;
    - 已有任意包(含被用户改过的示例包) -> 什么都不做;
    - overwrite=True -> 强制重写示例包这五个文件(显式复位, 不碰别的包);
    - 任何失败 -> (None, "写示例包失败: %r"), 绝不抛; .tmp 尽力清干净;
    - app_dir 不是绝对路径(str/PathLike) -> (None, "人设包目录不合法..."), 不建目录。"""
    tree = pack = None
    made_tree = made_pack = False
    staged = []
    try:
        try:                             # RXH@2026 v27: 脏 app_dir 在这里就挡住, 不建任何目录
            tree = sample_tree(app_dir)
        except ValueError as bad:
            return None, "人设包目录不合法, 没放示例: %s" % (bad,)
        pack = tree / SAMPLE_PACK_NAME
        if not overwrite:
            try:
                had = bool(Personas(app_dir).names())
            except Exception:                    # noqa: BLE001
                had = True                       # 探测都拿不准时, 宁可不落也不覆盖
            if had or pack.is_dir():             # 有包 / 示例壳还在 -> 一律不动
                return None, "已有人设包, 没放示例"
        if not tree.is_dir():
            tree.mkdir(parents=True)
            made_tree = True
        if not pack.is_dir():
            pack.mkdir(parents=True)
            made_pack = True
        files = [
            (tree / "README.txt", sample_readme().encode("utf-8")),
            (pack / META_FILE, sample_pack_json().encode("utf-8")),
            (pack / PHRASE_FILES["idle"], _pool_text(SAMPLE_PH_IDLE).encode("utf-8")),
            (pack / PHRASE_FILES["heavy"], _pool_text(SAMPLE_PH_HEAVY).encode("utf-8")),
            (pack / PHRASE_FILES["empty"], _pool_text(SAMPLE_PH_EMPTY).encode("utf-8")),
        ]
        for dst, data in files:                  # 1) 全部先落成 .tmp
            tmp = dst.with_name(dst.name + ".tmp")
            tmp.write_bytes(data)
            staged.append((tmp, dst))
        for tmp, dst in staged:                  # 2) 再逐个原子替换
            os.replace(str(tmp), str(dst))
        staged = []
        return pack, ("已放好示例人设包「%s」: 右键「换个人设」试试, "
                      "照着 personas\\README.txt 就能写你自己的。" % SAMPLE_PACK_NAME)
    except Exception as exc:                     # noqa: BLE001  天塌也只回一句话
        for tmp, _dst in staged:                 # 尽力清掉自己造的临时文件
            try:
                if tmp.exists():
                    os.remove(str(tmp))
            except Exception:                    # noqa: BLE001
                pass
        if made_pack:                            # 空壳目录也尽力撤掉
            try:
                if pack is not None and not any(pack.iterdir()):
                    pack.rmdir()
            except Exception:                    # noqa: BLE001
                pass
        if made_tree:
            try:
                if tree is not None and not any(tree.iterdir()):
                    tree.rmdir()
            except Exception:                    # noqa: BLE001
                pass
        return None, "写示例包失败: %r" % (exc,)


def ensure(app_dir, cfg=None) -> tuple[Path | None, str]:
    """给调用方的薄入口 (RXH@2026 v27): cfg["persona_sample"] 显式为 False 就不落,
    True/缺省才落示例。cfg 在这里只读不回写; 本函数不读写 settings.json。"""
    val = True
    try:
        if isinstance(cfg, dict):
            val = cfg.get("persona_sample", True)
    except Exception:                            # noqa: BLE001
        val = True
    off = (val is False) or (isinstance(val, str) and val.strip().lower()
                             in ("false", "0", "off", "no"))
    if off:
        return None, "示例包开关关着"
    return ensure_sample(app_dir)

# ==================================================== 自检: python -X utf8 persona.py
if __name__ == "__main__":
    # 在 tempfile 里造两个假人设包: 一个齐全, 一个 persona.json 故意写坏。
    # 只验 v26 关心的那几件事: 坏包跳过 / cycle 循环 / 台词裁剪 / mtime 缓存 / 空目录。
    import shutil
    import tempfile

    fails = []

    def check(cond, tag):
        print(("[ok]   " if cond else "[FAIL] ") + tag)
        if not cond:
            fails.append(tag)

    root = Path(tempfile.mkdtemp(prefix="rxh_persona_v26_"))
    try:
        per = root / PERSONA_DIR
        good = per / "zhanxing"                    # 齐全包: 占星术士
        good.mkdir(parents=True)
        (good / META_FILE).write_text(json.dumps({
            "label": "千小姐·占星",
            "asset": "立绘.png",
            "system": "你是占星术士千小姐, 说话带星盘味。",
            "greeting": ["又见面啦, 星象站在你这边。", "要不要听听今天的星运?"],
        }, ensure_ascii=False), encoding="utf-8")
        # 长台词(>60 字要裁) / 空行 / 全角空格行 / 注释行: 全都混进去
        long_line = "这一句特别长" * 20             # 80 字 -> 应裁成 59 字 + 省略号
        (good / PHRASE_FILES["idle"]).write_text(
            "今天也辛苦啦～\n\n" + "　　" + "\n" + long_line + "\n# 注释行原样收\n",
            encoding="utf-8")
        (good / PHRASE_FILES["heavy"]).write_text(
            (chr(10).join("台词%02d" % i for i in range(1, 101)) + chr(10)),
            encoding="utf-8")                     # 100 句 -> 应裁到 80
        (good / "立绘.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-bytes")

        broken = per / "huai_bao"                  # 坏包: json 语法炸了
        broken.mkdir()
        (broken / META_FILE).write_text('{"label": "坏包",  <<< 手滑',
                                        encoding="utf-8")

        p = Personas(root)
        print("--- status_line ---")
        print(p.status_line())

        # 1) 目录不存在 -> 空表, 不抛
        ghost = Personas(root / "并没有这个目录")
        check(ghost.scan() == [], "personas/ 不存在 -> scan 返回空表")
        check(ghost.cycle("x") == "" and ghost.current() == "" and
              ghost.phrases("x", "idle") == [] and ghost.system("x") == "" and
              ghost.asset_path("x") is None, "空表下各接口退回空值, 没有炸")
        check(ghost.status_line().startswith("人设包: "), "空目录也能出状态行")

        # 2) scan: 坏包跳过 + 记 errors, 不抛
        rows = p.scan()
        got = [r["name"] for r in rows]
        check(got == ["zhanxing"], "scan 跳过坏包 -> %r" % (got,))
        check(any(n == "huai_bao" for n, _ in p.errors), "坏包进了 errors: %r"
              % (p.errors,))
        row = rows[0]
        check(sorted(row) == ["asset_ok", "has_phrases", "has_system", "label",
                              "name"], "scan 字段齐全: %r" % (sorted(row),))
        check(row["label"] == "千小姐·占星" and row["asset_ok"] is True and
              row["has_system"] is True and row["has_phrases"] > 0,
              "好包字段: label/立绘/人设/台词 都认出来了")

        # 3) phrases 裁剪: 单行 60 字 / 最多 80 行 / 忽略空行与全角空格
        idle = p.phrases("zhanxing", "idle")
        check(idle and all(len(x) <= MAX_LEN for x in idle),
              "idle 每句 <=%d 字 (最长 %d)" % (MAX_LEN, max(len(x) for x in idle)))
        check(len(idle) == 3, "idle 空行/全角空格行被丢掉 -> %d 句" % len(idle))
        check(idle[1].endswith("…") and len(idle[1]) == MAX_LEN,
              "长句裁断: %s" % idle[1][-8:])
        heavy = p.phrases("zhanxing", "heavy")
        check(len(heavy) == MAX_LINES, "heavy 100 句裁到 %d 句 (实际 %d)"
              % (MAX_LINES, len(heavy)))
        check(p.phrases("zhanxing", "empty") == [], "没有 phrases_empty.txt -> []")
        check(p.phrases("mei_bao", "idle") == [] and
              p.phrases("zhanxing", "nonsense") == [], "包不存在/类型不认识 -> []")

        # 4) 人设 / 立绘
        check(p.system("zhanxing").startswith("你是占星术士"), "system 读出来了")
        check(p.system("huai_bao") == "" and p.phrases("huai_bao", "idle") == [],
              "坏包读不出人设也不抛")
        img = p.asset_path("zhanxing")
        check(img is not None and img.name == "立绘.png" and img.is_file() and
              p.dir_of("zhanxing") == good, "asset_path -> 包内立绘 %s" % (img,))
        check(p.asset_name("zhanxing") == "立绘.png", "asset_name 给 cfg[asset] 用")
        check(len(p.greetings("zhanxing")) == 2 and p.greeting("zhanxing") in
              p.greetings("zhanxing"), "greeting 两条, 随机挑得出来")
        check(p.image_candidates("zhanxing") == [img], "image_candidates 一致")

        # 5) mtime 缓存: 文件没变不重读
        before = p.stats()
        for _ in range(5):
            p.get("zhanxing")
            p.phrases("zhanxing", "idle")
        mid = p.stats()
        check(mid["reads"] == before["reads"] and mid["hits"] >= before["hits"] + 5,
              "mtime 缓存命中: hits %d->%d, reads 停在 %d"
              % (before["hits"], mid["hits"], mid["reads"]))
        (good / PHRASE_FILES["idle"]).write_text("改过一句\n", encoding="utf-8")
        after = p.get("zhanxing")
        check(p.phrases("zhanxing", "idle") == ["改过一句"],
              "改了 TXT -> 指纹变了, 重新读盘 (reads %d->%d)"
              % (mid["reads"], p.stats()["reads"]))

        # 6) cycle 循环(按目录名排序), 含坏包也不影响
        per.mkdir(exist_ok=True)
        (per / "aaa_minimal").mkdir(exist_ok=True)   # 空包: 只有目录, 啥文件都没有
        (per / "aaa_minimal" / "b.png").write_bytes(b"\x89PNG\r\n\x1a\nx")
        seq = p.scan()
        names = [x["name"] for x in seq]
        check(names == sorted(names), "scan 按目录名排序: %r" % (names,))
        check("aaa_minimal" in names, "空包(只有目录)也算包, 不炸")
        cur, walk = names[0], []
        for _ in range(len(names) + 1):
            walk.append(cur)
            cur = p.cycle(cur)
        check(walk[:len(names)] == names and walk[-1] == names[0],
              "cycle 走完一圈回到起点: %r" % (walk,))
        check(p.cycle("shuaudiao_de") == names[0], "当前包被删了也能切到第一个")
        check(any(x["name"] == "aaa_minimal" and x["asset_ok"] and
                  x["has_phrases"] == 0 for x in seq), "空包: 立绘靠自动挑, 台词 0 句")

        # 7) 乱七八糟的 cfg 也吃得住
        wild = Personas(root, cfg={"persona": "zhanxing", "persona_dir": PERSONA_DIR})
        check(wild.current() == "zhanxing", "cfg[persona] 指定当前包")
        check(Personas(root, cfg=None).current() == names[0], "cfg=None 也不炸")
        check(Personas(root, cfg="坏 cfg").current() == names[0], "cfg 类型错了也不炸")
        moved = Personas(root, cfg={"persona_dir": "study"})
        check(str(moved.root).endswith("study") and moved.scan() == [],
              "cfg[persona_dir] 能换根目录")

        print("--- status_line (跑完之后) ---")
        print(p.status_line())
        print("--- errors 台账 ---")
        for name, why in p.errors:
            print("  %s: %s" % (name, why))
        print("--- 计数 ---")
        print("  %r" % (p.stats(),))
        if fails:
            print("SELFTEST-FAIL  未通过 %d 项: %r" % (len(fails), fails))
            raise SystemExit(1)
        print("SELFTEST-OK  全部检查通过")
    finally:
        shutil.rmtree(str(root), ignore_errors=True)