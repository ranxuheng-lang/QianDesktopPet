"""Build a new, isolated source distribution. rxh@2026"""
import subprocess
import sys
from pathlib import Path
from demo_assets import generate


def build():
    root = Path(__file__).resolve().parent
    out = root / "dist" / "QianDesktopPet"
    if out.exists():
        raise FileExistsError(out)
    assets = root / "build" / "demo"
    generate(assets)
    cmd = [sys.executable, "-m", "PyInstaller", "--windowed",
           "--distpath", "dist", "--workpath", "build/pack",
           "--add-data", "build/demo:assets", "--add-data", "task.template.ps1:.",
           "--name", "QianDesktopPet", "--icon", "build/demo/pet.ico",
           "--collect-all", "docx", "--collect-submodules", "PIL", "main.py"]
    subprocess.run(cmd, cwd=root, check=True)


if __name__ == "__main__":
    build()
