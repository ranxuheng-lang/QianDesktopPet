# 千小姐桌宠 · Qian Desktop Pet

Windows 桌面伙伴的开源示例版，基于 v40.7。可以拖动角色、调整尺寸和透明度、设置提醒、体验养成和家园。示例角色是用几何图形绘制的围巾兔。

## 快速开始

在 Windows 11、Python 3.13 环境，用 PowerShell 进入解压目录。建议使用独立可写目录，不要覆盖已有桌宠安装。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe demo_assets.py
.\.venv\Scripts\python.exe smoke_test.py
.\.venv\Scripts\python.exe main.py --selftest
.\.venv\Scripts\python.exe main.py --pet
```

右键打开菜单。按 Ctrl+F 可在设置面板查找配置项。退出请使用右键菜单。直接运行即可，无需注册开机启动。请避免与其他版本同时使用相同热键。

## 公开版的边界

- 仅含源码、示例资源生成器和两份简版手册的生成代码。原画、动作图集、配音、个人手册和任何运行数据均不提供。部分专用动作或语音入口需要自备授权资源。缺少图集时使用基础姿态。
- 角色素材由 demo_assets.py 在本机生成，该脚本会跳过已经存在的同名文件。替换角色时请使用有权使用的透明 PNG。家园以 720 × 480 为基准。
- 默认关闭模型聊天、主动搭话、联网检索、摘要、文件浏览、自动学习和公用 AI 研读。私有版的开启状态和验收记录不适用于本示例。
- 若自行开启聊天、新闻、天气、学习或检索，输入及相关上下文可能发往配置的服务商。开启前请检查目录范围、服务地址和记录选项。仅处理有权使用的数据。
- 程序可能在运行目录生成设置、数据库、日志、手册和养成记录。不要分享整个运行目录。仅提交经人工审核的源码。示例默认使用本机回环端口 47843，勿转发到公网。

## 可选构建

在同一虚拟环境安装 PyInstaller 后运行构建脚本。生成目录如已存在，先将其另存，构建器会拒绝覆盖。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe build_public.py
.\dist\QianDesktopPet\QianDesktopPet.exe --pet
```

构建使用单独生成的示例资源。不要把包含个人数据的目录作为构建输入，也不要把本地二进制直接提交到本仓库。

## 代码导航

| 文件 | 用途 |
| --- | --- |
| main.py、launcher.py | 入口、设置、实例管理 |
| pet.py、petevents.py | 行为、命令分发与绘制 |
| configui.py | 配置面板 |
| qianstage.py、qianhome.py | 姿态与家园 |
| qianbooks.py | 两份开源版简明手册 |
| selftest.py、smoke_test.py | 自检与公开版验收 |

## 许可

Copyright 2026 rxh@2026

项目代码与原创示例生成器按 [Apache-2.0](LICENSE) 授权。请保留 [NOTICE](NOTICE)。第三方依赖按各自许可证分发。
