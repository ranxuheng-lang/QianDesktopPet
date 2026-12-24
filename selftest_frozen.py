"""RXH@2026 v23: 双环境回归之 frozen 桩腿 —— 打包前真机替身。

装机 exe 里 sys.frozen 恒为 True, 而 dev 源码腿 sys.frozen 不存在,
两者对 autobackup/launcher 等模块的分支口径不同(v22 用例 15 翻车根因)。
本脚本把 sys.frozen 桩成 True 后跑全量 selftest, 作为"装后 --selftest"
的打包前替身: dev 腿与桩腿双双 PASS 才允许进入 build_exe.ps1。

用法: python -X utf8 selftest_frozen.py ; 退出码透传 selftest.run()。
桩腿跑完会把结果写到 _HERE/pet.selftest.txt (launcher.APP_DIR 兜底),
这是源码目录的自检证据文件, 与装机 dist 里那份互不干扰。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(_HERE)
sys.path.insert(0, _HERE)
sys.frozen = True   # RXH@2026 v23: 必须在 import 业务模块之前桩上

import selftest  # noqa: E402  RXH@2026 v23: 桩先行, 导入后置是本脚本的设计

if __name__ == "__main__":
    sys.exit(selftest.run())