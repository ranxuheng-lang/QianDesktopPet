# 千小姐桌宠 · 渲染布局工具带 (RXH@2026 v22: pet.py 拆分第一刀)。
#
# 这里全是不碰 Win32/tkinter 的纯函数: 主题颜色、字体缓存、台词常量、
# 量字/折行/气泡排版、预乘 alpha 缩放、alpha 矩形、立绘三级兜底。
# pet.py 以 from petlayout import ... 再导出同名符号, 模块全局保持不变,
# Pet 类里的调用点零改动; _fonts/_MEASURE 仍是进程内唯一缓存。
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:                                    # RXH@2026 v22: 日志器没带上也不能把渲染带拖死
    import launcher as L
except Exception:                       # noqa: BLE001
    L = None


# --------------------------------------------------------------------------- 主题
INK = (30, 34, 78)          # 深靛蓝
LAV = (150, 170, 235)       # 长春花蓝
WHITE = (247, 248, 255)
DIM = (178, 190, 235)
GOLD = (217, 196, 138)
RED = (235, 130, 140)

FONT_REG = ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf")
FONT_BOLD = ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc",
             "C:/Windows/Fonts/simhei.ttf")
FONT_NUM = ("C:/Windows/Fonts/segoeuix.ttf", "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf")
_fonts: dict = {}
_MEASURE = ImageDraw.Draw(Image.new("RGBA", (8, 8)))   # 只用来量字宽, 不画东西


def font(px: int, bold: bool = False, numeric: bool = False):
    px = max(8, int(px))
    key = (px, bold, numeric)
    f = _fonts.get(key)
    if f is None:
        paths = list(FONT_NUM) if numeric else []
        paths += list(FONT_BOLD if bold else FONT_REG)
        f = None
        for p in paths:
            try:
                f = ImageFont.truetype(p, px)
                break
            except OSError:
                continue
        if f is None:
            f = ImageFont.load_default()
        _fonts[key] = f
    return f


def split_compact(n: float):
    """返回 (数字串, 单位串)。"""
    if n >= 1e8:
        return "%.2f" % (n / 1e8), "亿"
    if n >= 1e4:
        return "%.1f" % (n / 1e4), "万"
    return "{:,}".format(int(n)), ""


def text_runs(text: str):
    """把字符串切成 (是否ASCII, 片段) 的连续段。
    数字用西文字体更好看, 但西文字体没有中文字形, 混排会渲染成方框,
    所以增量飘字这类 "数字+中文单位" 的文本要分段绘制。"""
    runs = []
    for ch in text:
        flag = ord(ch) < 128
        if runs and runs[-1][0] == flag:
            runs[-1][1] += ch
        else:
            runs.append([flag, ch])
    return [(flag, seg) for flag, seg in runs]


PHRASES_IDLE = [
    "今天也辛苦啦～",
    "水占术指引方向：继续写代码吧。",
    "伟大的占星术士在看着你哦。",
    "要不要起来喝口水？",
    "别戳我，我在看星盘。",
    "占星术说：这个 bug 今晚修不完。",
    "星象显示，适合提交代码。",
    "呼……风有点大。",
    "我在呢，随时叫我。",
]
PHRASES_HEAVY = [
    "token 烧得好快……",
    "这三小时也太猛了吧！",
    "省着点用呀，喂！",
    "这用量，星星都在冒烟。",
]
PHRASES_EMPTY = [
    "这 24 小时很安静呢。",
    "没有请求，好闲……",
    "Codex 好像没在干活哦。",
]
# ---- RXH@2026 v26: 三段式抚摸 + 投喂 + 猜心情的本地台词 ----
# 第 1 段=刚被摸, 第 2 段=还在摸, 第 3 段=摸够了(再摸就翻脸)。
PHRASES_PET = [
    ["咦, 摸头干什么。", "手放哪儿呢, 嗯?", "……好吧, 就一下。", "头发要弄乱了。"],
    ["谁准你摸第二下的。", "……哼, 没让你停。", "眼睛都要被你摸顺了。", "当自己是猫铲屎官吗。"],
    ["摸够了没有啊。", "再摸我要咬人了。", "头发放下了, 谢谢。", "你上瘾了吧? 变态。"],
]

