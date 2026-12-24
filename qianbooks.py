"""rxh@2026 · generate the public manuals from plain text only."""
from io import BytesIO
from docx import Document


def document(title, sections):
    doc = Document()
    doc.core_properties.author = 'rxh@2026'
    doc.core_properties.last_modified_by = 'Qian Desktop Pet'
    doc.add_heading(title, 0)
    for heading, text in sections:
        doc.add_heading(heading, 1)
        doc.add_paragraph(text)
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


BOOKS = (
    document('千小姐 · 开源版使用指南', [
        ('运行', '先运行 python demo_assets.py，再运行 python main.py --pet。右键打开菜单，使用设置面板调整透明度、尺寸和提醒。'),
        ('隐私', '示例版不含真实账号或历史。使用聊天前请自行配置模型，并核对服务商、联网和记录选项。不要分享运行目录。'),
        ('素材', '示例使用几何图形，未附原画、配音或专用表情图集。可在 assets 放入自有透明 PNG，并在面板设置文件名。'),
        ('退出', '从右键菜单选择退出。示例无需安装开机启动服务。')]),
    document('千小姐 · 开源版技术说明', [
        ('环境', 'Windows 11，建议 Python 3.13。依赖见 requirements.txt，使用 python main.py --selftest 进行自检。'),
        ('模块', 'launcher 管理设置。pet 和 petevents 调度交互，configui 提供设置界面，qianhome 管理家园。'),
        ('数据', '源码运行时在项目目录写入 settings.json 和运行记录。发布时只使用 git 跟踪的文件。'),
        ('构建', '安装 PyInstaller 后运行 python build_public.py。构建不更改现有安装或开机启动。')])
)
