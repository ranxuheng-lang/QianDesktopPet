"""千小姐 v37 自主生活。Use local wall clock for the schedule, monotonic time for pauses."""
from datetime import datetime, timedelta, date
import json
import os
import random
import re
from pathlib import Path
from functools import lru_cache

PLAN='07:00 09:00 11:30 13:00 14:00 17:30 19:00 21:00 23:00'
NAMES=('晨起梳洗','晨读','午间茶歇','午睡','午后研习','傍晚散心','闲趣','晚间手记','夜眠')
LABELS=('晨起','晨读','茶歇','午睡','研习','散心','闲趣','手记','夜眠')
HOBBIES={'book':'读书','tea':'品茶','fan':'赏扇'}
TITLES={'read':'读书','sit':'坐读','tea':'品茶','breeze':'扇风','fold':'赏扇','laugh':'掩扇','rest':'小憩'}
KINDS={'read':'book','sit':'book','tea':'tea','breeze':'fan','fold':'fan','laugh':'fan'}
POOLS=(
 ('tea','tea','breeze','fold'),('read','read','read','tea'),('tea','tea','breeze'),
 ('rest',),('read','read','tea','fold'),('breeze','breeze','tea','fold'),
 ('breeze','laugh','fold','tea','read'),('read','read','fold','tea'),('rest',))
IDLE_LINES=(
 ('茶刚泡好。今天想从哪件小事开始？','晨光正好，我把折扇也拿出来晒一晒。'),
 ('我翻几页书，你忙你的。','遇见喜欢的句子，我总舍不得翻页。'),
 ('茶凉到刚好入口，要不要也歇一会儿？','午间这盏茶，慢慢喝才好。'),
 (),('给书页夹一枚签，待会儿接着看。','这一段值得多看一遍。'),
 ('折扇一开，晚风就来了。','忙了一天，咱们松一松肩膀吧。'),
 ('今晚想猜拳，还是猜猜我的心情？','我把扇子藏在身后，你猜是哪只手？'),
 ('今天有什么想记住的小事吗？','留一页空白给明天吧。'),())
JOINT={
 'book':('这一页我们一起读。你喜欢先看开头，还是先翻结尾？','我来夹书签，下次从这里接着看。','这页有句话值得慢慢读。'),
 'tea':('第一盏给你，先闻闻茶香。','茶汤正好，陪我坐一会儿吧。','今天这一壶，回甘比刚才更久。'),
 'fan':('扇开一半，刚好藏住一个笑。','你瞧，扇面上的云也跟着动了。','送你一缕清风，吹走今天的倦意。')}
