"""RXH@2026 千小姐 v36 · 灵动人格. Sprite rendering and local interaction cues."""
from functools import lru_cache
from pathlib import Path
import time
import qianroutine as daily
import random
from PIL import Image, ImageDraw, ImageFilter

BLUE = "pet_from_vector.png"
SNOW = "qian_winter.png"
FACES = ("微笑","开怀","害羞","轻嗔","委屈","困倦","思考","惊讶","得意","低落","偷笑","专注")
POSES = (("read","捧卷阅读"),("tea","啜一口茶"),("laugh","掩扇轻笑"),("rest","抱扇小憩"),
         ("sit","席地读书"),("lift","凌空惊讶"),("fold","收起折扇"),("breeze","清风拂袖"))
MODES = {"desk":"工作","friend":"陪伴","play":"娱乐","sleep":"睡眠"}
MOOD = {"blithe":1,"content":0,"proud":8,"tender":0,"uneasy":6,"grievance":4,
        "sulky":3,"melancholy":9,"sleepy":5}
EVENTS = {
    "user_praise":(2,"刚收到夸奖，略带羞意","想起之前的夸奖，心里仍有点高兴"),
    "user_stress":(11,"对方可能有压力。先帮忙理清事情","对方先前有点忙，保持简短"),
    "user_sad":(9,"对方心情可能不太好，先倾听","之前的交流需要温柔些，别追问"),
    "user_scold":(11,"先核对问题、坦率回应","留意前面收到的意见，不索要安慰"),
    "user_done":(1,"对方刚完成了一件事","可以延续完成事情后的轻松感"),
    "user_laugh":(10,"刚才一起笑过","语气可以轻松一点"),
    "user_thanks":(0,"自然回应感谢","保持亲切即可"),
    "fed":(1,"刚收到了零食","还记得先前的小点心"),
    "petted":(2,"刚被摸了摸头","对刚才的互动仍感到安心"),
    "guess_ok":(8,"刚玩过猜心情，对方猜中了","记得对方之前猜对过心情"),
    "guess_no":(10,"猜心情时对方没猜中","保留一点俏皮，别嘲弄对方"),
}
def last_event(p):
    m = getattr(p,'mood',None)
    if not p.cfg.get('emotion_enabled', True) or not getattr(m,'enabled',True):
        return '', 0
    recent = getattr(m, 'recent', {}) or {}
    now = time.time()
    # Only event codes + time; never copy chat, file contents or raw mood causes.
    dates = [(recent.get(k,0),k) for k in EVENTS]
    t,k = max(dates)
    if t and 0 <= now-t < 1800:
        return k, now-t
    return '', 0

def tone(p):
    if not p.cfg.get('character_cues',True) or getattr(p,'_persona',None):
        return ''
    scene = p.cfg.get('life_mode','friend')
    line = {"desk":"正在安静陪工作。先回答问题，简洁明确。","sleep":"休息时被叫醒，轻声简短地回答。",
            "play":"可以俏皮一点，认真问题照常回答。","friend":"温和地陪着对方，少用套话。"}.get(scene,'')
    bits = ['你是千小姐，喜欢读书、品茶，随身带一柄折扇。温婉聪慧，有自己的判断。自然口语，偶尔点到即止地用古风措辞。不要虚构经历或用冷落、内疚催人互动。',line]
    event, age=last_event(p)
    if event:
        bits.append('只作语气参考，无关时不提及。'+EVENTS[event][1 if age<160 else 2]+'。')
    if getattr(getattr(p,'raiser',None),'streak_days',0)>=7:
        bits.append('你们已有熟悉感，无须每次重新自我介绍。')
    return ''.join(bits)

def local_line(p):
    if not p.cfg.get('character_cues',True) or getattr(p,'_persona',None):
        return ''
    event,age=last_event(p)
    if not event or age<40 or getattr(p,'_echo_stamp',0)==p.mood.recent.get(event):
        return ''
    line = {'user_praise':'方才那句夸奖，我可悄悄收进书签里了。',
            'user_done':'刚才忙完那件事，正好歇一歇，喝口茶吧。',
            'user_stress':'咱们慢慢来。手上最着急的是哪一件？',
            'user_sad':'我在这儿。想安静坐一会儿也好。',
            'fed':'那份小点心，配一盏茶刚刚好。',
            'guess_ok':'上回你猜中了。这次，还能猜到我的心思吗？'}.get(event,'')
    if line:
        p._echo_stamp=p.mood.recent.get(event)
    return line

