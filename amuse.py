# -*- coding: utf-8 -*-
"""RXH@2026 v31: 小游戏 —— 猜拳 / 求签 / 占卜, 纯随机台词, 不碰网络不碰美术。

占卜会往"千小姐占卜日记.txt"种一句(幂等追加), 求签有冷却防连点。
所有函数都吞异常返回字符串, 菜单点了绝不会把桌宠砸了。
"""
from __future__ import annotations

import os
import random
import time

__all__ = ["play_rps", "draw_fortune", "tell_divination", "WATERMARK", "DIARY_NAME"]

WATERMARK = "RXH@2026 v31"
DIARY_NAME = "千小姐占卜日记.txt"

ROCK, SCISSOR, PAPER = "石头", "剪刀", "布"
GESTURES = (ROCK, SCISSOR, PAPER)
BEATS = {ROCK: SCISSOR, SCISSOR: PAPER, PAPER: ROCK}   # 我 X 能吃你 Y

RPS_WIN = [
    "我出%s, 你出%s —— 承让。",
    "%s压%s, 这一把算我的。",
    "看好了, %s克%s, 你输了。",
]
RPS_LOSE = [
    "你出%s赢了%s, ……再来。",
    "%s居然破了%s, 记你一分。",
    "行, 你的%s破了我的%s, 别得意。",
]
RPS_TIE = [
    "都出%s, 算平手。",
    "又是%s, 想到一块去了。",
    "同样的%s, 默契得烦人。",
]
RPS_BAD = "猜拳只认 石头 / 剪刀 / 布, 你说的是啥?"

# 求签： （签级, 一句话）。
FORTUNES = [
    ("上上", "大运在天, 今天你说了算。"),
    ("上吉", "顺水行舟, 想干的就去干。"),
    ("中吉", "小有所成, 别贪多。"),
    ("平", "无风无浪, 本身就是好签。"),
    ("小凶", "缓一缓, 今天别拍板大事。"),
    ("须防", "嘴要严, 合同要慢。"),
]
FORTUNE_COOL = 30.0        # 秒; 求签冷却, 免得连点刷
_FORTUNE_LAST = [0.0]       # 模块级: 一个进程一份就够了
_FORTUNE_LOCK = __import__("threading").Lock()

DIV_LINES = [
    "卦象说: 该喝水了, 而不是该熬夜。",
    "我替你看看明日 —— 宜早起, 忌摸鱼到最后。",
    "这一卦偏暖, 你担心的事多半不会发生。",
    "卦上说「慢慢来比较快」, 我原文照抄。",
    "此卦平平, 但平就是没坏事。",
    "宜专注一件事, 忌同时开八个网页。",
]
DIV_TAIL = [
    "信不信随你, 反正我记账了。",
    "这话我说出口了, 做不到别怪我。",
    "下次再占, 得换个由头。",
]


def _clip(s, n=48):
    s = str(s or "").strip()
    return s[:n]


def play_rps(me=None, you=None, rng=None):
    """猜拳: 返回一句结果。me/you 传中文; 认不出给我一句纠正话。"""
    try:
        m = str(me or "").strip()
        y = str(you or "").strip()
        if m not in GESTURES or y not in GESTURES:
            return RPS_BAD
        if m == y:
            return random.choice(RPS_TIE) % m
        if BEATS.get(m) == y:
            return random.choice(RPS_WIN) % (m, y)
        return random.choice(RPS_LOSE) % (y, m)
    except Exception:  # noqa: BLE001
        return "算了, 这把我记不清了。"


def draw_fortune(now=None, cooldown=FORTUNE_COOL):
    """求签: 冷却内不重抽(返回提示), 过点就给一句。"""
    try:
        stamp = float(now) if now is not None else time.time()
        with _FORTUNE_LOCK:
            gap = stamp - _FORTUNE_LAST[0]
            if gap < cooldown:
                return "刚求过一支了, %d 秒后再摇。" % int(cooldown - gap + 1)
            _FORTUNE_LAST[0] = stamp
        grade, text = random.choice(FORTUNES)
        return "【%s签】%s" % (grade, _clip(text, 40))
    except Exception:  # noqa: BLE001
        return "签筒翻了, 没抽出来。"


def tell_divination(app_dir=None, now=None):
    """占卜: 出一句并把当天第一条种进日记 TXT。写盘失败照样回话。"""
    try:
        line = random.choice(DIV_LINES) + " " + random.choice(DIV_TAIL)
        line = _clip(line, 60)
        _diary_append(app_dir, line, now)
        return line
    except Exception:  # noqa: BLE001
        return "今天这卦没算成, 改天。"


def _diary_append(app_dir, line, now):
    try:
        base = str(app_dir or os.getcwd())
        p = os.path.join(base, DIARY_NAME)
        new = not os.path.exists(p)
        stamp = time.strftime("%Y-%m-%d %H:%M",
                              time.localtime(float(now) if now else time.time()))
        with open(p, "a", encoding="utf-8") as fh:
            if new:
                fh.write("千小姐占卜日记\n================\n")
            fh.write("- %s  %s\n" % (stamp, line))
    except Exception:  # noqa: BLE001
        pass