PHRASES_FEED = [
    "给我的?", "……勉强收下。", "我不吃这个的。好吧我要了。",
    "投喂也不能收买我。……还有吗。", "嘴硬一下, 身体很诚实。",
]

PHRASES_GUESS_ASK = [
    "猜猜我现在什么心情, 猜对算你懂我。",
    "给你一次机会: 我现在是哪种心情?",
    "来, 心理测试, 猜错有你好看。",
]

HOTKEY_CHAT = 1               # RegisterHotKey 的 id: 唤起/收起对话输入条
HOTKEY_DETAIL = 2             # RegisterHotKey 的 id: 对话明细卡片的开关键
HOTKEY_HIDE = 3               # RXH@2026 v31: 一键隐身/现身的开关键

# 台词气泡排版参数（逻辑像素, 实际尺寸为下列数值 * scale）。
BUBBLE_TEXT_W = 196           # 单行可用文字宽, 约 12~14 个汉字
BUBBLE_LINE_H = 17            # 行高
BUBBLE_PAD_X = 11             # 左右内边距
BUBBLE_PAD_Y = 6              # 上下内边距
BUBBLE_MAX_LINES = 4          # 最多几行, 超了尾部省略号


def fit_text(draw: ImageDraw.ImageDraw, text: str, f, maxw: float) -> str:
    """按可用宽度截断文本, 超出部分用省略号。"""
    if maxw <= 0 or draw.textlength(text, font=f) <= maxw:
        return text
    while text and draw.textlength(text + "…", font=f) > maxw:
        text = text[:-1]
    return text + "…"


def wrap_text(draw: ImageDraw.ImageDraw, text: str, f, maxw: float, max_lines: int = 6):
    """按像素宽度折行。中文没有空格, 只能逐字量; 西文顺手在空格处断一下。"""
    lines = []
    for para in str(text or "").split("\n"):
        para = para.strip()
        if not para:
            continue
        cur = ""
        last_sp = -1
        for i, ch in enumerate(para):
            trial = cur + ch
            if draw.textlength(trial, font=f) > maxw and cur:
                if last_sp > 0 and i - last_sp <= 12:      # 断在最近的空格, 别劈开单词
                    lines.append(cur[:last_sp].rstrip())
                    cur = cur[last_sp + 1:] + ch
                else:
                    lines.append(cur)
                    cur = ch
                last_sp = -1
            else:
                cur = trial
                if ch == " ":
                    last_sp = len(cur) - 1
        if cur.strip():
            lines.append(cur.strip())
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1][:max(0, len(lines[-1]) - 1)] + "…"
            break
    return [ln for ln in lines if ln.strip()] or [""]


def bubble_metrics(text: str, s: float, max_lines: int = BUBBLE_MAX_LINES):
    """把台词按像素宽度折行, 量出气泡尺寸。返回 (行列表, 气泡宽, 气泡高, 行高)。

    宽度封顶在 BUBBLE_TEXT_W * scale: 文本再长也只会往"高"里长, 不会横着把
    画布撑爆, 这才是立绘不被推位移的关键。
    """
    f = font(12 * s)
    line_h = max(1, int(BUBBLE_LINE_H * s))
    pad_x = int(BUBBLE_PAD_X * s)
    pad_y = int(BUBBLE_PAD_Y * s)
    max_lines = max(1, int(max_lines))
    avail = max(int(40 * s), int(BUBBLE_TEXT_W * s) - pad_x * 2)
    lines = [ln for ln in wrap_text(_MEASURE, text, f, avail, max_lines=max_lines)
             if ln.strip()]
    if not lines:
        return [], 0, 0, line_h
    text_w = int(max(f.getlength(ln) for ln in lines))
    return lines, text_w + pad_x * 2, line_h * len(lines) + pad_y * 2, line_h