def extra_menu(p):
    poses = [(110+i,title) for i,(_,title) in enumerate(POSES)]
    expressions = [(130+i,title) for i,title in enumerate(FACES)]
    return ("group","动作与表情",[
        (100,"回到待机"),(101,"轮播演示"),("sep",),
        ("group","动作点播 · 新装为站姿",poses),("group","十二种表情",expressions),
        ("sep",),(102,"自主动作",p.cfg.get("idle_poses",True)),
        (103,"视线跟随",p.cfg.get("follow_gaze",True)),
        (104,"性格与互动延续",p.cfg.get("character_cues",True))])

def stage_of(p):
    return getattr(getattr(p,'face35',None),'stage',None)

def choose(p,cmd):
    if 102 <= cmd <= 104:
        k=("idle_poses","follow_gaze","character_cues")[cmd-102]
        p.apply_setting(k,not p.cfg.get(k,True))
        return
    s=stage_of(p)
    if not s:
        p.say("这套立绘还没有配套动作。可以换回青岚。",5)
        return
    if cmd==100:
        s.stop(90)
        p._reaction=('',0)
        p.dirty=True
        return
    if not p.cfg.get("live_face",True):
        p.say("先在「外观与声音」开启动态表情吧。",5)
        return
    if 110<=cmd<118 and not s.full and not getattr(s,'skin',None):
        p.say("这组动作适配青岚。冬装可以试试十二种表情。",6)
        return
    if cmd==101:
        s.play("demo", 40)
    elif 110<=cmd<118:
        s.play(POSES[cmd-110][0], 12)
    elif 130<=cmd<142:
        s.play(cmd-130, 8)
    p._reaction=('',0)
    p.dirty=True

def react(p,action,seconds):
    s=stage_of(p)
    if s:
        if not s.full and not getattr(s,'skin',None) and isinstance(action,str):
            action={"tea":1,"fan":10,"laugh":10,"lift":7,"sit":11}.get(action,0)
        s.play(action,seconds)
        p.dirty=True

@lru_cache(maxsize=3)
def sheet(path):
    with Image.open(path) as im:
        return im.convert('RGBA')

# Sprite boundaries are authored in atlas coordinates. The seated character
# and floating sleeves share a gutter, so the two cells have polygonal edges.
CELLS = {
 'read':('daily',(31,0,452,818)), 'tea':('daily',(536,0,925,818)),
 'laugh':('daily',(1017,0,1427,818)), 'rest':('daily',(1494,0,1885,818)),
 'sit':('actions',(0,339,519,811)), 'lift':('actions',(454,0,959,710)),
 'fold':('actions',(978,0,1426,814)), 'breeze':('actions',(1458,0,1922,814))}
@lru_cache(maxsize=16)
def sprite(folder,pose,w,h):
    name, box=CELLS[pose]
    tile=sheet(folder/('qian_'+name+'.png')).crop(box)
    if pose=='sit':
        ImageDraw.Draw(tile).polygon([(410,0),(519,0),(519,289),(491,271),(455,215)],fill=(0,0,0,0))
    if pose=='lift':
        ImageDraw.Draw(tile).polygon([(0,528),(0,710),(62,710),(27,605)],fill=(0,0,0,0))
    # Discard low-alpha border noise from the source atlas without cropping hair.
    alpha=tile.getchannel('A')
    alpha=alpha.point([0 if i<12 else i for i in range(256)])
    tile.putalpha(alpha)
    bbox=alpha.point([0 if i<85 else i for i in range(256)]).getbbox()
    if bbox:
        tile=tile.crop(bbox)
    ratio=min(w/tile.width, h*.984/tile.height)
    size=(max(1,round(tile.width*ratio)),max(1,round(tile.height*ratio)))
    tile=tile.resize(size, Image.Resampling.LANCZOS)
    left=(w-tile.width)//2
    top=(h-tile.height)//2 if pose=='lift' else h-tile.height-round(h*.008)
    return tile,left,top

