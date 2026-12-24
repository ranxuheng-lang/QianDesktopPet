"""四季家园。桌面角色和家园共用衣橱和本地配置。"""
import time, math, json, ctypes, wave, array
from pathlib import Path
from functools import lru_cache
from PIL import Image, ImageDraw
import launcher as L
import qianplus as plus
SKINS=('pet_from_vector.png','spring40.png','summer40.png','autumn40.png','qian_winter.png')
LABELS=('青岚','春樱','夏荷','秋枫','初雪')
WORDS=('你回来啦，我一直都在。','这页书，我们一起读吧。','茶刚刚好，歇一会儿吧。','晚安，明天见。')
THINGS=('宫灯','兰草','书卷','团扇')
DEFAULT={'宫灯':[120,380],'书卷':[585,410]}
def costume(folder,name):
    if name not in SKINS[1:4]:
        return Image.open(Path(folder)/name).convert('RGBA')
    i=SKINS.index(name)-1
    with Image.open(Path(folder)/'season40.png') as sheet:
        x=(0,524,1014,1536)
        part=sheet.crop((x[i],0,x[i+1],1011)).convert('RGBA')
        frame=Image.new('RGBA',(533,1011))
        frame.alpha_composite(part,((533-part.width)//2,0))
        return frame

def mci(command):
    buf=ctypes.create_unicode_buffer(128)
    if ctypes.windll.winmm.mciSendStringW(command,buf,128,0):
        return ''
    return buf.value.lower()

@lru_cache(maxsize=1)
def envelope(path):
    with wave.open(str(path),'rb') as f:
        samples=array.array('h',f.readframes(f.getnframes()))
        step=f.getframerate()*f.getnchannels()//25
    return [min(1,max(0,(sum(map(abs,samples[i:i+step]))/step-75)/700)) for i in range(0,len(samples),step)]

class Home:
    def __init__(self,folder):
        self.path=Path(folder)/'千小姐家园.json'
        self.items=dict(DEFAULT)
        self.read=False
        self.reader=plus.Reader()
        self.joints=[[0.,0.] for _ in range(4)]
        self.voice=False
        self.motion=True
        self.saved=[]
        self.fault=False
        self.playing=False
        self.mouth=0
        self.time=0
        self.last=0
        self.kick=0
        self.bones=[[0.,0.] for _ in range(3)]
        if self.path.exists():
            try:
                d=json.loads(self.path.read_text('utf8'))
                if not isinstance(d,dict) or not isinstance(d.get('saved'),list) or not isinstance(d.get('items'),dict):
                    raise ValueError
                if any(type(d.get(k,False)) is not bool for k in ('read','voice','motion')):
                    raise ValueError
                if any(k not in SKINS for k in d['saved']):
                    raise ValueError
                items={}
                for k,pos in d['items'].items():
                    if k not in THINGS or not isinstance(pos,list) or len(pos)!=2 or any(type(n) is not int for n in pos):
                        raise ValueError
                    x,y=pos
                    items[k]=[max(42,min(678,x)),max(55,min(425,y))]
                self.items=items
                self.saved=[s for s in SKINS if s in d['saved']]
                self.motion=d.get('motion',True)
                self.voice=d.get('voice',False)
                self.read=d.get('read',False)
            except (OSError,ValueError,RecursionError) as exc:
                self.fault=True
                L.log('家园配置未加载，朗读与配音已关闭 '+type(exc).__name__)
    def save(self):
        if self.fault:return False
        try:
            plus.atomic(self.path,json.dumps(dict(items=self.items,read=self.read,voice=self.voice,motion=self.motion,saved=self.saved),ensure_ascii=False).encode('utf8'))
            return True
        except OSError as exc:
            L.log('家园设置未保存 '+type(exc).__name__)
            return False
    def stop(self):
        self.reader.stop()
        if self.playing:mci('close qxj40')
        self.playing=False
        self.mouth=0
    def speak(self,p,i):
        self.stop()
        p.say(WORDS[i],4)
        if not self.voice:return
        path=L.ASSET_DIR/'voice40.wav'
        try:
            self.samples=envelope(path)
            mci('open "'+str(path)+'" type waveaudio alias qxj40')
            mci('set qxj40 time format milliseconds')
            mci('play qxj40 from %d to %d'%(i*3000,(i+1)*3000))
            self.playing=mci('status qxj40 mode')=='playing'
            if not self.playing:mci('close qxj40')
        except (OSError,EOFError,wave.Error,ValueError) as exc:
            L.log('配音未播放 '+type(exc).__name__)
            self.stop()
    def step(self,p):
        now=time.monotonic()
        if self.reader.proc and (not p.win.visible or p.cfg.get('life_mode')=='sleep' or getattr(p,'_rest_until',0)>time.time()):
            self.stop()
            p.dirty=True
        self.reader.tick(p)
        self.mouth=self.reader.level
        if self.playing:
            if not self.voice or not p.win.visible or mci('status qxj40 mode')!='playing':
                self.stop()
            else:
                pos=int(mci('status qxj40 position') or 0)
                self.mouth=self.samples[min(len(self.samples)-1,pos//40)]
            p.dirty=True
        if p.dragging:
            self.kick=now
            return
        if not self.motion or not p.win.visible or p.cfg.get('asset') not in SKINS or not p.cfg.get('live_face',True):return
        # No standing mesh is visible during a full illustrated action.
        stage=getattr(getattr(p,'face35',None),'stage',None)
        if (stage and stage.key[0] and not self.playing and not self.reader.proc
                and now-getattr(self,'demo',-100)>=8):
            return
        if now-self.last<.075:return
        dt=min(.12,now-self.last)
        self.last=now
        self.time=now
        plus.update(self,p,now,dt)
        # Damped secondary joints. Integrate in substeps to remain stable after stalls.
        delta=now-self.kick
        for j,(k,damp) in enumerate(((42,5),(25,4),(80,3.6))):
            x,v=self.bones[j]
            target=math.sin(now*2.1+j)*.42+math.exp(-delta*2.6)*math.sin(delta*8)*2.3
            for _ in range(6):
                v+=((target-x)*k-damp*v)*dt/6
                x+=v*dt/6
            self.bones[j]=[x,v]
        if (now-self.kick<3 or now-getattr(self,'redraw',0)>.15):
            self.redraw=now
            p.dirty=True

@lru_cache(maxsize=4)
def _geometry(w,ht):
    """Cache only static weights and topology. No user images or poses are retained."""
    xs=[round(i*w/12) for i in range(13)]
    ys=[round(i*ht/24) for i in range(25)]
    cells=[]
    for i,(l,r) in enumerate(zip(xs,xs[1:])):
        for j,(top,bottom) in enumerate(zip(ys,ys[1:])):
            cells.append(((l,top,r,bottom),i*25+j))
    def vertex(x,y):
        u=x*843/w
        v=y*1600/ht
        def weight(cx,cy,rx,ry):
            return max(0,1-((u-cx)/rx)**2-((v-cy)/ry)**2)**2
        rotations=tuple((cx,cy,k,f) for k,(cx,cy,f) in enumerate((
            (430,284,weight(420,154,318,283)),(581,481,weight(672,687,184,356)),
            (411,707,weight(410,394,566,672)))) if f)
        return (x,y,u,v,weight(206,356,235,322),rotations,weight(418,346,540,729),
                weight(126,605,124,156)+weight(641,458,141,198),
                weight(117,953,170,355)+weight(740,1020,149,319),
                weight(716,1419,66,112)+weight(59,1227,57,108)+weight(686,1008,65,94))
    return tuple(vertex(x,y) for x in xs for y in ys),tuple(cells)

def rig(im,h):
    w,ht=im.size
    vertices,cells=_geometry(w,ht)
    t=h.time
    hair,sleeve,cord=(a[0] for a in h.bones)
    arm=.035*math.sin(t*1.62)+.10*math.exp(-max(0,t-h.kick)*1.6)*math.sin(6*(t-h.kick))
    neck,left,right,waist=(j[0] for j in h.joints)
    angles=(neck,right,waist)
    breath=5*math.sin(t*2.1)
    nodes=[]
    for x,y,u,v,elbow,rotations,body,tuft,cuff,tassel in vertices:
        dx=dy=0.
        if elbow:
            dx,dy=plus.rotate(u,v,270,516,(arm+left)*elbow)
        for cx,cy,k,f in rotations:
            rx,ry=plus.rotate(u,v,cx,cy,angles[k]*f)
            dx+=rx
            dy+=ry
        dy+=breath*body
        dx+=hair*24*tuft
        dx+=sleeve*20*cuff
        dx+=cord*27*tassel
        nodes.append((x+dx*w/843,y+dy*ht/1600))
    mesh=[(box,nodes[i]+nodes[i+1]+nodes[i+26]+nodes[i+25]) for box,i in cells]
    result=im.transform(im.size,Image.Transform.MESH,mesh,Image.Resampling.BILINEAR)
    feet=(0,int(ht*.92),w,ht)
    result.paste(im.crop(feet),feet)
    return result

def paint(p,canvas,x,y,part,dx,dy,font,stage):
    h=getattr(p,'home40',None)
    name=p.cfg.get('asset')
    standing=not (stage and stage.key[0])
    if h and h.motion and time.monotonic()-getattr(h,'demo',-100)<8 and name in SKINS:
        part,dx,dy=p.char_img,0,0
        standing=True
    if h and (h.playing or h.reader.proc) and not standing and name in SKINS:
        part,dx,dy=p.char_img,0,0
        standing=True
    if not h or not standing or name not in SKINS:
        canvas.alpha_composite(part,(x+dx,y+dy))
        if getattr(p,'face35',None):p.face35.paint(p,canvas,x,y,font)
        return
    frame=part.copy()
    if getattr(p,'face35',None):p.face35.paint(p,frame,0,0,font)
    if h.mouth>.08 and p.cfg.get('live_face',True):
        u,v=((.516,.149),(.527,.151),(.498,.151),(.488,.151),(.516,.149))[SKINS.index(name)]
        a,b=frame.width*u,frame.height*v
        r=max(1,frame.height*.005*h.mouth)
        ImageDraw.Draw(frame).ellipse((a-frame.height*.009,b-r,a+frame.height*.009,b+r),fill='#a75969')
    if name in SKINS and h.time and h.motion and p.cfg.get('live_face',True):
        frame=rig(frame,h)
    canvas.alpha_composite(frame,(x+dx,y+dy))

def menu(p):
    h=getattr(p,'home40',None)
    if not h:return ('group','四季家园',[(180,'打开家园…')])
    return ('group','四季家园',[(180,'衣橱与布置…'),('group','换装',[(181+i,s,p.cfg.get('asset')==SKINS[i]) for i,s in enumerate(LABELS)]),
        (186,'本地配音',h.voice),(187,'站姿动态',h.motion),(193,'聊天朗读 · Windows',h.read),(196,'连续动作演示'),('group','互动台词',[(188+i,s) for i,s in enumerate(WORDS)]),(192,'停止朗读与配音'),('sep',),(194,'产品说明书…'),(195,'技术手册…')])

def action(p,cmd):
    h=p.home40
    if cmd in (194,195):
        plus.manual(p,cmd-194)
    elif cmd in (193,186) and h.fault:
        h.stop()
        p.say('家园配置损坏，语音已停用。请先备份并移走家园文件后重启。',7)
    elif cmd==193:
        h.read=not h.read
        if not h.read:h.stop()
        if not h.save():
            h.read=False
            h.stop()
            p.say('朗读已停止，未能保存。重启前请检查写入权限。',6)
        else:
            p.say('已开启本机朗读。' if h.read else '聊天朗读已关闭。',4)
    elif cmd==196:
        h.demo=time.monotonic()
        p.say('看我点头、摇扇，再向你行个礼。' if h.motion and p.cfg.get('live_face',True) else '请先开启站姿动态和动态表情。',4)
    elif cmd==180:
        panel=p._ensure_panel()
        if panel:
            skin=p.cfg.get('asset')
            panel.probe(lambda:room(panel,h,skin))
    elif 181<=cmd<=185:
        name=SKINS[cmd-181]
        try:costume(L.ASSET_DIR,name)
        except OSError:
            p.say('服饰文件不可用，仍穿原来的衣服。',4)
            return
        p.commit_cfg({'asset':name})
        p.dirty=True
    elif cmd in (186,187):
        if cmd==186:
            h.voice=not h.voice
            h.stop()
        else:h.motion=not h.motion
        if not h.save():p.say('家园设置未能写入，请检查家园文件。',5)
        p.dirty=True
    elif cmd==192:
        h.stop()
        p.dirty=True
    elif 188<=cmd<=191:
        stage=getattr(getattr(p,'face35',None),'stage',None)
        if stage:stage.stop(6)
        h.speak(p,cmd-188)

def room(panel,h,skin):
    import tkinter as tk
    from tkinter import ttk
    from PIL import ImageTk
    prev=getattr(panel,'room40',None)
    if prev and prev.winfo_exists():prev.destroy()
    win=panel.room40=tk.Toplevel(panel._root)
    win.title('千小姐　四季家园')
    win.resizable(False,False)
    win.configure(bg='#f5f1f9')
    cv=tk.Canvas(win,width=720,height=480,highlightthickness=0)
    cv.pack()
    def photo(img):return ImageTk.PhotoImage(img,master=win)
    win.bg=photo(Image.open(L.ASSET_DIR/'home40.png').resize((720,480),Image.Resampling.LANCZOS))
    cv.create_image(0,0,image=win.bg,anchor='nw')
    msg=tk.StringVar(win,value='点服饰试穿，点摆件放置或收起。拖动摆件可调整位置。')
    selection=[skin if skin in SKINS else SKINS[0]]
    def save():
        msg.set('布置与收藏已保存' if h.save() else '无法保存，请检查千小姐家园.json')
    def dress(i):
        selection[0]=SKINS[i]
        im=costume(L.ASSET_DIR,SKINS[i])
        im.thumbnail((217,385),Image.Resampling.LANCZOS)
        win.figure=photo(im)
        cv.delete('pet')
        cv.create_image(360,419,image=win.figure,anchor='s',tags='pet')
        cv.tag_raise('item')
        star.configure(text='★ 已收藏' if selection[0] in h.saved else '☆ 收藏')
        msg.set('正在试穿 · '+LABELS[i]+'　点击「穿到桌面」应用。')
    def collect():
        s=selection[0]
        if s in h.saved:h.saved.remove(s)
        else:h.saved.append(s)
        dress(SKINS.index(s))
        save()
    def wear():
        panel._out.put(('home40',181+SKINS.index(selection[0])))
        msg.set('已提交换装 · '+LABELS[SKINS.index(selection[0])])
    def draw():
        cv.delete('item')
        for key,(x,y) in h.items.items():
            tag=('item',key)
            def oval(a,b,c,d,color,x=x,y=y,tag=tag):cv.create_oval(x+a,y+b,x+c,y+d,fill=color,outline='#695678',tags=tag)
            def line(*xy,color='#6f5275',width=3,x=x,y=y,tag=tag):cv.create_line(*[v+(x if i%2==0 else y) for i,v in enumerate(xy)],fill=color,width=width,tags=tag)
            if key=='宫灯':
                line(0,-50,0,45,color='#b48250')
                oval(-26,-30,26,26,'#de8890')
                oval(-16,-30,16,26,'#ffca93')
                oval(-6,-30,6,26,'#ffedbe')
                for z in (-30,26):line(-13,z,13,z,width=6)
            elif key=='兰草':
                for a in (-31,-20,0,21,29):
                    line(0,9,a/2,-21,a,-38+abs(a)*.65,color='#557c76')
                    oval(a-5,-43+abs(a)*.65,a+5,-34+abs(a)*.65,'#efe2ff')
                oval(-20,0,20,35,'#9698ce')
                line(-13,2,13,2)
            elif key=='书卷':
                for i in range(3):
                    z=21-i*12
                    line(-33+i*3,z,29+i*3,z,width=13)
                    line(-28+i*3,z,28+i*3,z,color='#fff0d5',width=7)
                    line(12,z-6,12,z+6,color='#c88b6c')
            else:
                line(0,-5,0,43)
                oval(-29,-38,29,20,'#fff1e3')
                line(-20,11,4,-13,19,-19,width=2)
                for a,b in [(-11,0),(0,-12),(10,-16),(16,-23)]:oval(a-4,b-4,a+4,b+4,'#ebabb7')
    def toggle(k):
        if k in h.items:del h.items[k]
        else:h.items[k]=[104+THINGS.index(k)*150,359]
        draw()
        save()
    def reset():
        h.items=dict(DEFAULT)
        draw()
        save()
    drag=[]
    def start(_event):
        tags=cv.gettags('current')
        drag[:]=[k for k in THINGS if k in tags]
    def move(e):
        if drag:
            h.items[drag[0]]=[max(42,min(678,e.x)),max(55,min(425,e.y))]
            draw()
    cv.bind('<ButtonPress-1>',start)
    cv.bind('<B1-Motion>',move)
    cv.bind('<ButtonRelease-1>',lambda e:save() if drag else None)
    def row(title):
        box=ttk.Frame(win,padding=5)
        box.pack(fill='x')
        ttk.Label(box,text=title).pack(side='left',padx=6)
        return box
    def button(box,s,fn):
        b=ttk.Button(box,text=s,width=max(6,len(s)+2),command=fn)
        b.pack(side='left',padx=2)
        return b
    clothes=row('衣橱')
    for i,s in enumerate(LABELS):button(clothes,s,lambda i=i:dress(i))
    star=button(clothes,'☆ 收藏',collect)
    button(clothes,'穿到桌面',wear)
    things=row('布置')
    for k in THINGS:button(things,k,lambda k=k:toggle(k))
    button(things,'恢复默认',reset)
    button(things,'返回桌面',win.destroy)
    ttk.Label(win,textvariable=msg,padding=7).pack(fill='x')
    dress(SKINS.index(selection[0]))
    draw()
    return win
