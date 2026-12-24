"""千小姐 · v35 灵动陪伴 / RXH@2026. Overlay state never moves the window."""
import contextlib
import math
import random
import time
from pathlib import Path

from functools import lru_cache
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import talkbudget
import qianstage as stage
import qianroutine as daily
import qianwork as work
import qianhome as home

ORIGINAL = 'pet_from_vector.png'
WINTER = 'qian_winter.png'
MODES = [('desk', '工作'), ('friend', '陪伴'), ('play', '娱乐'), ('sleep', '睡眠')]
ICONS = {'blithe': '✦', 'proud': '✦', 'tender': '♡', 'uneasy': '…',
         'grievance': '…', 'sulky': '!', 'melancholy': '…', 'sleepy': 'Z',
         'content': '♡'}

@lru_cache(maxsize=32)
def symbol_font(size, font):
    try:
        return ImageFont.truetype('C:/Windows/Fonts/seguisym.ttf',size)
    except OSError:
        return font(size,bold=True)

def mode(p):
    return p.cfg.get('life_mode', 'friend')

def quiet(p):
    return mode(p) == 'sleep' or time.time() < getattr(p, '_rest_until', 0)

def blocked(p, kind):
    if daily.asleep(p) and not kind.startswith('remind:'):
        return True
    if quiet(p) or getattr(p, 'dragging', False) or getattr(p, '_menu_open', False):
        return True
    if getattr(p, 'manual_hidden', False) or not getattr(p, 'codex_up', True):
        return True
    if p.cfg.get('proactive_mute_fullscreen', True) and (getattr(p, '_sense_prev', None) or {}).get('fullscreen'):
        return True
    if p.cfg.get('talk_night_quiet') and talkbudget.in_range(talkbudget.parse_night_hours(p.cfg.get('talk_night_hours', '23-6'))):
        return True
    if mode(p) == 'desk' and not kind.startswith('remind:'):
        return True
    return False

def rest(p):
    if mode(p) == 'sleep':
        p.commit_cfg({'life_mode': 'friend'})
        p._rest_until = 0
    elif quiet(p):
        p._rest_until = 0
    else:
        p._rest_until = time.time() + 3600
        p._pass_until = 0
    return '我安静陪你一小时。想聊天，随时叫我。' if quiet(p) else '好呀，我回来啦。'

def merge(events):
    """One display event. Preserve all constituent kinds for rewards and counts."""
    pending = {e['kind']: e for e in events if isinstance(e, dict) and e.get('kind') and e.get('text')}
    if not pending:
        return []
    kinds = list(pending)
    if len(kinds) == 1:
        return [dict(pending[kinds[0]], kinds=kinds)]
    words = []
    if 'focus' in pending:
        words.append('这一轮专注完成啦')
    if 'wrap' in pending:
        words.append('今天辛苦啦，收个尾吧')
    if 'sit' in pending:
        words.append('起来走走')
    if 'eyes' in pending:
        words.append('看看远处')
    if 'water' in pending:
        words.append('喝口水')
    if 'meal' in pending:
        words.append('一起去吃饭吧')
    return [dict(pending[kinds[0]], kinds=kinds, text='，'.join(words)+'。')]

def next_retry(p, ok):
    p._news_failures = 0 if ok else min(6, getattr(p, '_news_failures', 0) + 1)
    p._news_after = 0 if ok else time.monotonic() + min(900, 60 * 2 ** (p._news_failures - 1))