# The eye and mouth pieces are aligned independently to the painting. All
# coordinates are relative to the face only, never the character/window pivot.
@lru_cache(maxsize=48)
def features(folder,index,w,h,gaze):
    atlas=sheet(folder/'qian_faces.png')
    col,row=index%4,index//4
    center=(193,547,907,1267)[col]
    line=(190,528,886)[row]
    lips=(278,628,976)[row]
    # Local 3x supersampled translucent layer in the original 843 x 1600 space.
    piece=Image.new("RGBA",(444,315))
    def place(img,cx,cy):
        piece.alpha_composite(img,(int((cx-350)*3-img.width/2),int((cy-155)*3-img.height/2)))
    skin=Image.new('RGBA',piece.size,(251,231,231,0))
    mask=Image.new('L',piece.size)
    d=ImageDraw.Draw(mask)
    for polygon in (
        [(369,202),(375,195),(389,191),(407,193),(410,210),(401,220),(379,220),(370,215)],
        [(442,183),(449,173),(462,168),(481,170),(484,187),(476,197),(450,200),(443,196)],
        [(420,234),(445,228),(450,243),(432,252),(421,249)]):
        d.polygon([((x-350)*3,(y-155)*3) for x,y in polygon],fill=255)
    skin.putalpha(mask.filter(ImageFilter.GaussianBlur(3)))
    piece.alpha_composite(skin)
    for side,(x,y) in enumerate(((390,205),(463,184))):
        ex=center+(-74 if not side else 74)
        ey=line
        cut=atlas.crop((ex-61,ey-46,ex+61,ey+43))
        if gaze and index not in (1,10):
            # Shift iris region inside the eyelash silhouette. Peripheral white
            # and the eye outline stay anchored. Only near-cursor offsets occur.
            direction=gaze
            strip=cut.crop((35,36,87,70))
            cover=Image.new('L',strip.size,0)
            ImageDraw.Draw(cover).ellipse((0,0,51,33),fill=240)
            cover=cover.filter(ImageFilter.GaussianBlur(3))
            cut.paste(strip,(35+direction*9,36),cover)
        eye=cut.resize((132,94),Image.Resampling.LANCZOS).rotate(15,Image.Resampling.BICUBIC,expand=True)
        place(eye,x,y)
    if index==2:
        for cx,cy in ((392,222),(465,201)):
            cheek=atlas.crop((center-121,line+25,center-30,line+70))
            place(cheek.resize((80,40),Image.Resampling.LANCZOS),cx,cy)
    lip=atlas.crop((center-40,lips-27,center+40,lips+27))
    place(lip.resize((78,53),Image.Resampling.LANCZOS).rotate(13,Image.Resampling.BICUBIC,expand=True),434,239)
    x0,y0=round(350*w/843),round(155*h/1600)
    size=(round(498*w/843)-x0,round(260*h/1600)-y0)
    return piece.resize(size,Image.Resampling.LANCZOS),x0,y0

def gaze_direction(p):
    if not getattr(p,'layout',None) or not getattr(p.win,'hwnd',None):
        return 0
    from win32layer import POINT,user32,byref
    pt=POINT()
    if not user32.GetCursorPos(byref(pt)):
        return 0
    dx=pt.x-p.win.pos[0]-p.layout[2]-.51*p.char_w
    dy=pt.y-p.win.pos[1]-p.layout[3]-.125*p.char_h
    if abs(dx)>2.6*p.char_w or abs(dy)>.75*p.char_h or abs(dx)<.18*p.char_w:
        return 0
    return 1 if dx>0 else -1