def draw_bubble(d: ImageDraw.ImageDraw, lines, bx1, by1, bubble_w, bubble_h,
                line_h: float, s: float, tail_x=None):
    """画气泡本体 + 指向立绘的小尾巴 + 折行后的台词(逐行左对齐)。

    tail_x 传立绘中线的 x: 她在气泡外侧就往左右指, 长台词时气泡压在她头顶上方,
    尾巴就改从底边往下指, 看起来才是"她在说话"而不是气泡在说话。
    """
    f = font(12 * s)
    bx2, by2 = bx1 + bubble_w, by1 + bubble_h
    d.rounded_rectangle([bx1, by1, bx2, by2], int(13 * s),
                        fill=WHITE + (240,), outline=LAV + (255,),
                        width=max(1, int(1.2 * s)))
    tw, th = int(9 * s), int(16 * s)
    if tail_x is None or tail_x < bx1:                     # 人在左: 尾巴朝左下
        d.polygon([(bx1 + 1, by1 + th), (bx1 - tw, by1 + th + tw),
                   (bx1 + 1, by1 + th + tw)], fill=WHITE + (240,))
    elif tail_x > bx2:                                     # 人在右: 尾巴朝右下
        d.polygon([(bx2 - 1, by1 + th), (bx2 + tw, by1 + th + tw),
                   (bx2 - 1, by1 + th + tw)], fill=WHITE + (240,))
    else:                                                  # 人在气泡正下方: 朝下
        tx = max(bx1 + int(18 * s), min(int(tail_x), bx2 - int(18 * s)))
        d.polygon([(tx - tw, by2 - 1), (tx + tw, by2 - 1),
                   (tx, by2 + th)], fill=WHITE + (240,))
    ty = by1 + int(BUBBLE_PAD_Y * s) + line_h / 2.0
    for ln in lines:
        d.text((bx1 + int(BUBBLE_PAD_X * s), ty), ln, font=f, fill=INK + (255,),
               anchor="lm")
        ty += line_h


def premult_resize(rgba: Image.Image, size) -> Image.Image:
    """在"预乘 alpha"空间里重采样, 再反预乘回直通 alpha。
    直通空间缩放会把透明像素的 RGB 当成一种颜色平均进轮廓, 产生黑边/白边;
    预乘空间缩放才是数学上正确的做法, 边缘平滑且无色边。"""
    a = np.asarray(rgba, np.float32)
    af = a[:, :, 3:4] / 255.0
    pm = a[:, :, :3] * af
    chans = [np.asarray(Image.fromarray(pm[:, :, i], "F").resize(size, Image.LANCZOS),
                        np.float32) for i in range(3)]
    av = np.asarray(Image.fromarray(a[:, :, 3], "F").resize(size, Image.LANCZOS), np.float32)
    av = np.clip(av, 0.0, 255.0)
    den = np.maximum(av, 6.0)                      # 极小 alpha 处不参与反预乘, 避免噪声放大
    rgb = np.clip(np.stack(chans, axis=-1) * 255.0 / den[..., None], 0.0, 255.0)
    rgb = np.where(av[..., None] > 0, rgb, 0.0)
    out = np.dstack([rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2], av]).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def alpha_rects(mask: Image.Image, cell: int = 4, thresh: int = 24):
    """把 alpha 蒙版按 cell 网格合并成横向矩形, 供 SetWindowRgn 使用。"""
    w, h = mask.size
    cols, rows = (w + cell - 1) // cell, (h + cell - 1) // cell
    small = mask.resize((max(1, cols), max(1, rows)))
    raw = small.tobytes()
    rects = []
    for y in range(small.height):
        row = raw[y * small.width:(y + 1) * small.width]
        x = 0
        while x < small.width:
            if row[x] > thresh:
                x0 = x
                while x < small.width and row[x] > thresh:
                    x += 1
                rects.append((x0 * cell, y * cell, x * cell, (y + 1) * cell))
            else:
                x += 1
    return rects