def dialog(p,cmd):
    import launcher as L
    c=p.cfg
    def flag(k):
        return '开' if c.get(k) else '关'
    if cmd==89:
        title='千小姐 · 隐私与记忆'
        roots=c.get('file_view_roots') or []
        scope='、'.join(map(str,roots)) if isinstance(roots,list) else str(roots)
        msg=('对话日志  %s    对话记忆  %s    对话学习  %s\n'
             '联网查询  %s    文件查看  %s    研读前确认  %s\n\n'
             '文件查看范围  %s\n\n'
             '对话、学习档案、研读笔记和备份保存在桌宠目录。关闭开关不会删除已有记录。\n'
             '对话及学习通过当前模型路由处理，可能由第三方服务接收。聊天可能附带过往对话、学习档案及研读笔记。'
             '手动学习与研读的确认不涵盖聊天、后台对话学习、搜索或见闻更新。\n\n'
             '可从“隐私与记忆”打开对话日志，在“对话与研读”查看学习档案和研读笔记。'
             '设置中可搜索“文件查看”或 file_view_roots 调整范围。') % (
                 flag('chat_log_enabled'),flag('chat_memory_enabled'),flag('learn_enabled'),
                 flag('web_search_enabled'),flag('file_view_enabled'),flag('confirm_textbook'),scope[:230] or '未指定，请核对设置')
    elif cmd in (27,78):
        title='确认手动学习' if cmd==27 else '确认本轮研读'
        desc=('将取近期对话样本、现有学习档案和待学教材摘录，生成新版学习档案。' if cmd==27 else
              '将分段读取学习文件夹里的待读教材，每轮最多 %s 段，每段约 %s 字，结果写入研读笔记。' % (
                  c.get('study_chunks_per_run',8),c.get('study_chunk_chars',3000)))
        msg=('%s\n\n本轮内容会通过当前模型路由发送，可能由第三方服务处理。请确认学习文件夹里的资料适合发送。\n\n是否继续？' % desc)
    elif cmd==22:
        title='清空当前对话'
        msg='清空前会保留一份对话日志备份。已有学习档案和研读笔记不会被删除。继续吗？'
    elif cmd==75:
        title='导出本地数据'
        msg='压缩包可能含私人对话、学习笔记和配置。请单独保管，分享前检查内容。继续导出吗？'
    else:
        return False
    p._menu_open=True
    try:
        L.MENU_PATH.write_text('dialog',encoding='ascii')
        return p.win.notice(title,msg,cmd!=89)
    except Exception as exc:
        L.log('无法显示确认窗口，已取消 %r'%exc)
        return False
    finally:
        p._menu_open=False
        with contextlib.suppress(OSError):
            L.MENU_PATH.unlink(missing_ok=True)

def group_menu(p, flat):
    entries = {i[0]:i for i in flat if i[0] != 'sep'}
    sep = ('sep',)
    def section(name, *ids):
        return ('group', name, [entries[i] if isinstance(i,int) else i for i in ids if i in entries or isinstance(i,tuple)])
    skin = p.cfg.get('asset')
    state = dict(MODES).get(mode(p), '陪伴')
    controls = [('group', '场景 · ' + state,
                 [(82+i, title, key == mode(p)) for i,(key,title) in enumerate(MODES)]),
                (72, '结束勿扰' if quiet(p) else '勿扰一小时   免费')]
    privacy = [ (170,'记忆与研读…'), (89, '数据使用说明…'), (90, '本地文件查看', bool(p.cfg.get('file_view_enabled'))),
                (91, '对话记忆', bool(p.cfg.get('chat_memory_enabled'))),
                (92, '对话学习', bool(p.cfg.get('learn_enabled'))),
                (93, '联网查询', bool(p.cfg.get('web_search_enabled')))]
    menu = [entries[20], (81, '摸摸头'), entries[50], entries[60], *controls, sep,
            daily.menu(p),home.menu(p),work.menu(p),stage.extra_menu(p),
            section('陪我玩', 51, 67, 68, 69, 70, 71, sep, 31, 49),
            section('成长与见闻', 36, 61, 66, 74, 73, sep, 57, 33, 35, 48),
            section('日常提醒', 54, 55, 56, 62, 63, 64, 65),
            section('外观与声音', (86,'原画 · 青岚', skin==ORIGINAL),
                    (87,'冬装 · 初雪', skin==WINTER),
                    (88,'动态表情',p.cfg.get('live_face', True)), sep, 6, 7, 8, 9, 52, 53),
            section('对话与研读', 42, 27, 29, 76, 77, 78, 79, 80, sep, 43, 44, 45, 46),
            section('隐私与记忆', *privacy, sep, 24, 47, 75, 22), sep, entries[40], entries[1], entries[99]]
    if 25 in entries:
        menu.insert(0, entries[25])
    return menu