class Stage:
    def __init__(self,p):
        self.folder=Path(p.assets35)
        self.full=p.cfg.get('asset')==BLUE and all((self.folder/n).is_file() for n in ('qian_actions.png','qian_daily.png'))
        self.faces=(self.folder/'qian_faces.png').is_file()
        self.gaze=0
        self.scan=0
        self.key=(None,None,0)
        self.mode=p.cfg.get('life_mode','friend')
        self.last=''
        self.stop(random.uniform(55,110))

    def stop(self,gap=80):
        self.request=None
        self.until=0
        self.next_at=time.monotonic()+gap
        self.is_auto=False

    def play(self,action,seconds,auto=False):
        self.request=action
        self.start=time.monotonic()
        self.until=self.start+seconds
        self.next_at=self.until+random.uniform(110,210)
        self.is_auto=auto

    def _act(self,now):
        a=self.request
        if a is None or now>=self.until:
            return None
        t=now-self.start
        if a=="demo":
            playlist=([k for k,_ in POSES] if self.full or getattr(self,'skin',None) else [])+list(range(12))
            i=int(t/1.85)
            return playlist[i] if i<len(playlist) else None
        if a=="fan":
            return 'fold' if t<.24 else 'breeze' if t<.62 or t>2.36 else 'laugh'
        return a

    def update(self,p,closed,zone):
        now=time.monotonic()
        mode=p.cfg.get('life_mode','friend')
        chatting=getattr(p,'chat_open',False) or bool(p.chat and p.chat.is_busy())
        enabled=p.cfg.get('live_face',True)
        paused=(not p.cfg.get('idle_poses',True) or getattr(p,'_menu_open',False)
                or getattr(p,'manual_hidden',False) or getattr(p,'_rest_until',0)>time.time()
                or (getattr(p,'_sense_prev',None) or {}).get("fullscreen") or chatting)
        if self.mode!=mode or not enabled:
            self.stop()
            self.mode=mode
        if self.is_auto and (paused or zone):
            self.stop()
        day=daily.active(p)
        sleeping=bool(day and day.resting)
        if self.is_auto and sleeping:
            self.stop()
        if enabled and (self.full or getattr(self,"skin",None)) and not paused and not zone and mode!='sleep' and now>=self.next_at and not sleeping:
            candidates=['read','tea'] if mode=='desk' else ['read','tea','breeze','fold','laugh']
            anchor=getattr(p,'char_anchor',None)
            if anchor and getattr(p,'area',None) and abs(p.area[3]-anchor[1])<=4:
                candidates+=['sit','sit']
            if time.localtime().tm_hour>=22:
                candidates.append('rest')
            edge=bool(anchor and getattr(p,'area',None) and abs(p.area[3]-anchor[1])<=4)
            action=day.pick(mode=='desk',edge,self.last) if day else random.choice([a for a in candidates if a!=self.last])
            self.last=action
            self.play(action,random.uniform(9,16) if action in ('sit','read') else 5,True)
            if day and day.slot in (1,4,7) and action in ("read","sit"):
                self.until+=14
                self.next_at+=14
            if mode=='desk':
                self.next_at+=180
        act=self._act(now)
        if act is None and (mode=='sleep' or (sleeping and not paused)) and self.full and not zone and not chatting:
            act='rest'
        if not enabled:
            act=None
        body=act if isinstance(act,str) and self.full else None
        face=act if isinstance(act,int) else None
        if day:
            day.observe(body,self.is_auto and now<self.until,now)
        if now>=self.scan:
            self.scan=now+.20
            self.gaze=gaze_direction(p) if enabled and not body and not paused and not sleeping and mode!='sleep' and p.cfg.get('follow_gaze',True) else 0
        if enabled and not body and face is None and not closed and mode!='sleep':
            typ,age=last_event(p)
            if zone=='head':
                face=2
            elif zone=='hand':
                face=0
            elif chatting:
                face=6 if p.chat and p.chat.is_busy() else 11
            elif typ and age<=5:
                face=EVENTS[typ][0]
            elif self.gaze:
                face=11
            elif p.cfg.get('emotion_enabled',True) and getattr(p.mood,'enabled',True):
                mood=getattr(p.mood,'mood','calm')
                if getattr(p.mood,'intensity',0)>=.4:
                    face=MOOD.get(mood)
        if not enabled or not self.faces:
            face=None
        new=(body,face,self.gaze if face==11 else 0)
        if new!=self.key:
            self.key=new
            p.dirty=True

    def picture(self,p):
        k=self.key[0]
        if k:
            return sprite(self.folder,k,p.char_w,p.char_h)
        return p.char_img,0,0

    def overlay(self,p,canvas,x,y):
        _,face,gaze=self.key
        if face is not None:
            patch,l,t=features(self.folder,face,p.char_w,p.char_h,gaze)
            canvas.alpha_composite(patch,(x+l+getattr(self,"shift",0),y+t))
            return True
        return False

    def drag_frame(self,p):
        if not self.full or not p.cfg.get('live_face',True) or not getattr(p,'base',None) or not p.layout:
            return
        from petlayout import alpha_rects
        w,h,x,y=p.layout
        if p.base.size!=(w,h):
            return
        # Change the cached surface once under mouse capture. Keep the same
        # window origin, pixel dimensions, anchor and grab offsets.
        frame=p.base.copy()
        frame.paste((0,0,0,0),(x,y,x+p.char_w,y+p.char_h))
        part,l,t=sprite(self.folder,'lift',p.char_w,p.char_h)
        opacity=max(.25,min(1.,float(p.cfg.get('opacity',1))))
        if opacity<.999:
            part=part.copy()
            part.putalpha(part.getchannel("A").point(lambda a:round(a*opacity)))
        frame.alpha_composite(part,(x+l,y+t))
        p.win.show_image(frame)
        p.win.set_region(alpha_rects(frame.getchannel('A'),cell=6,thresh=6),cell=1)
        self.stop()

