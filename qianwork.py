"""v38 智慧陪伴。工作清单只在本机更新。"""
import json
import os
import time
from pathlib import Path

# Stable keys are used on disk. Keep step order stable within format 1.
PLANS={
'general':('通用任务',(
 ('确定要交付的结果','写下完成条件，例如交付一份能打开的图纸和对应源文件。'),
 ('整理输入和约束','核对资料版本，标出还缺少的输入。'),
 ('完成第一版','先做出可检查的版本，记录待确认之处。'),
 ('按完成条件复核','逐项对照最初的要求，补齐遗漏。'),
 ('归档并交付','打开交付副本检查内容，确认文件名和版本。'))),
'sw':('SOLIDWORKS',(
 ('核对单位与配置','确认文档单位、当前配置和设计基准，避免改错配置。'),
 ('检查草图约束','观察未定义几何，区分设计自由度与漏标尺寸。'),
 ('重建并检查特征','从特征树最早的报错查起，检查丢失的参考。'),
 ('复核装配与配合','检查配合冲突和干涉。单件可改查关键尺寸与质量属性。'),
 ('复查工程图与导出件','核对视图引用的配置和比例，重新打开导出件确认。'))),
'cad':('AutoCAD',(
 ('核对单位与外部参照','先量一条已知长度，再检查外部参照是否缺失。'),
 ('整理图层与线型','检查对象所在图层，确认线宽和线型是否按图层继承。'),
 ('复核几何与标注','核对尺寸关联和标注精度，留意被文字覆盖的尺寸值。'),
 ('检查布局与视口','确认图幅、视口比例和锁定状态，检查注释大小。'),
 ('预览打印结果','查看打印样式、线宽和边界，打开导出的 PDF 检查裁切。'))),
'eda':('嘉立创 EDA',(
 ('检查原理图与网络','核对电源网络名和未连接引脚，逐条复核电气规则检查结果。'),
 ('核对引脚与封装','对照器件资料检查焊盘编号、引脚映射和极性。'),
 ('检查板框和布局','检查板框闭合、安装孔位置以及连接器朝向。'),
 ('复核布线与规则','按项目要求检查网络连接、间距与设计规则检查结果。'),
 ('检查生产文件','用独立查看器复核各层与钻孔，核对物料表和位号。'))),
'code':('代码开发',(
 ('明确复现条件','记录最小输入、实际结果和预期结果。'),
 ('定位相关模块','沿输入到输出查找差异，先写一个能复现问题的测试。'),
 ('实现并自查','检查改动范围，确认失败路径仍能保留原有数据。'),
 ('执行回归测试','覆盖正常输入、空输入和边界情况，核对旧功能。'),
 ('整理交付记录','检查变更清单，写明验证环境、已知限制和回退步骤。'))),
'doc':('文档编写',(
 ('明确读者和目标','先写出读者看完后应能完成的操作。'),
 ('整理章节结构','按操作顺序组织标题，检查层级是否连续。'),
 ('核对正文细节','逐一核实数字、单位、菜单名称和交叉引用。'),
 ('检查目录与版式','更新目录，检查分页、题注和跨页表头。'),
 ('复查发布文件','重新打开最终文件，核对封面版本、修订记录和末页。'))),
'sheet':('表格分析',(
 ('确认数据范围','检查日期区间、计量单位和每行代表的对象。'),
 ('排查缺失与重复','按关键列筛查重复，区分空白、零值和未知值。'),
 ('核验公式引用','抽查首尾行公式，核对绝对引用和汇总范围。'),
 ('交叉核对汇总','用另一种汇总方式复算合计，检查筛选条件。'),
 ('检查导出结果','核对有效位数、日期格式、隐藏列和打印区域。')))}
