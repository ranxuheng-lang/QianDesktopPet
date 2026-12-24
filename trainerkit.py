# -*- coding: utf-8 -*-
# RXH@2026 千小姐桌宠 · 源码水印
"""训练侧的配套代码(v17) —— 放 U 盘工作区, 不占桌宠的 300MB。

需求书 §2 说得很清楚: U 盘里只有模型, 桌宠这侧的全部文件不超过 300MB。
LoRA 微调那一套脚本体积大、又只在学习时跑, 所以把它们**写在 U 盘工作区**
(X:\\QianWorkspace\\trainer\\), 桌宠文件夹里只留数据与结果。

但"程序互相调用要连贯"这条也是用户明确要求的, 所以这一侧定死三个契约:

  1. `<WS>\\bridge.json`   —— 桌宠写给训练侧看的路标: 桌宠文件夹在哪、exe 叫什么、
                              IPC 端口、数据集/结果池的口径、本次学习参数(lora_*)。
  2. `<WS>\\jobs\\<job_id>\\` —— 桌宠放请求(request.json)和数据集(dataset.jsonl);
                              训练侧把产物放进 `<WS>\\out\\<job_id>\\`。
  3. `<WS>\\run-train.cmd <job_id>` —— 训练侧跑完**必须**回调桌宠
                              `STUDY import <job_id>`(launcher.send_cmd 的 IPC),
                              桌宠才会把适配器收进 study/models 池。

诚实条款: 本机/本工作区没配好真正的训练工具(unsloth/llama.cpp/LLaMA-Factory 之类)
时, train_lora.py 只写 `out/<job>/status.json {phase:"awaiting-toolkit"}` 并退出,
**绝不把"没训练"谎报成"训练成功"** —— 这一点在 trainer.ini 里由用户填命令行。
"""
from __future__ import annotations

import configparser
import json
import os
import time
from pathlib import Path

TRAINER_VERSION = "v17.1"

_INIT_PY = '''# -*- coding: utf-8 -*-
"""训练侧的读桥小工具: 一切以 <WS>\\bridge.json 为准, 不猜桌宠装在哪。"""
import json
import os


def bridge(ws_dir=None):
    ws = ws_dir or os.path.dirname(os.path.abspath(__file__)).split("trainer")[0]
    p = os.path.join(ws, "bridge.json")
    try:
        with open(p, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        # 桌宠还没铺路标(或路标被截断): 回默认端口继续, 不抛栈。抛出去的话
        # run-train.cmd 只闪一下 traceback, 谁也看不懂是哪儿的事。
        return {}


def notify_pet(bridge_info, verb):
    """跑完回桌宠一句 IPC(端口在 bridge.json 里写着)。回不去不算失败。"""
    import socket
    port = int(bridge_info.get("ipc_port") or 47843)
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        s.sendall((verb + "\\n").encode("utf-8"))
        data = s.recv(4096)
        s.close()
        return data.decode("utf-8", "replace").strip()
    except OSError as exc:
        return "桌宠没接到(可能没在跑): %r" % (exc,)
'''

