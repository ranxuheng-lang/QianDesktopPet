# -*- coding: utf-8 -*-
"""千小姐桌宠 —— 音效层 sfx.py  (RXH@2026 v26 全新独立模块)

RXH@2026 v26: 她被戳一下、被摸一下、投喂成功、猜对了题, 以前只有脸和话在动,
耳朵里是空的。本模块补上这一层: 八个短音, 全部用标准库当场合成成 wav 落到
「素材目录/sfx/」下面, 谁也不用去网上找素材包、不用担心素材丢失 ——
删了那个文件夹, 她下次开机自己把声音重新长回来。

设计上的几条硬规矩(RXH@2026 v26):
  1) 只用标准库: wave / math / struct / threading / os / time, 加上 Windows 自带的
     winsound。不引第三方, 不碰音频设备, 不做混音。
  2) 出声这件事永远不能拖累她。winsound.PlaySound 丢到独立守护线程里跑,
     play() 整段包 try/except, 无声卡、远程桌面、文件损坏、驱动发神经 ——
     统统静默吞掉, 只在 self.errors 上记一笔。桌宠宁可没声音, 不能崩。
  3) 音效是"反应", 不是"台词": 每个音 <= 0.3 秒, 音量留足余量防破音,
     同名事件 120 毫秒内只响一次, 免得连点成电钻。
  4) 开关走 cfg 字典(运行时热改), 面板上拨一下就生效, 不需要重启她。

公开接口(RXH@2026 v26 约定, 外部只用这四个):
    Sfx(cfg, asset_dir)   构造 = 顺便把 wav 补齐
    sfx.play(event)       放一个事件音, 永不抛异常
    sfx.status_line()     一行中文状态, 给自检/面板用
    sfx.close()           立个牌子, 之后的 play 全部就地返回
"""
from __future__ import annotations

import math
import os
import struct
import threading
import time
import wave
from pathlib import Path

try:  # RXH@2026 v26: winsound 只在 Windows 有; 缺了就当她是个安静的姑娘
    import winsound
except Exception:  # pragma: no cover - 非 Windows 或极端精简环境
    winsound = None

__all__ = ["Sfx", "EVENTS", "SAMPLE_RATE", "MAX_MS"]

# --------------------------------------------------------------- 合成用的公共参数
SAMPLE_RATE = 22050          # 采样率: 短促提示音足够, 文件也小
MAX_MS = 300                 # 单个音效总时长上限(毫秒), RXH@2026 v26 铁律
PEAK = 0.62                  # 归一化峰值(满幅的 62%): 够响、又不碰破音的红线
ATTACK_MS, RELEASE_MS = 6, 18  # 包络头尾: 防咔哒声, 尾巴拖短保持"轻"
MIN_GAP = 0.120              # 同名事件最小间隔(秒): 防叠音防电钻
DECAY = 13.0                 # 主体指数衰减常数, 越大越"脆"

# 事件名 -> 音效说明 + 音符表。
# 每个音符为（起始频率Hz, 结束频率Hz, 起点秒, 时长秒, 相对音量, 波形）。
# 波形: "sine" 纯音 / "tri" 柔和(温柔用) / "pluck" 带二次泛音, 有点弹性
# 起始!=结束就是"滑音", 往上滑显得轻快, 往下滑显得落地。RXH@2026 v26
EVENTS = {
    "poke": {
        "cn": "轻快短促上扬",
        "notes": [(760.0, 1180.0, 0.000, 0.100, 0.95, "pluck")],
    },
    "pet": {
        "cn": "温柔双音",
        "notes": [(523.25, 523.25, 0.000, 0.120, 0.85, "tri"),
                  (659.25, 659.25, 0.115, 0.140, 0.80, "tri")],
    },
    "feed": {
        "cn": "咕嘟两连音",
        "notes": [(500.0, 230.0, 0.000, 0.100, 0.90, "pluck"),
                  (380.0, 180.0, 0.140, 0.120, 0.95, "pluck")],
    },
    "drag": {
        "cn": "提起的短音",
        "notes": [(300.0, 640.0, 0.000, 0.085, 0.85, "pluck")],
    },
    "drop": {
        "cn": "落地低音",
        "notes": [(190.0, 75.0, 0.000, 0.180, 1.00, "pluck")],
    },
    "hello": {
        "cn": "打招呼三连音",
        "notes": [(523.25, 523.25, 0.000, 0.085, 0.85, "sine"),
                  (659.25, 659.25, 0.080, 0.085, 0.85, "sine"),
                  (783.99, 783.99, 0.160, 0.085, 0.90, "sine")],
    },
    "guess_ok": {
        "cn": "上行琶音",
        "notes": [(523.25, 523.25, 0.000, 0.085, 0.80, "sine"),
                  (659.25, 659.25, 0.055, 0.085, 0.80, "sine"),
                  (783.99, 783.99, 0.110, 0.085, 0.80, "sine"),
                  (1046.50, 1046.50, 0.165, 0.085, 0.85, "sine")],
    },
    "guess_no": {
        "cn": "下行两音",
        "notes": [(392.00, 392.00, 0.000, 0.120, 0.85, "tri"),
                  (261.63, 240.00, 0.115, 0.160, 0.90, "tri")],
    },
}