OPTIONS=[(k,v[0]) for k,v in PLANS.items()]
APPS={'sldworks.exe':'sw','acad.exe':'cad','acadlt.exe':'cad',
      'lceda.exe':'eda','lceda-pro.exe':'eda','easyeda.exe':'eda','easyeda-pro.exe':'eda',
      'code.exe':'code','devenv.exe':'code','pycharm64.exe':'code','cursor.exe':'code',
      'winword.exe':'doc','wps.exe':'doc','excel.exe':'sheet','et.exe':'sheet'}

class Work:
    def __init__(self,folder):
        self.path=Path(folder)/'千小姐任务.json'
        self.rows={}
        self.error=''
        self.clear()
        if self.path.exists():
            try:
                data=json.loads(self.path.read_text('utf-8-sig'))
                if data['version']!=1 or not isinstance(data['rows'],dict):
                    raise ValueError
                for k,row in data['rows'].items():
                    if k not in PLANS or not isinstance(row['name'],str) or len(row['name'])>40:
                        raise ValueError
                    if type(row['mask']) is not int or not 0<=row['mask']<32:
                        raise ValueError
                self.rows=data['rows']
            except (ValueError,KeyError,TypeError,OSError,RecursionError):
                self.error='任务文件无法读取，已保护原文件。请备份并移走后重启。'

    def clear(self):
        self.detected=self.candidate=''
        self.last=self.next=0

    def sample(self,enabled,reader,now):
        if not enabled:
            self.clear()
            return
        if now<self.next:
            return
        if now-self.last>=90:
            self.detected=''
        if now-self.next>6:
            self.candidate=''
        self.next=now+3
        try:
            scene=APPS.get(reader()['app'].lower(),'')
        except Exception:
            scene=''
        if scene and scene==self.candidate:
            self.detected=scene
            self.last=now
        self.candidate=scene

    def state(self,cfg):
        key=cfg.get('work_scene','general')
        if key not in PLANS:
            key='general'
        row=self.rows.get(key,{})
        return key,row.get('mask',0),row.get('name','')

    def update(self,key,action,value):
        if self.error or key not in PLANS:
            return False
        _,mask,name=self.state({'work_scene':key})
        if action=='mark':
            i,checked=value
            if i not in range(5) or type(checked)!=bool:
                return False
            mask=(mask | (1<<i)) if checked else (mask & ~(1<<i))
        elif action=='name' and isinstance(value,str) and len(value.strip())<=40:
            name=value.strip()
        elif action=='reset':
            mask,name=0,''
        else:
            return False
        rows=self.rows.copy()
        if name or mask:
            rows[key]=dict(name=name,mask=mask)
        else:
            rows.pop(key,None)
        tmp=self.path.with_suffix('.json.tmp')
        try:
            tmp.write_text(json.dumps(dict(version=1,rows=rows),ensure_ascii=False),encoding='utf8')
            os.replace(tmp,self.path)
        except OSError:
            return False
        self.rows=rows
        return True

    def snapshot(self,cfg):
        key,mask,name=self.state(cfg)
        rec=self.detected if cfg.get('work_detect') else ''
        info='已关闭，可手动选场景。' if not cfg.get('work_detect') else (
            '近期识别到 '+PLANS[rec][0] if rec else '等待识别，可手动选场景。')
        return {'@work_card':(key,mask,name,self.error,rec,info)}

def tick(p):
    w=getattr(p,'work38',None)
    if w:
        import senses
        w.sample(p.cfg.get('work_detect',False),senses.foreground,time.monotonic())

def status(key,mask):
    return '%s · %d/5'%(PLANS[key][0],mask.bit_count())

def hint(key,mask):
    for i,(step,detail) in enumerate(PLANS[key][1]):
        if not mask & (1<<i):
            return '第%d步　%s\n%s'%(i+1,step,detail)
    return '五项已完成。开始下一项任务前，可在工作页重置这份清单。'