_TRAIN_PY = '''# -*- coding: utf-8 -*-
"""在 U 盘工作区里跑的一次 LoRA 微调(v17)。

用法:  python train_lora.py [job_id]
没有 job_id 就取 jobs/ 下最新的一个。

它做三件事:
  1. 读 jobs/<job>/dataset.jsonl -> 转成 alpaca(instruction/input/output) 写 train.jsonl;
  2. 按 trainer.ini 里的 trainer_cmd 起真正的训练(没配 -> status=awaiting-toolkit);
  3. 无论成败都把 status.json 写进 out/<job>/, 然后回调桌宠 "STUDY import <job>"。
"""
import argparse
import configparser
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import pet_bridge                                   # noqa: E402


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def latest_job(jobs_dir):
    if not os.path.isdir(jobs_dir):
        return None
    names = sorted(d for d in os.listdir(jobs_dir)
                   if os.path.isfile(os.path.join(jobs_dir, d, "request.json")))
    return names[-1] if names else None


def to_alpaca(src, dst):
    n = 0
    with open(src, "r", encoding="utf-8-sig") as fin, \\
         open(dst, "w", encoding="utf-8") as fout:
        for line in fin:
            line = line.strip().lstrip("\ufeff")
            if not line:
                continue
            try:
                it = json.loads(line)
            except ValueError:
                continue
            fout.write(json.dumps({
                "instruction": it.get("instruction", ""),
                "input": it.get("input", ""),
                "output": it.get("output", ""),
                "meta": it.get("meta", {}),
            }, ensure_ascii=False) + "\\n")
            n += 1
    return n


def write_status(out_dir, payload):
    os.makedirs(out_dir, exist_ok=True)
    payload["updated_at"] = now()
    with open(os.path.join(out_dir, "status.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("job", nargs="?")
    args = ap.parse_args(argv)

    br = pet_bridge.bridge(WS)
    jobs = os.path.join(WS, "jobs")
    job = args.job or latest_job(jobs)
    if not job:
        print("jobs/ 下没有待学习的作业")
        return 2
    jdir = os.path.join(jobs, job)
    out_dir = os.path.join(WS, "out", job)
    req_path = os.path.join(jdir, "request.json")
    if not os.path.isfile(req_path):
        # 作业号敲错以前直接抛 FileNotFoundError, 窗口一闪什么都没留下
        print("找不到作业 %s: %s 里没有 request.json" % (job, jdir))
        print("jobs/ 下现在最新的作业是: %s (不写作业号就会拿它)"
              % (latest_job(jobs) or "没有"))
        return 2
    with open(req_path, encoding="utf-8-sig") as fh:
        req = json.load(fh)
    write_status(out_dir, {"job": job, "phase": "preparing", "started_at": now()})

    src = os.path.join(jdir, "dataset.jsonl")
    train_jsonl = os.path.join(jdir, "train.jsonl")
    count = to_alpaca(src, train_jsonl)
    if count == 0:
        write_status(out_dir, {"job": job, "phase": "empty_dataset",
                               "error": "数据集一条都没有, 不训练"})
        print(pet_bridge.notify_pet(br, "STUDY import " + job))
        return 3

    # interpolation=None: 模板注释里的示例用的是 cmd 的 %~dp0 变量, 用户照抄到
    # trainer_cmd 时默认的 %(x)s 插值会当场抛 InterpolationSyntaxError。
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(os.path.join(HERE, "trainer.ini"), encoding="utf-8-sig")
    cmd = (ini.get("train", "trainer_cmd", fallback="") or "").strip()
    if not cmd:
        write_status(out_dir, {"job": job, "phase": "awaiting-toolkit",
                               "samples": count,
                               "error": "trainer.ini 里 trainer_cmd 是空的: 这台机器还没接"
                                        "上真正的微调工具(unsloth / LLaMA-Factory / "
                                        "llama.cpp finetune 都行), 填上再跑"})
        print("没配训练工具, 数据集已经准备好: %d 条 -> %s" % (count, train_jsonl))
        print(pet_bridge.notify_pet(br, "STUDY import " + job))
        return 4

    env = dict(os.environ)
    env.update({"QIAN_JOB": job, "QIAN_DATASET": train_jsonl,
                "QIAN_OUT": out_dir,
                "QIAN_MODEL": req.get("base_model") or br.get("base_model", ""),
                "QIAN_RANK": str(req.get("lora_rank", 8)),
                "QIAN_ALPHA": str(req.get("lora_alpha", 16)),
                "QIAN_LR": str(req.get("lora_lr", 0.0002)),
                "QIAN_EPOCHS": str(req.get("lora_epochs", 3)),
                "QIAN_BATCH": str(req.get("lora_batch", 2))})
    write_status(out_dir, {"job": job, "phase": "training", "samples": count})
    t0 = time.time()
    jh = None
    code, log = 127, ""      # 先绑定: 不然 finally 里用 code 会把真异常盖成 NameError
    _tmo_killed = False
    try:
        import launcher as _L
    except Exception as exc:                 # U 盘上单独跑时可能没带 launcher.py
        _L = None
        print("launcher 不可用, 退化为普通超时强杀: %r" % exc)
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=HERE, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if _L is not None:
            try:
                jh = _L._job_create_kill_on_close()
            except Exception as exc:
                print("Job Object 建不起来(超时后可能留孤儿): %r" % exc)
            if jh is not None:
                _L._job_assign(jh, proc.pid)  # 训练脚本再 fork 的 python 也一并纳进组
        tmo = float(req.get("timeout_sec", 36000))
        try:
            raw_out = proc.communicate(timeout=tmo)[0]
            code = proc.returncode
        except subprocess.TimeoutExpired:
            if jh is not None:
                _L._job_kill_and_close(jh, 124)   # 整棵进程树一起带走
                jh = None                         # 句柄已关掉, 别再关第二次
                _tmo_killed = True
            else:
                proc.kill()
            try:
                raw_out = proc.communicate(timeout=10)[0]
            except (OSError, subprocess.TimeoutExpired):
                raw_out = b""
            code = 124
        log = (raw_out or b"").decode("utf-8", "replace")[-4000:]
    except (OSError, ValueError) as exc:
        log = repr(exc)[:2000]
    finally:
        if jh is not None and _L is not None:
            try:
                _L._job_kill_and_close(jh, code or (124 if _tmo_killed else 1))
            except Exception:
                pass
    ok = code == 0 and any(os.path.isfile(os.path.join(out_dir, n))
                           for n in ("adapter.gguf", "adapter.safetensors",
                                     "adapter.bin", "adapter.LORA"))
    write_status(out_dir, {"job": job, "phase": "trained" if ok else "failed",
                           "exit_code": code, "samples": count,
                           "seconds": round(time.time() - t0, 1), "log_tail": log,
                           "adapter": next((n for n in ("adapter.gguf", "adapter.safetensors",
                                                        "adapter.bin", "adapter.LORA")
                                            if os.path.isfile(os.path.join(out_dir, n))), "")})
    print(pet_bridge.notify_pet(br, "STUDY import " + job))
    if ok:
        return 0
    # 失败就把训练器真实退出码原样透传(124=超时被整组杀掉, 127=起不来);
    # 只有"退出码 0 但没产出适配器"这种才折成 5, 上层能据此区分失败类型。
    return code if code else 5


if __name__ == "__main__":
    # 控制台码页不一定认得所有字: 打不出的变成 ? 而不是把进程炸掉, 否则窗口
    # 又是"闪一下就没了"。没有控制台时 stdout 是 None, 一并兜住。
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    sys.exit(main())
'''