def respond(p, cmd):
    if cmd == 81:
        p._pet_now()
    elif 82 <= cmd <= 85:
        key, title = MODES[cmd-82]
        p._rest_until = 0
        p._pass_until = 0
        p.commit_cfg({'life_mode':key})
        p.say(dict(desk='你专心忙，我只提醒要紧的事。',friend='好呀，我在这儿陪你。',
                   play='来玩吧，点一下我的扇子试试。',sleep='晚安。要叫醒我，就选结束勿扰。')[key],4)
    elif cmd in (86,87):
        target = ORIGINAL if cmd == 86 else WINTER
        if not (p.assets35/target).is_file():
            p.say('找不到这件衣服，先穿现在这件吧。',4)
            return
        p.commit_cfg({'asset':target})
        p.say('还是这身青岚最自在。' if cmd == 86 else '初雪落在袖口啦。',4)
    elif cmd == 88:
        p.commit_cfg({'live_face':not p.cfg.get('live_face',True)})
    elif 90 <= cmd <= 93:
        key = ('file_view_enabled','chat_memory_enabled','learn_enabled','web_search_enabled')[cmd-90]
        p.apply_setting(key,not p.cfg.get(key))

def region(p, x, y):
    if not p.layout or p.cfg.get('asset') not in (ORIGINAL, WINTER):
        return ''
    u,v = (x-p.layout[2])/p.char_w,(y-p.layout[3])/p.char_h
    show=stage.stage_of(p)
    if show and show.key[0]:
        pose=show.key[0]
        tile,l,t=show.picture(p)
        a,b=(u*p.char_w-l)/tile.width,(v*p.char_h-t)/tile.height
        if 0<=a<=1 and 0<=b<=1:
            if .30<=a<=.68 and b<(.33 if pose=='sit' else .21):
                return 'head'
            return 'pose'
        return ''
    if .33 <= u <= .66 and .01 <= v < .17:
        return 'head'
    if .15 <= u < .43 and .155 <= v < .30:
        return 'fan'
    if .73 <= u <= .86 and .35 <= v <= .45:
        return 'hand'
    if .24 <= u <= .82 and .57 <= v <= .88:
        return 'dress'
    return ''

def touch(p,x,y):
    zone = region(p,x,y)
    if zone and getattr(p,'home40',None):p.home40.kick=time.monotonic()
    if zone == 'head':
        return p._pet_now()
    if zone == 'pose':
        day=daily.active(p)
        show=stage.stage_of(p)
        if day and day.resting and mode(p)!='sleep' and show and show.key[0]=='rest':
            daily.perform(p,156)
        stage.choose(p,100)
        return True
    if zone == 'fan':
        stage.react(p,'fan',2.85)
    elif zone:
        stage.react(p,0,2.2)
    if not zone:
        return False
    p._reaction = (zone,time.monotonic())
    p.sound('poke')
    p.recap_note('pokes',1)
    lines = {'fan':('借你一缕清风。','猜猜扇子后面藏着什么？','扇底有风，今天的烦恼就吹走吧。'),
             'hand':('拉钩，说好了。','手给你，慢慢来。'),
             'dress':('披上这层绒边，就不怕雪了。' if p.cfg.get('asset')==WINTER else '裙摆上的花纹，是一朵朵小云呀。',)}
    if zone == 'fan' and mode(p)=='play':
        return p.guess_start() or True
    p.say(random.choice(lines[zone]),4)
    return True