# ------------------------------------------------------------------- 合成小零件
def _shape(wave_name: str, ph: float) -> float:
    """RXH@2026 v26: 一个相位 -> 振幅。只用 sin 拼, 不引 numpy。"""
    if wave_name == "tri":
        # 三角波近似的温柔版： 基音 + 衰减很快的三次/五次谐波。
        return (math.sin(ph)
                + 0.28 * math.sin(3.0 * ph) / 9.0
                + 0.18 * math.sin(5.0 * ph) / 25.0)
    if wave_name == "pluck":
        # 带一点二次泛音, 听着像"弹"出来的, 比纯音有骨头
        return math.sin(ph) + 0.20 * math.sin(2.0 * ph) + 0.06 * math.sin(3.0 * ph)
    return math.sin(ph)


def _envelope(pos: float, dur: float) -> float:
    """RXH@2026 v26: 正弦 + 包络。起振 6ms 防咔哒, 主体指数衰减, 收尾 18ms 落地。"""
    a = ATTACK_MS / 1000.0
    r = min(RELEASE_MS / 1000.0, dur * 0.35)
    if pos <= 0.0:
        return 0.0
    if pos < a:
        return pos / a
    if pos > dur - r:
        tail = (dur - pos) / r
        return max(0.0, tail) * math.exp(-DECAY * (pos - a) * 0.35)
    return math.exp(-DECAY * (pos - a))


def synth_event(event: str) -> bytes:
    """把一个事件的音符表渲染成 16bit 单声道 wav 的完整字节。RXH@2026 v26"""
    spec = EVENTS[event]
    notes = spec["notes"]
    total = max(t0 + dur for _f0, _f1, t0, dur, _g, _w in notes)
    total = min(total, MAX_MS / 1000.0)                 # 铁律: 不超过 0.3 秒
    n = int(round(total * SAMPLE_RATE))
    buf = [0.0] * n
    two_pi = 2.0 * math.pi

    for f0, f1, t0, dur, gain, wave_name in notes:
        i0 = int(round(t0 * SAMPLE_RATE))
        i1 = min(int(round((t0 + dur) * SAMPLE_RATE)), n)
        if i0 >= n or i1 <= i0:
            continue
        ph = 0.0
        span = float(dur) if dur > 0 else 1.0
        for i in range(i0, i1):
            pos = (i - i0) / float(SAMPLE_RATE)
            f = f0 + (f1 - f0) * (pos / span)           # 线性滑音
            if f < 1.0:
                f = 1.0
            ph += two_pi * f / float(SAMPLE_RATE)
            if ph > two_pi:
                ph -= two_pi
            buf[i] += _shape(wave_name, ph) * _envelope(pos, dur) * gain

    peak = 0.0                                          # RXH@2026 v26: 防破音, 先量峰再归一
    for v in buf:
        av = -v if v < 0.0 else v
        if av > peak:
            peak = av
    scale = (PEAK / peak) if peak > 1e-9 else 0.0
    samples = []
    for v in buf:
        s = int(round(v * scale * 32767.0))
        if s > 32767:
            s = 32767
        elif s < -32768:
            s = -32768
        samples.append(s)
    raw = struct.pack("<%dh" % len(samples), *samples) if samples else b""

    import io                                           # 只在这一小段用一次, 标准库
    sink = io.BytesIO()
    with wave.open(sink, "wb") as w:                    # 16bit / 单声道 / 22050Hz
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(raw)
    return sink.getvalue()


