"""Public distribution smoke checks. rxh@2026"""
from pathlib import Path
from tempfile import TemporaryDirectory
from demo_assets import generate
from PIL import Image
import launcher as L
import qianplus
import qianhome

with TemporaryDirectory() as tmp:
    folder = Path(tmp)
    generate(folder)
    for skin in qianhome.SKINS:
        image = qianhome.costume(folder, skin)
        assert image.getbbox()
    with Image.open(folder / 'home40.png') as im:
        assert im.size == (720, 480)
    for i in range(2):
        assert qianplus.valid_doc(qianplus.restore(folder, i))
    for key in ('chat_enabled', 'study_allow_public', 'study_doc_enabled',
                'file_view_enabled', 'web_search_enabled', 'learn_enabled',
                'proactive_enabled', 'study_enabled', 'digest_enabled'):
        assert L.DEFAULTS[key] is False, key
    assert not L.DEFAULTS['api_key']
print('PASS public defaults, generated sprites and manuals')