class Portrait:
    """An atlas of two eye regions. Only changes the draw layer at the same anchor."""
    def __init__(self, p):
        self.stage = None
        self.patch = None
        self.key = None
        self.due = time.monotonic()+random.uniform(3.5,6.5)
        self.end = 0
        if p.cfg.get('asset') not in home.SKINS or p.src.size not in ((843,1600),(910,1728),(533,1011)):
            return
        with Image.open(Path(p.assets35)/'qian_smile.png') as atlas:
            bounds=(396,179,531,251)
            tile=atlas.crop(bounds).convert('RGBA')
        mask=Image.new('L',tile.size)
        draw=ImageDraw.Draw(mask)
        draw.polygon([(4,49),(12,30),(38,28),(51,40),(52,61),(15,71),(6,63)],fill=255)
        draw.polygon([(79,19),(90,7),(113,0),(130,4),(131,33),(91,47),(79,38)],fill=255)
        mask=mask.filter(ImageFilter.GaussianBlur(2))
        tile.putalpha(mask)
        s=p.char_h/1728
        self.patch=tile.resize((max(1,round(tile.width*s)),max(1,round(tile.height*s))), Image.Resampling.LANCZOS)
        self.offset=round(bounds[0]*s),round(bounds[1]*s)
        self.stage=stage.Stage(p)
        self.stage.skin=p.cfg.get('asset')
        self.stage.shift=round(p.char_w*{home.SKINS[1]:.009,home.SKINS[2]:-.014,home.SKINS[3]:-.035}.get(self.stage.skin,0))
        self.offset=(self.offset[0]+self.stage.shift,self.offset[1])

    def advance(self,p):
        if self.patch is None or p.dragging or not p.win.visible:
            return
        now=time.monotonic()
        if now>=self.due:
            self.end=now+.17
            self.due=now+random.uniform(4.1,8.0)
        zone,start=getattr(p,'_reaction',('',0))
        age=now-start
        if age>=1.55:
            zone=''
        mood=getattr(p.mood,'mood','calm') if p.cfg.get('emotion_enabled',True) else 'calm'
        napping=daily.asleep(p) and p.cfg.get("idle_poses",True) and not getattr(p,"chat_open",False) and not (p.chat and p.chat.is_busy())
        sleepy=mode(p)=='sleep' or mood=='sleepy' or napping
        happy=mood in ('blithe','content','proud')
        closed=((mode(p)=='sleep' or napping) and not zone) or now < self.end or zone=='head' and age<1.1 or happy and now<self.end+.36
        if self.stage:
            self.stage.update(p,closed,zone)
        icon='Z' if sleepy else ICONS.get(mood,'')
        if zone:
            icon='✦' if zone in ('fan','dress') else '♡'
        elif p.chat is not None and p.chat.is_busy():
            icon='…'
        elif mode(p)=='desk':
            icon=''
        frame=int(age*10) if zone else 0
        key=(closed,icon,zone,frame) if p.cfg.get('live_face',True) else None
        if key!=self.key:
            self.key=key
            p.dirty=True

    def paint(self,p,canvas,x,y,font):
        if not self.key:
            return
        closed,icon,zone,frame=self.key
        if self.stage and self.stage.key[0]:
            return
        featured=self.stage and self.stage.overlay(p,canvas,x,y)
        if closed and not featured:
            canvas.alpha_composite(self.patch,(x+self.offset[0],y+self.offset[1]))
        if not icon:
            return
        u,v={'fan':(.215,.14),'dress':(.76,.57),'hand':(.88,.36)}.get(zone,(.76,.092))
        size=max(11,min(36,round(p.char_h*.064)))
        draw=ImageDraw.Draw(canvas)
        style=symbol_font(size,font)
        rise=frame*p.char_h*.003
        tint=(255,219,225) if icon=='♡' else (255,237,194) if icon=='✦' else (230,229,255)
        draw.text((x+u*p.char_w,y+v*p.char_h-rise),icon,font=style,anchor='mm',
                  fill=tint+(255,),stroke_width=max(1,size//12),stroke_fill=(74,61,110,255))
        if zone=='fan':
            for j in range(3):
                a=frame*.15+j*2.094
                dx=math.cos(a)*size*.92
                dy=math.sin(a)*size*.7
                draw.text((x+u*p.char_w+dx,y+v*p.char_h+dy-rise),'·',font=style,anchor='mm',
                          fill=tint+(255,),stroke_width=1,stroke_fill=(95,79,133,255))