def _wav_ok(path: Path) -> bool:
    """RXH@2026 v26: 现有文件是不是一个能读的、格式对的、不超长的 wav。"""
    try:
        if not path.is_file() or path.stat().st_size < 100:
            return False
        with wave.open(str(path), "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != SAMPLE_RATE:
                return False
            fr = w.readframes(4096)
            return len(fr) >= 8
    except Exception:  # noqa: BLE001 - 坏文件一律当没有, 重新长一个出来
        return False


# ------------------------------------------------------------------------- 主体
class Sfx:
    """RXH@2026 v26: 桌宠的音效层。构造即补齐素材, play 永不抛异常。"""

    def __init__(self, cfg: dict, asset_dir):
        self.cfg = cfg if isinstance(cfg, dict) else {}      # 运行时热改, 存引用不存副本
        try:
            base = Path(str(asset_dir)) if asset_dir else Path(os.getcwd())
        except Exception:  # noqa: BLE001
            base = Path(os.getcwd())
        self.asset_dir = base
        self.sfx_dir = base / "sfx"                          # RXH@2026 v26: 音效都放这儿
        self.lock = threading.Lock()
        self._last = {}                                      # 事件名 -> 上次派发时刻(monotonic)
        self._missing = {}                                   # 缺过的文件名(自检要看)
        self._paths = {}                                     # 事件名 -> wav 绝对路径
        self.plays = 0                                       # 成功派发次数
        self.errors = 0                                      # 静默吞掉的异常计数
        self.skips = 0                                       # 被开关/节流挡掉的次数
        self._closed = False
        self.available = self._ensure_assets()               # 当场合成缺的 wav

    # ------------------------------------------------------------ 素材: 缺了就自己长
    def _ensure_assets(self) -> bool:
        """RXH@2026 v26: 保证 sfx/ 下八个 wav 都在; 缺哪个合成哪个, 幂等, 不覆盖好文件。

        先写 .tmp 再 os.replace: 中途断电/被杀也不会留下半截 wav 骗过下次检查。
        返回"目录是否可写"(即音效层是否真的可用), 失败也只记不抛。
        """
        try:
            self.sfx_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self.errors += 1
            self._last_err = "建目录失败: %r" % (exc,)
            return False
        ok = True
        for event in EVENTS:
            path = self.sfx_dir / ("%s.wav" % event)
            self._paths[event] = path
            if _wav_ok(path):
                continue                                     # 已经在, 直接复用(RXH@2026 v26 幂等)
            try:
                blob = synth_event(event)
                tmp = path.with_name(path.name + ".tmp")
                with open(str(tmp), "wb") as fh:
                    fh.write(blob)
                os.replace(str(tmp), str(path))
                self._missing[event] = int(time.time())
            except Exception as exc:  # noqa: BLE001 - 写盘失败就安静地少一个音
                ok = False
                self.errors += 1
                self._last_err = "合成失败 %s: %r" % (event, exc)
                try:
                    if path.with_name(path.name + ".tmp").exists():
                        os.remove(str(path.with_name(path.name + ".tmp")))
                except Exception:  # noqa: BLE001
                    pass
        return ok

    # --------------------------------------------------------------------- 出声
    def play(self, event: str) -> None:
        """放一个事件音。关着 / 没这个音 / 刚放过 / 没设备 —— 全部安静返回。"""
        try:
            if self._closed:
                return
            if not self.cfg.get("sfx_on", True):             # RXH@2026 v26: 热开关, 默认开
                self.skips += 1
                return
            if winsound is None:
                self.skips += 1
                return
            # RXH@2026 v26: 事件名不合法(非字符串/不认识)算"跳过", 不记异常 —— 异常只留给真故障
            if not isinstance(event, str):
                self.skips += 1
                return
            path = self._paths.get(event)
            if path is None:
                self.skips += 1                              # 不认识的事件名, 不当错误
                return
            now = time.monotonic()
            with self.lock:                                  # 同名 120ms 节流, 防叠音
                if now - self._last.get(event, 0.0) < MIN_GAP:
                    self.skips += 1
                    return
                self._last[event] = now
            name = str(path)
            if not os.path.isfile(name):                     # 文件被人手贱删了: 补上再响
                self._ensure_assets()
                p2 = self._paths.get(event)
                name = str(p2) if p2 is not None else name
            t = threading.Thread(                            # 独立守护线程, 绝不影响主循环
                target=self._emit, args=(name,),
                name="sfx-%s-RXH2026v26" % event, daemon=True)
            t.start()
            self.plays += 1
        except Exception:  # noqa: BLE001 - 音效出任何问题都不许把桌宠带崩
            self.errors += 1

    def _emit(self, name: str) -> None:
        """真正调 winsound 的那一段(RXH@2026 v26)。跑在守护线程里, 挂了也没人知道。"""
        try:
            if self._closed:
                return
            # SND_NODEFAULT: 文件读不到时宁可不出声, 也别放成系统的"叮"
            winsound.PlaySound(name,
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception:  # noqa: BLE001 - 无声卡/远程桌面/驱动罢工, 静默计数
            self.errors += 1

    # --------------------------------------------------------------- 状态 / 收尾
    def status_line(self) -> str:
        """RXH@2026 v26: 一行中文状态, 给 selftest 和面板直接显示用。"""
        state = "开" if self.cfg.get("sfx_on", True) else "关"
        ready = len([k for k in self._paths if _wav_ok(self._paths[k])])
        fresh = len(self._missing)
        tail = "素材齐全" if self.available else "素材目录不可写(已静音降级)"
        where = str(self.sfx_dir)
        if len(where) > 46:                                  # 别让一行状态变成两行
            where = "…" + where[-45:]
        return ("音效层 RXH@2026 v26: %s | 事件 %d 个, 就绪 %d 个, 本次新合成 %d 个 | "
                "播放 %d 次, 拦截 %d 次, 异常 %d | %s | %s"
                % (state, len(EVENTS), ready, fresh,
                   self.plays, self.skips, self.errors, tail, where))

    def close(self) -> None:
        """RXH@2026 v26: 立牌收工。已经在飞的音让它响完, 之后的 play 一律就地返回。"""
        try:
            self._closed = True
        except Exception:  # noqa: BLE001
            pass
        self._last.clear()


# ------------------------------------------------------------------------- 自检
if __name__ == "__main__":
    import tempfile

    WANTS = ["poke", "pet", "feed", "drag", "drop", "hello", "guess_ok", "guess_no"]
    print("RXH@2026 v26 音效层自检开始 —— 用临时目录, 不碰真素材")

    with tempfile.TemporaryDirectory(prefix="rxh_v26_sfx_") as td:
        cfg = {"sfx_on": True}
        s = Sfx(cfg, Path(td))

        # 1) 八个 wav 全部生成, 且格式是 16bit / 单声道 / 22050Hz / <=0.3s
        assert s.available, "素材目录应该可写: %s" % s.sfx_dir
        assert len(EVENTS) == 8, "事件表应为 8 个"
        for ev in WANTS:
            fp = Path(td) / "sfx" / (ev + ".wav")
            assert fp.is_file(), "缺音效文件: %s" % fp
            with wave.open(str(fp), "rb") as w:
                ch, sw, fr, nf = (w.getnchannels(), w.getsampwidth(),
                                  w.getframerate(), w.getnframes())
                ms = nf * 1000.0 / fr
            assert (ch, sw, fr) == (1, 2, SAMPLE_RATE), "%s 格式不对: %r" % (ev, (ch, sw, fr))
            assert nf > 0 and ms <= MAX_MS, "%s 时长 %.1fms 超过 %dms" % (ev, ms, MAX_MS)
            with wave.open(str(fp), "rb") as w:
                frames = w.readframes(w.getnframes())
            pk = max(abs(x) for x in struct.unpack("<%dh" % (len(frames) // 2), frames))
            assert 0 < pk < 32000, "%s 峰值 %d 不合理(破音风险或静音)" % (ev, pk)
            assert abs(pk / 32767.0 - PEAK) < 0.02, "%s 峰值 %.3f 没归一化到 %.2f" % (
                ev, pk / 32767.0, PEAK)
            print("  OK %-9s %-14s %6.1fms %6d bytes" % (ev, EVENTS[ev]["cn"], ms, fp.stat().st_size))

        # 2) 重复构造幂等: 不该重写文件
        before = {f.name: f.stat().st_mtime_ns for f in (Path(td) / "sfx").glob("*.wav")}
        assert len(before) == 8, "目录下应正好 8 个 wav, 实得 %d" % len(before)
        s2 = Sfx(cfg, Path(td))
        after = {f.name: f.stat().st_mtime_ns for f in (Path(td) / "sfx").glob("*.wav")}
        assert before == after, "重复构造改写了已存在的 wav: 不幂等"
        assert not s2._missing, "第二次构造不该再合成任何音效"
        print("  OK 重复构造幂等, 0 个重写")

        # 3) play 不抛异常(含未知事件), 且节流生效
        s.play("poke")
        s.play("poke")            # 120ms 内第二次, 应被拦下
        s.play("guess_ok")
        s.play("no_such_event")   # 未知事件名, 安静忽略
        time.sleep(0.25)          # 等守护线程真的跑完
        assert s.plays == 2, "只应派发 2 次, 实得 %d" % s.plays
        assert s.skips >= 1, "同名连点应被节流拦截"
        print("  OK play 不抛异常: 派发 %d, 节流/未知拦截 %d" % (s.plays, s.skips))

        # 4) sfx_on=False 时直接返回, 连线程都不起
        cfg["sfx_on"] = False     # 热改: 面板上拨开关就是这个动作
        p0, k0 = s.plays, s.skips
        for _ in range(5):
            s.play("hello")
        assert (s.plays, s.skips) == (p0, k0 + 5), "关掉音效后 play 应就地返回"
        print("  OK sfx_on=False 直接返回, 未派发")

        # 5) close 之后一切安静
        cfg["sfx_on"] = True
        s.close()
        p1 = s.plays
        s.play("feed")
        assert s.plays == p1, "close 之后不应再派发"
        print("  OK close 生效")
        print("  " + s.status_line())

    print("自检通过: RXH@2026 v26 音效层 8 个事件全部就绪")