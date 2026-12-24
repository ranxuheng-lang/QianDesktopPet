"""v39 本机记忆与研读面板。"""
from datetime import datetime
from contextlib import closing
import sqlite3
import memorydb as db
import learn

def entries(folder,cfg):
    rows=[]
    if cfg.get('memory_db_enabled',True) and db.db_path(folder,cfg).exists():
        with closing(db._connect(folder,cfg)) as c:
            for ident,key,text,kind,ts,src in c.execute('select id,key,content,type,created_at,source from memories order by created_at desc,id desc'):
                label='已修订' if src=='edited' else '对话'
                when=datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M') if ts else ''
                rows.append((label,when+' · '+('事实' if kind=='fact' else '事件'),text,(ident,key,text)))
    section='研读笔记'
    for line in learn.read_note(folder,cfg).splitlines():
        line=line.strip()
        if line.startswith('## '):
            section=line[3:]
        elif line:
            rows.append(('笔记',section,line.removeprefix('- '),None))
    return rows

def change(folder,cfg,target,value):
    if not cfg.get('memory_db_enabled',True) or not target:
        raise ValueError('当前无法编辑记忆。')
    ident,key,old=target
    if value is not None:
        value=' '.join(value.split())
        if not 1<=len(value)<=160:
            raise ValueError('请输入 1 至 160 字，内容不会自动截断。')
    with closing(db._connect(folder,cfg)) as c,c:
        c.execute('begin immediate')
        if not c.execute('select 1 from memories where id=? and key=? and content=?',target).fetchone():
            raise ValueError('记录已变化，请刷新后重试。')
        if value is None:
            c.execute('insert or ignore into excluded(key) values(?)',(key,))
            c.execute('delete from memories where id=?',(ident,))
        else:
            c.execute("update memories set content=?,type=?,source='edited',strength=1 where id=?",
                      (value,'fact' if db.classify(value) else 'event',ident))

def match(rows,kind,q):
    words=q.casefold().split()
    return [r for r in rows if (kind=='全部' or r[0]==kind) and
            all(w in ' '.join(r[:3]).casefold() for w in words)]