_RUN_CMD = r'''@echo off
rem ==================================================================
rem  Qian Pet - training workspace runner           kit @KIT_VERSION@
rem ------------------------------------------------------------------
rem  ASCII + CRLF on purpose. cmd.exe reads a .cmd with the console OEM
rem  code page, byte by byte. Chinese bytes saved as UTF-8 swallow the
rem  quotes and the line break right behind them, the command line
rem  falls apart and the window dies before you can read it - that was
rem  the v17.0 double-click bug. Chinese help is printed by train_lora.
rem ------------------------------------------------------------------
rem  usage    run-train.cmd  job_id    (no id: the newest folder in jobs)
rem  python   set "PYTHON=X:\full\path\python.exe"   before calling it
rem  result   out\job_id\status.json
rem  the pet is told over 127.0.0.1 IPC and copies any adapter it finds
rem  into its own study\models pool. Nothing here is moved or deleted.
rem ==================================================================
setlocal
cd /d "%~dp0"
title Qian Pet run-train @KIT_VERSION@
if not defined PYTHON set "PYTHON=python"
rem keep __pycache__ off the USB stick: setlocal scope only
set "PYTHONDONTWRITEBYTECODE=1"

echo.
echo [run-train] workspace : %CD%
echo [run-train] python    : %PYTHON%
"%PYTHON%" -V 2>nul
if errorlevel 1 goto :no_python

echo.
"%PYTHON%" "%~dp0trainer\train_lora.py" %*
set "RC=%ERRORLEVEL%"

echo.
echo [run-train] train_lora.py returned %RC%
echo [run-train]   0 = trained, 2 = no job or wrong job id, 3 = empty dataset,
echo [run-train]   4 = trainer.ini has no trainer_cmd (data ready, not trained),
echo [run-train]   5 = the training command itself failed.
echo [run-train] detail : out\job_id\status.json in this workspace
echo [run-train] the pet picks the adapter up through its IPC callback; if the
echo [run-train] pet was not running, start it and use the study-import action
echo [run-train] or the --study-import command line later, nothing is lost.
echo [run-train] files in trainer\ (the Chinese readme is one of them):
dir /b "%~dp0trainer"
goto :done

:no_python
set "RC=9009"
echo.
echo [run-train] ERROR: this computer has no runnable Python, so nothing ran.
echo [run-train] No job was touched, no file was changed.
echo [run-train] Point at an interpreter and try again, for example:
echo [run-train]   set "PYTHON=X:\full\path\python.exe"
echo [run-train]   run-train.cmd
echo [run-train] Or install Python with "Add to PATH" ticked, then a command
echo [run-train] window should answer to:  python -V

:done
echo.
echo [run-train] Press any key to close this window.
pause
exit /b %RC%
'''