# ========================================================================= 立绘兜底 (RXH@2026)
def _placeholder_char():
    """assets 丢图时的内置简笔占位立绘: 桌宠照跑, 不再启动即崩."""
    w, h = 420, 640
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    hair = (96, 70, 82, 255)
    skin = (246, 222, 200, 255)
    dress = (214, 120, 138, 255)
    d.ellipse((w * 0.28, h * 0.09, w * 0.72, h * 0.31), fill=hair)
    d.ellipse((w * 0.34, h * 0.12, w * 0.66, h * 0.29), fill=skin)
    d.rectangle((w * 0.47, h * 0.27, w * 0.53, h * 0.36), fill=skin)
    d.ellipse((w * 0.415, h * 0.180, w * 0.455, h * 0.212), fill=(64, 52, 58, 255))
    d.ellipse((w * 0.545, h * 0.180, w * 0.585, h * 0.212), fill=(64, 52, 58, 255))
    d.arc((w * 0.455, h * 0.205, w * 0.545, h * 0.250), 25, 155,
          fill=(188, 96, 104, 255), width=3)
    d.polygon([(w * 0.30, h * 0.35), (w * 0.70, h * 0.35),
               (w * 0.80, h * 0.93), (w * 0.20, h * 0.93)], fill=dress)
    return im


def _load_sprite(asset_dir, cfg):
    import qianhome
    if cfg.get('asset') in qianhome.SKINS[1:4]:
        try:return qianhome.costume(asset_dir,cfg['asset'])
        except OSError:pass
    """立绘三级兜底: 配置的 asset -> pet.png -> 内置占位图 (RXH@2026)."""
    tried = []
    for name in (str(cfg.get("asset", "pet.png") or "pet.png"), "pet.png"):
        p = Path(str(asset_dir)) / name
        if str(p) not in tried:
            tried.append(str(p))
        if not p.exists():
            continue
        try:
            return Image.open(str(p)).convert("RGBA")
        except Exception:  # noqa: BLE001  坏文件同样兜底
            continue
    try:
        L.log("立绘素材缺失(%s), 已换成内置占位图 — RXH@2026" % " / ".join(tried))
    except Exception:  # noqa: BLE001
        pass
    try:
        return _placeholder_char()
    except Exception:  # noqa: BLE001
        return Image.new("RGBA", (420, 640), (0, 0, 0, 0))


# ---------------------------------------------------------------- 松手吸附 (RXH@2026 v30)
def snap_anchor(fx, fy, area, char_w, char_h, margin):
    """把"刚松手的那个落点"往屏幕边上吸一吸(RXH@2026 v30, S8)。

    拖到离左右边缘不足 margin 像素、或者离底边不足 margin 时, 直接贴齐那条边,
    省得她歪歪斜斜地悬在半空。area 是 (ax, ay, ar, ab) —— 和 on_dragged 里
    那一份同一个含义; (fx, fy) 是脚底中点, 与 char_anchor 同坐标系。

    纯函数: 不碰窗口不碰配置。任何脏输入(非数/None/区间颠倒/margin 离谱)
    一律原样返回 (fx, fy) 并抛 ValueError 交给调用方吞 —— 吸附是锦上添花,
    绝不能因为它把落点算丢, 更不能让她跑出屏幕。
    """
    x0, y0 = float(fx), float(fy)
    ax, ay, ar, ab = (float(v) for v in area)
    cw, ch = int(char_w), int(char_h)
    m = float(margin)
    if cw <= 0 or ch <= 0 or m < 0:
        raise ValueError("bad snap inputs")
    if ar <= ax or ab <= ay:
        raise ValueError("bad area")
    half = cw // 2
    left, right = ax + half, ar - half
    if right < left:                   # 屏幕比她还窄: 夹到中心, 不吸边
        left = right = (ax + ar) / 2.0
    x = x0
    if x0 - left <= m:
        x = left
    elif right - x0 <= m:
        x = right
    y = ab if ab - y0 <= m else y0
    return (int(round(x)), int(round(max(y, ay + ch))))