def clock(m):
    return '%02d:%02d'%((m//60)%24,m%60)

@lru_cache(maxsize=32)
def parse(raw):
    words=raw.replace('：',':').split()
    if len(words)!=9 or not all(re.fullmatch(r'(?:[01]?\d|2[0-3]):[0-5]\d',w) for w in words):
        raise ValueError('请填满九个时间，格式为 07:00。')
    values=[int(w.split(':')[0])*60+int(w.split(':')[1]) for w in words]
    if values[-1]<values[0]:
        values[-1]+=1440
    gaps=[b-a for a,b in zip(values,values[1:]+[values[0]+1440])]
    if min(gaps)<5:
        raise ValueError('从晨起开始依次填写，至少间隔 5 分钟。夜眠可跨午夜。')
    if gaps[-1]<120:
        raise ValueError('请为夜眠留出至少两小时，避免周末延后与周一晨起重叠。')
    return tuple(values)

def plan(cfg):
    try:
        return parse(str(cfg.get('daily_plan',PLAN)))
    except ValueError:
        return parse(PLAN)

def locate(cfg,stamp):
    """Plan each date from wake to next wake. Sunday bedtime may be Monday."""
    times=plan(cfg)
    try:
        late=max(0,min(90,int(cfg.get('daily_weekend',0))))
    except (ValueError,TypeError):
        late=0
    events=[]
    for i in (-2,-1,0,1):
        day=stamp.date()+timedelta(days=i)
        base=datetime.combine(day,datetime.min.time())+timedelta(minutes=late if day.weekday()>=5 else 0)
        events.extend((base+timedelta(minutes=m),k) for k,m in enumerate(times))
    future=next(i for i,e in enumerate(events) if e[0]>stamp)
    return events[future-1],events[future]

class Day:
    def __init__(self,cfg,folder,now=None):
        self.path=Path(folder)/'千小姐生活.json'
        self.days={}
        self.fault=''
        self.min_key=None
        self.awake_until=None
        self.pending=None
        self.last_line=''
        self.last_slot=None
        self.enabled=False
        self.logging=False
        self.current=''
        try:
            data=json.loads(self.path.read_text(encoding='utf-8-sig'))
            for day,row in data.items():
                if len(day)!=10 or date.fromisoformat(day).isoformat()!=day:
                    continue
                self.days[day]={k:max(0,min(int(v),9999)) for k,v in row.items() if k in HOBBIES or k in TITLES}
        except FileNotFoundError:
            pass
        except Exception:
            self.days={}
            self.fault='生活记录无法读取，已暂停写入'
        self.refresh(cfg,now)
    def refresh(self,cfg,now=None):
        now=now or datetime.now()
        key=(now.replace(second=0,microsecond=0),cfg.get('daily_plan'),cfg.get('daily_weekend'),
             cfg.get('daily_enabled',True),cfg.get('daily_history',True),cfg.get('daily_interest','auto'))
        if key==self.min_key:
            return False
        self.min_key=key
        self.today=now.date().isoformat()
        self.enabled=bool(cfg.get('daily_enabled',True))
        self.logging=bool(cfg.get('daily_history',True)) and not self.fault
        self.pref=str(cfg.get('daily_interest','auto'))
        (self.begin,self.slot),(self.next,self.after)=locate(cfg,now)
        if not self.enabled or self.awake_until!=self.next:
            self.awake_until=None
        cutoff=(now.date()-timedelta(days=6)).isoformat()
        earlier=len(self.days)
        self.days={d:r for d,r in self.days.items() if cutoff<=d<=self.today}
        if earlier!=len(self.days) and self.logging and self.enabled:
            self.save()
        changed=self.last_slot!=(self.begin,self.enabled)
        self.last_slot=(self.begin,self.enabled)
        if changed:
            self.pending=None
            self.current=''
        return changed
    def save(self):
        if not self.logging or self.fault:
            return
        try:
            tmp=self.path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(self.days,ensure_ascii=False,indent=1),encoding='utf-8')
            os.replace(tmp,self.path)
        except OSError:
            self.fault='生活记录保存失败，未影响原有存档'
            self.logging=False
    @property
    def resting(self):
        return self.enabled and self.slot in (3,8) and not self.awake_until
    def favorite(self):
        if self.pref in HOBBIES:
            return self.pref
        if self.logging:
            scores={k:sum(row.get(k,0) for row in self.days.values()) for k in HOBBIES}
            top=max(scores.values())
            if top and list(scores.values()).count(top)==1:
                return max(scores,key=scores.get)
        return ''
    def pick(self,desk,edge,last):
        pool=['read','tea','fold'] if self.awake_until else list(POOLS[self.slot])
        if edge and 'read' in pool:
            pool+=['sit','sit']
        if desk:
            pool=[p for p in pool if p in ('read','sit','tea')] or ['read','tea']
        fav=self.favorite()
        if fav:
            pool += [k for k in pool if KINDS.get(k)==fav]*2
        return random.choice([a for a in pool if a!=last] or pool)
    def add(self,key):
        if not self.enabled or not self.logging or self.fault:
            return
        row=self.days.setdefault(self.today,{})
        row[key]=min(9999,row.get(key,0)+1)
        self.save()
    def observe(self,body,is_auto,stamp):
        """Count once after three uninterrupted seconds; ignore menu previews."""
        self.current=body or ''
        if not self.enabled or not self.logging or not is_auto or body not in TITLES:
            self.pending=None
            return
        if not self.pending or self.pending[0]!=body:
            self.pending=(body,stamp)
        elif stamp-self.pending[1]>=3:
            self.add(body)
            self.pending=(body,float('inf'))
    def summary(self):
        if self.fault:
            return self.fault
        if not self.logging:
            return '记录已关闭，已有记录不参与偏好判断'
        row=self.days.get(self.today,{})
        def total(k):
            return row.get(k,0)+sum(row.get(a,0) for a in KINDS if KINDS[a]==k)
        return '　'.join('%s %d 次'%(title,total(k)) for k,title in HOBBIES.items())
    def status(self):
        if not self.enabled:
            return '作息已关闭，沿用原有场景'
        now=NAMES[self.slot] if not self.awake_until else '临时醒着'
        act=(' · '+TITLES[self.current]) if self.current in TITLES else ''
        return '%s%s　下段 %s %s'%(now,act,self.next.strftime('%H:%M'),NAMES[self.after])
    def interest(self):
        name=HOBBIES.get(self.favorite(),'随时段变化')
        return ('指定 · ' if self.pref in HOBBIES else '近七天 · ')+name
    def diary(self):
        if not self.logging:
            return self.summary()
        notes=[]
        for d,row in sorted(self.days.items(),reverse=True):
            count=sum(row.get(k,0) for k in TITLES)
            joint='、'.join('%s×%d'%(label,row[k]) for k,label in HOBBIES.items() if row.get(k))
            notes.append('%s　自主 %d 次　%s'%(d[5:],count,'一起'+joint if joint else '暂无共同活动'))
        return '\n'.join(notes) or '今天还是空白。一起读书、品茶或赏扇，就会记下一笔。'

def active(p):
    d=getattr(p,'routine',None)
    return d if d and d.enabled else None

def asleep(p):
    d=active(p)
    return bool(d and d.resting)

def tick(p):
    d=getattr(p,'routine',None)
    if d and d.refresh(p.cfg):
        stage=getattr(getattr(p,'face35',None),'stage',None)
        if stage and stage.is_auto:
            stage.stop(12)
        p.dirty=True

def line(p):
    d=active(p)
    if not d or d.resting or getattr(p,'_persona',None) or not p.cfg.get('character_cues',True):
        return ''
    choices=[s for s in IDLE_LINES[d.slot] if s!=d.last_line]
    if not choices or random.random()>.6:
        return ''
    d.last_line=random.choice(choices)
    return d.last_line

def menu(p):
    d=getattr(p,'routine',None)
    if not d:
        return ('group','今日生活',[(150,'作息与手记…')])
    first=NAMES[d.slot] if d.enabled and not d.awake_until else '临时醒着' if d.enabled else '已暂停'
    items=[(150,'作息与手记…'),(151,'现在做什么？'),('sep',),
           (152,'一起读书'),(153,'一起品茶'),(154,'一起赏扇'),('sep',),
           (155,'按作息生活',d.enabled)]
    if d.enabled and d.slot in (3,8) and p.cfg.get('life_mode')!='sleep':
        items.append((156,'叫醒至下一时段' if d.resting else '继续休息'))
    return ('group','今日生活 · '+first,items)

def perform(p,cmd):
    import qianstage
    if cmd==150:
        panel=p.open_panel()
        if panel:
            panel.show_daily()
        return
    tick(p)
    d=p.routine
    if cmd==151:
        p.say(d.status()+'。'+(d.interest() if d.enabled else ''),8)
    elif cmd==155:
        p.commit_cfg({'daily_enabled':not d.enabled})
        tick(p)
        p.say(d.status(),6)
    elif cmd==156:
        if p.cfg.get('life_mode')=='sleep':
            p.say('当前是手动睡眠，切换到陪伴场景就能叫醒我。',6)
            return
        d.awake_until=None if d.awake_until else d.next
        p.say('我再歇会儿。' if d.resting else '醒啦，陪你到下个时段。',5)
        p.dirty=True
    elif 152<=cmd<=154:
        k=('book','tea','fan')[cmd-152]
        action=('read','tea','breeze')[cmd-152]
        stage=qianstage.stage_of(p)
        if stage:
            qianstage.react(p,action if stage.full else (11,1,10)[cmd-152],10)
        if d.enabled:
            d.add(k)
        if cmd in (152,153) and getattr(p,'home40',None) and p.home40.voice:
            p.home40.speak(p,cmd-151)
        else:
            p.say(random.choice(JOINT[k]),7)

def build_editor(frame,put):
    import tkinter as tk
    from tkinter import ttk
    wrap=ttk.Frame(frame)
    wrap.pack(fill='x')
    fields=[]
    state={'seen':None,'dirty':False}
    note=ttk.Label(wrap,text='使用 24 小时制，改好后点击保存。',foreground='#514774')
    def change(*_trace):
        state['dirty']=True
        note.configure(text='有未保存的时间。',foreground='#80582c')
    for i,label in enumerate(LABELS):
        y,x=divmod(i,3)
        var=tk.StringVar(master=wrap)
        fields.append(var)
        var.trace_add('write',change)
        ttk.Label(wrap,text=label).grid(row=y,column=2*x,padx=(10,3),pady=4)
        box=ttk.Entry(wrap,textvariable=var,width=7,justify='center')
        box.grid(row=y,column=2*x+1,padx=(0,4),pady=4)
    def fill(raw):
        for var,m in zip(fields,plan({'daily_plan':raw})):
            var.set(clock(m))
    def apply(raw):
        if raw and raw!=state['seen'] and not state['dirty']:
            fill(raw)
            state.update(seen=raw,dirty=False)
            note.configure(text='24 小时制，夜眠可跨午夜。',foreground='#514774')
    def confirm():
        try:
            vals=parse(' '.join(var.get().strip() for var in fields))
        except ValueError as exc:
            note.configure(text=str(exc),foreground='#a33242')
            return
        raw=' '.join(map(clock,vals))
        fill(raw)
        state.update(seen=raw,dirty=False)
        put('daily_plan',raw)
        note.configure(text='时间表已提交。',foreground='#206749')
    def cancel():
        fill(state['seen'] or PLAN)
        state['dirty']=False
        note.configure(text='已撤销未保存的改动。',foreground='#514774')
    row=ttk.Frame(wrap)
    row.grid(row=3,column=0,columnspan=6,pady=5)
    for text,fn in [('填入默认',lambda:fill(PLAN)),('撤销编辑',cancel),('保存时间表',confirm)]:
        ttk.Button(row,text=text,command=fn).pack(side='left',padx=3)
    note.grid(row=4,column=0,columnspan=6,pady=2)
    apply(PLAN)
    return apply