_INI = '''# 训练侧的参数都写在这里, 桌宠只负责准备数据, 不猜你的训练环境。
# trainer_cmd 留空 = 不训练, train_lora.py 会照实报 awaiting-toolkit, 绝不谎报成功。
[train]
trainer_cmd =
base_model =
; 例: trainer_cmd = python -m llamafactory.cli train qian.yaml
; 例: trainer_cmd = PowerShell -File %~dp0tools\\my-lora.ps1

[version]
kit = @KIT_VERSION@
'''

_README = '''这个文件夹是"桌宠训练专用"工作区 (v17)
=====================================

· 桌宠(千小姐)把要学的东西打包成 jobs\\<作业号>\\dataset.jsonl + request.json,
  把路标写在 bridge.json 里(桌宠装在哪、IPC 端口、各池额度)。
· 你在 U 盘上跑   run-train.cmd [作业号]   就会转成 alpaca 训练集并按
  trainer\\trainer.ini 里的 trainer_cmd 起训练; 跑完自动回桌宠一句
  "STUDY import <作业号>", 桌宠才把 out\\<作业号> 里的适配器收进
  X:\\QianDemo\\千小姐桌宠\\study\\models (受 300MB 配额限制)。
· 没配 trainer_cmd 时它只准备数据, 状态写 awaiting-toolkit —— 不会假装练过。
· 桌宠从不往 U 盘写模型, 也不改你 U 盘上原有的东西: 它只动这个工作区。
· 训练产物请留在 out\\ 里, 桌宠只复制、不移动、不删除 U 盘上的文件。

· v17.1: run-train.cmd 换成纯英文 + CRLF + 结尾 pause。
  为什么: cmd.exe 按控制台码页(本机 chcp 936)逐字节读 .cmd, UTF-8 存的中文会把后面的
  引号和换行一起吞掉, 命令行当场碎成几条“不是内部或外部命令”, python 根本没跑; 模板又
  没有 pause, 双击就是一只黑窗户一闪而过。中文提示全部由 train_lora.py 打印。
· 找不到 python 时它不再闷声退出, 会让你先 set "PYTHON=完整路径\\python.exe" 再跑一遍。
· 返回码: 0 练成了 / 2 没有作业或作业号敲错 / 3 数据集是空的 /
  4 trainer.ini 的 trainer_cmd 还没填(只把数据备好, 不假装练过) / 5 训练本身失败。
'''

FILES = {
    "run-train.cmd": _RUN_CMD,
    "trainer/train_lora.py": _TRAIN_PY,
    "trainer/pet_bridge.py": _INIT_PY,
    "trainer/trainer.ini": _INI,
    "trainer/说明.txt": _README,
}


def _enc(name: str, text: str) -> bytes:
    """按"谁来读这个文件"定编码与换行 —— v17.0 双击闪退的根子就在这儿。

    .cmd 是给 cmd.exe 读的: 它按控制台 OEM 码页(本机 chcp 936)一个字节一个字节地解,
    UTF-8 存的中文字节会把紧跟在后面的引号和换行一起吞掉, 命令行当场碎成几条"不是内部
    或外部命令", python 一次都没被叫起来。所以 .cmd 一律纯 ASCII + CRLF, 想说的话全交给
    train_lora.py 用中文打印。非 ASCII 不静默替换成问号, 直接抛出去让部署当场失败:
    宁可铺不出工作区, 也不能铺一份一双击就碎的脚本。
    其余文件(.py/.ini/说明.txt)是给 Python 和记事本看的, 照旧按 UTF-8 写。
    """
    if name.endswith(".cmd"):
        crlf = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return crlf.encode("ascii")
    return text.encode("utf-8")


def pending(ws_dir) -> bool:
    """已经有一份一模一样版本的部署没?  True = 需要(重)写。"""
    ver = Path(ws_dir) / "trainer" / ".version"
    try:
        return ver.read_text(encoding="utf-8").strip() != TRAINER_VERSION
    except OSError:
        return True


def _train_values(text: str) -> dict:
    """取一段 trainer.ini 文本里 [train] 段**真填了值**的键(空值/注释不算)。

    interpolation=None: 模板自带的示例行里有 `%~dp0...` 这种 cmd 变量,
    configparser 默认的插值会把 `%(x)s` 规则套上去, 读一份没填过的 ini 都能当场抛。
    """
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read_string(text)
    except configparser.Error:
        return {}
    if not ini.has_section("train"):
        return {}
    return {k: v for k, v in ini.items("train") if (v or "").strip()}


