"""Attach only to the local HDMI poster window over anonymous Chrome pipes."""
import fcntl, json, os, subprocess, sys, time
from pathlib import Path

home=Path(__file__).parent
script=(home/"library.js").read_text()
origin="http://127.0.0.1:20123/home/video/"
reader,send=os.pipe()
receive,writer=os.pipe()
pid=os.fork()
if not pid:
    r,w=(fcntl.fcntl(fd,fcntl.F_DUPFD_CLOEXEC,10) for fd in (reader,writer))
    os.dup2(r,3)
    os.dup2(w,4)
    os.execv(sys.argv[1],[sys.argv[1],"--remote-debugging-pipe",*sys.argv[2:]])
os.close(reader)
os.close(writer)
buf=bytearray()
seq=0
sessions={}

def call(method,session=None,**params):
    global seq
    seq+=1
    msg=dict(id=seq,method=method,params=params)
    if session:
        msg["sessionId"]=session
    data=json.dumps(msg).encode()+b"\0"
    while data:
        data=data[os.write(send,data):]
    while True:
        while 0 not in buf:
            chunk=os.read(receive,65536)
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        end=buf.index(0)
        event=json.loads(buf[:end])
        del buf[:end+1]
        if event.get("id")==seq:
            if session and "error" in event:
                for key,sid in list(sessions.items()):
                    if sid==session:
                        sessions.pop(key)
                        call("Target.detachFromTarget",sessionId=sid)
            return event.get("result",{})

def evaluate(session,code):
    return call("Runtime.evaluate",session,expression=code,returnByValue=True,silent=True).get("result",{}).get("value")

def update(session):
    item=evaluate(session,script)
    if (not isinstance(item,list) or len(item)!=4 or type(item[3])!=int or not 0<=item[3]<=604800
        or not all(isinstance(v,str) and len(v)<=4096 for v in item[:3])):
        return
    result=subprocess.run([sys.executable,"-I",str(home/"play_local.py")],
                      input=json.dumps(item).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    progress=json.loads(result.stdout or b"null")
    args=json.dumps([result.returncode==0,progress])
    evaluate(session,"if(location.href.startsWith('"+origin+"')) document.getElementById('living-room')?.finish(..."+args+")")

try:
    while True:
        time.sleep(.5)
        # Chrome reuses the first process for subsequent app windows.
        pages={t["targetId"] for t in call("Target.getTargets").get("targetInfos",[])
               if t["type"]=="page" and t["url"].startswith(origin)}
        for stale in sessions.keys()-pages:
            call("Target.detachFromTarget",sessionId=sessions.pop(stale))
        for target_id in pages:
            if target_id not in sessions:
                sid=call("Target.attachToTarget",targetId=target_id,flatten=True).get("sessionId")
                if not sid:
                    continue
                sessions[target_id]=sid
            update(sessions[target_id])
except (EOFError,BrokenPipeError):
    pass
finally:
    os.close(send)
    os.close(receive)
    os.waitpid(pid,0)