def menu(p):
    w=getattr(p,'work38',None)
    if not w:
        return ('group','智慧陪伴',[(160,'任务面板…')])
    key,mask,_=w.state(p.cfg)
    items=[(160,'任务面板…'),(161,'下一步建议')]
    if not w.error:
        if mask<31:
            idx=next(i for i in range(5) if not mask & (1<<i))
            items.append((162,'完成 · '+PLANS[key][1][idx][0]))
        if p.cfg.get('work_detect') and w.detected and w.detected!=key:
            items.append((163,'切换到 '+PLANS[w.detected][0]))
    return ('group','智慧陪伴 · '+status(key,mask),items)

def perform(p,cmd):
    w=p.work38
    key,mask,_=w.state(p.cfg)
    if cmd==160:
        panel=p.open_panel()
        if panel:
            panel.show_work()
        return
    if cmd==163 and p.cfg.get('work_detect') and w.detected:
        p.commit_cfg({'work_scene':w.detected})
    elif cmd==162 and mask<31:
        idx=next(i for i in range(5) if not mask & (1<<i))
        if not w.update(key,'mark',(idx,True)):
            p.say(w.error or '任务进度未保存，请检查目录写入权限。',6)
            return
    key,mask,_=w.state(p.cfg)
    p.say(w.error or (status(key,mask)+'\n'+hint(key,mask)),9)

def build_card(ctl,submit,put,px):
    import tkinter as tk
    from tkinter import ttk,messagebox,simpledialog
    state={}
    box=ttk.Frame(ctl)
    box.pack(anchor='w')
    def label(color):
        lab=ttk.Label(box,foreground=color,justify='left',wraplength=px(358))
        lab.pack(anchor='w',pady=px(2))
        return lab
    rec=label('#536477')
    use=ttk.Button(box,text='采用推荐场景',command=lambda:put('work_scene',state['rec']))
    use.pack(anchor='w')
    title=label('#433983')
    progress=ttk.Progressbar(box,maximum=5,length=px(344))
    progress.pack(anchor='w',pady=px(5))
    marks=[]
    for i in range(5):
        var=tk.BooleanVar(master=ctl)
        cb=ttk.Checkbutton(box,variable=var,command=lambda j=i,v=var:submit(('work',state['key'],'mark',(j,v.get()))))
        cb.pack(anchor='w',pady=px(2))
        marks.append((var,cb))
    detail=label('#206749')
    row=ttk.Frame(box)
    row.pack(anchor='w',pady=px(4))
    def name():
        k=state['key']
        s=simpledialog.askstring('任务名称','仅保存在本机，最多 40 字。留空可清除名称。',initialvalue=state['name'],parent=ctl)
        if s is not None:
            if len(s.strip())>40:
                messagebox.showwarning('任务名称','名称最多 40 字。',parent=ctl)
            else:
                submit(('work',k,'name',s.strip()))
    def reset():
        k=state['key']
        if messagebox.askyesno('重置任务','清除「%s」的名称和勾选记录？其他场景不变。'%PLANS[k][0],parent=ctl,default='no'):
            submit(('work',k,'reset',None))
    edit=ttk.Button(row,text='任务名称…',command=name)
    edit.pack(side='left')
    clear=ttk.Button(row,text='重置本场景…',command=reset)
    clear.pack(side='left',padx=px(6))
    def apply(value):
        if not value:
            return
        k,m,n,error,r,info=value
        state.update(key=k,name=n,rec=r)
        rec.configure(text=info)
        use.configure(state='normal' if r and r!=k else 'disabled')
        title.configure(text=status(k,m)+('　'+n if n else ''))
        progress.configure(value=m.bit_count())
        for i,(v,cb) in enumerate(marks):
            v.set(bool(m & (1<<i)))
            cb.configure(text=PLANS[k][1][i][0],state='disabled' if error else 'normal')
        for btn in (edit,clear):
            btn.configure(state='disabled' if error else 'normal')
        detail.configure(text=error or hint(k,m),foreground='#932828' if error else '#206749')
    return apply