def _keep_train(path, new_text: str) -> tuple:
    """deploy 重写 trainer.ini 前, 把用户填过的值从旧文件搬回来(v18.2 修 P2-4)。

    规矩: 旧文件 [train] 里的非空值优先 —— 模板有同名键就改写那一行, 模板里没有的
    追加到 [train] 段末尾; 注释、[version] 段和模板新增的空键一律照模板走。
    旧文件读不到/解析不了就当没得搬, 照常铺新模板: 铺不出工作区比丢一个自定义键严重。
    返回 (要落盘的文本, 搬回来的键名列表)。
    """
    try:
        old_text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return new_text, []
    old_vals = _train_values(old_text)
    new_vals = _train_values(new_text)
    keep = sorted(k for k, v in old_vals.items() if v != (new_vals.get(k) or ""))
    if not keep:
        return new_text, []

    def key_of(line):
        s = line.strip()
        if not s or s.startswith((";", "#")) or "=" not in s:
            return None
        return s.split("=", 1)[0].strip().lower()

    lines = new_text.split("\n")
    heads = [i for i, x in enumerate(lines) if x.strip() == "[train]"]
    if not heads:
        return new_text, []
    h = heads[0]
    tails = [i for i in range(h + 1, len(lines)) if lines[i].strip().startswith("[")]
    t = tails[0] if tails else len(lines)
    body = lines[h + 1:t]
    extra = []
    for key in keep:
        hit = [i for i, x in enumerate(body) if key_of(x) == key]
        if hit:
            body[hit[0]] = "%s = %s" % (key, old_vals[key])
        else:
            extra.append("%s = %s" % (key, old_vals[key]))
    if extra:
        while body and not body[-1].strip():
            body.pop()
        body = extra + body + [""]
    return "\n".join(lines[:h + 1] + body + lines[t:]), keep


def deploy(ws_dir, force: bool = False) -> dict:
    """把训练侧脚本铺到工作区。只在 <WS> 内写, 不碰别的盘。

    trainer.ini 例外: 那份里有用户亲手填的 trainer_cmd, 重写前先搬回来(见 _keep_train)。
    """
    ws = Path(ws_dir)
    if not pending(ws) and not force:
        return {"ok": True, "written": [], "skipped": TRAINER_VERSION,
                "dir": str(ws), "ini_kept": []}
    written = []
    ini_kept = []
    try:
        for rel, body in FILES.items():
            dst = ws / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            data = body.replace("@KIT_VERSION@", TRAINER_VERSION)
            if rel.endswith("trainer.ini"):
                data, ini_kept = _keep_train(dst, data)
            with open(dst, "wb") as fh:
                fh.write(_enc(rel, data))
            written.append(rel)
        (ws / "trainer" / ".version").write_text(TRAINER_VERSION, encoding="utf-8")
        (ws / "jobs").mkdir(exist_ok=True)
        (ws / "out").mkdir(exist_ok=True)
    except (OSError, UnicodeEncodeError) as exc:
        # 中文混进 .cmd 模板时 _enc 当场抛(见 _enc): 宁可部署失败, 也不铺碎脚本
        return {"ok": False, "error": repr(exc), "written": written, "dir": str(ws),
                "ini_kept": ini_kept}
    return {"ok": True, "written": written, "dir": str(ws),
            "version": TRAINER_VERSION, "ini_kept": ini_kept}


def write_bridge(ws_dir, info: dict) -> dict:
    """桌宠 -> 训练侧的路标。每次开学习都重写一遍(路径可能变)。"""
    body = dict(info)
    body.setdefault("updated_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    p = Path(ws_dir) / "bridge.json"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(body, fh, ensure_ascii=False, indent=1)
    except OSError as exc:
        return {"ok": False, "error": repr(exc)}
    return {"ok": True, "path": str(p), "version": TRAINER_VERSION}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    target = sys.argv[1] if len(sys.argv) > 1 else r"X:\QianWorkspace"
    print(json.dumps(deploy(target, force=True), ensure_ascii=False))
    print(json.dumps(write_bridge(target, {"pet_dir": r"X:\QianDemo\千小姐桌宠",
                                           "ipc_port": 47843,
                                           "trainer_version": TRAINER_VERSION}),
                     ensure_ascii=False))
    for root, _dirs, names in os.walk(target):
        for n in names:
            print(os.path.relpath(os.path.join(root, n), target))