"""v40.1 本机朗读、帮助入口和站姿关节。"""
import os, time, math, threading, subprocess, queue, tempfile, zipfile
from pathlib import Path
from xml.etree import ElementTree
from qianbooks import BOOKS
import launcher as L
DOCS=("千小姐开源版使用指南.docx","千小姐开源版技术说明.docx")
SCRIPT=r"""
$ErrorActionPreference='Stop'
$line=[Console]::In.ReadLine()
$text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line))
$v=New-Object -ComObject SAPI.SpVoice
$voices=$v.GetVoices('Language=804')
if($voices.Count -gt 0){$v.Voice=$voices.Item(0)}
$null=$v.Speak($text,17)
while(!$v.WaitUntilDone(45)){
 [Console]::WriteLine([int]$v.Status.VisemeId)
 if(!(Get-Process -Id PARENTID -ErrorAction SilentlyContinue)){break}
}
"""
class Reader:
    def __init__(self):
        self.proc=None
        self.values=queue.SimpleQueue()
        self.level=0
    def stop(self):
        proc=self.proc
        self.proc=None
        self.level=0
        if proc and proc.poll() is None:
            try:proc.terminate()
            except OSError as exc:L.log('系统朗读管道已关闭 '+type(exc).__name__)
    def start(self,text):
        import base64
        self.stop()
        if not text.strip():return
        exe=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        proc=self.proc=subprocess.Popen([str(exe),'-NoLogo','-NoProfile','-NonInteractive','-Command',SCRIPT.replace('PARENTID',str(os.getpid()))],
            creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        def monitor():
            try:
                proc.stdin.write(base64.b64encode(text.encode('utf8'))+b'\n')
                proc.stdin.close()
                for line in proc.stdout:
                    if line.strip().isdigit():self.values.put((proc,int(line)))
            except OSError as exc:L.log('系统朗读管道已关闭 '+type(exc).__name__)
            finally:
                proc.stdout.close()
                self.values.put((proc,-1 if proc.wait()==0 else -2))
        threading.Thread(target=monitor,daemon=True).start()
    def tick(self,p):
        while not self.values.empty():
            proc,n=self.values.get()
            if proc is not self.proc:continue
            self.level=0 if n<=0 or n==21 else 1 if n in (1,2,3,9,10,11) else .55
            p.dirty=True
            if n<0:
                self.proc=None
                if n==-2:p.say('本机语音不可用，请检查 Windows 语音包。',5)
def reply(p,text):
    h=p.home40
    if h.read and p.win.visible and p.cfg.get('life_mode')!='sleep' and getattr(p,'_rest_until',0)<=time.time():
        h.stop()
        try:h.reader.start(text)
        except OSError:p.say('无法启动 Windows 语音服务。',5)
def atomic(path,data,replace=True):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if replace:os.replace(tmp,path)
        else:os.rename(tmp,path)  # Windows 上目标已存在时拒绝覆盖
    finally:
        tmp.unlink(missing_ok=True)

def valid_doc(src):
    try:
        with zipfile.ZipFile(src) as z:
            if z.testzip() or '[Content_Types].xml' not in z.namelist():return False
            return ElementTree.fromstring(z.read('word/document.xml')).tag.endswith('}document')
    except (OSError,ValueError,KeyError,zipfile.BadZipFile,ElementTree.ParseError,RuntimeError):
        return False

def restore(folder,index):
    from io import BytesIO
    local=folder/DOCS[index]
    if local.exists() and valid_doc(local):return local
    data=BOOKS[index]
    if not valid_doc(BytesIO(data)):raise ValueError('内置手册校验失败')
    target=local
    for n in range(101):
        if n:target=local.with_name(local.stem+'-恢复副本'+str(n)+'.docx')
        if target.exists():
            if target.is_file() and target.read_bytes()==data:return target
            continue
        try:atomic(target,data,False)
        except FileExistsError:continue
        return target
    raise OSError('恢复副本过多')

def manual(p,index):
    try:
        path=restore(L.APP_DIR/'文档',index)
        os.startfile(str(path))
        if path.name!=DOCS[index]:p.say('保留了原件，已打开内置手册恢复副本。',6)
    except (OSError,ValueError) as exc:
        L.log('打开手册失败 '+type(exc).__name__)
        p.say('请检查程序的文档目录和 Word 文件关联。',5)

def update(h,p,now,dt):
    s=getattr(getattr(p,'face35',None),'stage',None)
    act=s._act(now) if s and p.cfg.get('live_face',True) else None
    t=now-getattr(s,'start',now)
    elapsed=now-getattr(h,'demo',-100)
    if 0<=elapsed<8:
        t=elapsed
        act=('read','breeze','breeze','laugh','rest')[int(elapsed/1.6)]
        p.dirty=True
    wave=math.sin(t*4)
    goals={'read':(.05,-.10,.08,.03),'tea':(-.04,.13,-.06,-.02),
        'laugh':(.09,.13,.03,.04),'rest':(-.10,-.03,.03,-.03),
        'sit':(.06,-.08,.06,.045),'lift':(-.055,.08,-.13,-.04),
        'fold':(.02,-.12,-.03,.025),'breeze':(.03,.115*wave,.055*wave,.016*wave)}
    target=goals.get(act,(0,0,0,0))
    for j,a in enumerate(target):
        x,v=h.joints[j]
        for _ in range(5):
            v+=((a-x)*92-v*17)*dt/5
            x+=v*dt/5
        h.joints[j]=[x,v]
    if any(abs(v)>.01 for x,v in h.joints):p.dirty=True

def rotate(u,v,cx,cy,a):
    co=math.cos(a)-1
    si=math.sin(a)
    return (u-cx)*co+(v-cy)*si,-(u-cx)*si+(v-cy)*co