def show(panel,folder,cfg):
    import tkinter as tk
    from tkinter import ttk,messagebox,simpledialog
    prev=getattr(panel,'book39',None)
    if prev and prev.winfo_exists():
        prev.destroy()
    win=panel.book39=tk.Toplevel(panel._root)
    win.title('千小姐　记忆与研读')
    win.geometry('%dx%d'%(min(870,win.winfo_screenwidth()-40),min(660,win.winfo_screenheight()-80)))
    win.minsize(580,420)
    win.columnconfigure(0,weight=1)
    win.rowconfigure(1,weight=1)
    top=ttk.Frame(win,padding=(16,12))
    top.grid(row=0,column=0,sticky='ew')
    ttk.Label(top,text='记忆与研读',font=('Microsoft YaHei UI',15,'bold'),foreground='#42366d').pack(side='left')
    note=tk.StringVar(win)
    ttk.Label(top,textvariable=note).pack(side='right')
    tabs=ttk.Notebook(win)
    tabs.grid(row=1,column=0,sticky='nsew',padx=14,pady=(0,14))
    search=ttk.Frame(tabs,padding=10)
    study=ttk.Frame(tabs,padding=10)
    tabs.add(search,text='  记忆与知识检索  ')
    tabs.add(study,text='  教材进度  ')
    def button(parent,text,fn):
        b=ttk.Button(parent,text=text,command=fn)
        b.pack(side='left',padx=3)
        return b
    def grid(parent,columns):
        box=ttk.Frame(parent)
        box.pack(fill='both',expand=True,pady=8)
        view=ttk.Treeview(box,columns=list(range(len(columns))),show='headings',selectmode='browse',height=5)
        for j,(label,width) in enumerate(columns):
            view.heading(j,text=label,anchor='w')
            view.column(j,width=width,minwidth=50,stretch=j==len(columns)-1)
        bar=ttk.Scrollbar(box,command=view.yview)
        view.configure(yscrollcommand=bar.set)
        bar.pack(side='right',fill='y')
        view.pack(fill='both',expand=True)
        return view
    tools=ttk.Frame(search)
    tools.pack(fill='x')
    kind=ttk.Combobox(tools,state='readonly',width=8,values=['全部','对话','已修订','笔记'])
    kind.current(0)
    kind.pack(side='left')
    query=ttk.Entry(tools)
    query.pack(side='left',fill='x',expand=True,padx=6)
    button(tools,'搜索',lambda:filter_rows())
    button(tools,'刷新',lambda:refresh())
    ttk.Label(search,text='可用空格组合关键词。修订和删除只影响记忆库，原始对话、摘要和研读笔记保留。',wraplength=550).pack(anchor='w',pady=5)
    footer=ttk.Frame(search)
    footer.pack(side='bottom',fill='x')
    detail=tk.Text(search,height=5,wrap='word',relief='flat',padx=8,pady=5,background='#f2f2fa')
    detail.pack(side='bottom',fill='x',pady=6)
    tree=grid(search,[('来源',82),('时间或教材',202),('内容',248)])
    rows=[]
    visible=[]
    def selected():
        sel=tree.selection()
        return visible[int(sel[0])] if sel else None
    def display(_event=None):
        r=selected()
        for b in (edit,delete):
            b.configure(state='normal' if r and r[3] else 'disabled')
        detail.configure(state='normal')
        detail.delete('1.0','end')
        detail.insert('end',r[1]+'\n'+r[2] if r else '没有匹配内容。试试缩短关键词或切换来源。')
        detail.configure(state='disabled')
    def filter_rows(_event=None):
        visible[:]=match(rows,kind.get(),query.get())
        tree.delete(*tree.get_children())
        for i,r in enumerate(visible):
            tree.insert('','end',iid=str(i),values=r[:3])
        if visible:tree.selection_set('0')
        info.configure(text='%d 条结果'%len(visible))
        display()
    def modify(remove):
        row=selected()
        if not row or not row[3]:return
        if remove:
            if not messagebox.askyesno('删除这条记忆','只删除记忆库条目。原对话及摘要仍可能引用原文。继续吗？',parent=win,default='no'):return
            value=None
        else:
            value=simpledialog.askstring('修订记忆','输入新内容（最多 160 字）。仅修改记忆库。',initialvalue=row[2],parent=win)
            if value is None or value==row[2]:return
        try:
            change(folder,cfg,row[3],value)
        except ValueError as exc:
            messagebox.showwarning('未保存',str(exc),parent=win)
        except (OSError,sqlite3.Error):
            messagebox.showerror('未保存','记忆库不可写或正在使用，请稍后重试。',parent=win)
        refresh()
    edit=button(footer,'修订所选',lambda:modify(False))
    delete=button(footer,'删除所选',lambda:modify(True))
    info=ttk.Label(footer)
    info.pack(side='right')
    tree.bind('<<TreeviewSelect>>',display)
    query.bind('<Return>',filter_rows)
    kind.bind('<<ComboboxSelected>>',filter_rows)
    ttk.Label(study,text='未开始的段数按文件大小估算。继续研读沿用原有确认设置和模型，处理待研读队列。',wraplength=550).pack(anchor='w')
    bar=ttk.Progressbar(study,maximum=100)
    bar.pack(fill='x',pady=8)
    actions=ttk.Frame(study)
    actions.pack(side='bottom',fill='x')
    docs=grid(study,[('已处理 / 总段',130),('进度',82),('教材',290)])
    def inspect():
        if docs.selection():
            kind.set('笔记')
            query.delete(0,'end')
            query.insert(0,docs.item(docs.selection()[0],'values')[2])
            tabs.select(search)
            filter_rows()
    button(actions,'查所选笔记',inspect)
    button(actions,'刷新进度',lambda:refresh())
    button(actions,'打开笔记',lambda:panel._out.put(('book39',79)))
    def resume():
        win.destroy()
        panel._out.put(('book39',78))
    button(actions,'继续研读队列',resume)
    def refresh():
        try:
            rows[:]=entries(folder,cfg)
            filter_rows()
            p=learn.doc_progress(folder,cfg)
            docs.delete(*docs.get_children())
            for r in p['docs']:
                docs.insert('','end',values=('%d / %d'%(r['done'],r['total']),'%d%%'%(100*min(r['done'],r['total'])//max(1,r['total'])),r['name']))
            bar.configure(value=100*p['done']/max(1,p['total']))
            note.set(('记忆库已关闭　' if not cfg.get('memory_db_enabled',True) else '')+'已处理 %d / %d 段　待研读 %d 份'%(p['done'],p['total'],p['pending_docs']))
        except Exception:
            note.set('读取失败，请检查文件后刷新')
    refresh()
    win.lift()
    query.focus_set()
    return win
