"""Nonprivileged HDMI library client. Never search by a loose title."""
import array, json, os, re, socket, stat, sys
from pathlib import Path
import hashlib
import sqlite3
from contextlib import closing

def series_key(source):
    match=re.search(r"S\d+E\d+(?!\d)",source.name,re.I)
    if not match:
        return None
    prefix=source.name[:match.start()].casefold()
    folder=source.parent
    if re.fullmatch(r"(?:season[ ._-]*|s)\d+|第[零一二三四五六七八九十百0-9]+季",folder.name,re.I):
        folder=folder.parent
    return hashlib.sha256(os.fsencode(folder)+b"\0"+os.fsencode(prefix)).hexdigest()

def preferences(key,values=None):
    if not key:
        return None
    try:
        directory = Path(os.environ.get("ZL_DATA_DIR", Path(__file__).parent))
        with closing(sqlite3.connect(directory / "series-skip.sqlite",timeout=1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS skips(series TEXT PRIMARY KEY,head INTEGER,tail INTEGER)")
            if values is not None:
                db.execute("INSERT OR REPLACE INTO skips VALUES(?,?,?)",(key,*values))
            return db.execute("SELECT head,tail FROM skips WHERE series=?",(key,)).fetchone()
    except sqlite3.Error:
        return None

def locate(name, path):
    if not re.fullmatch(r"[^./][^/]*\.(mp4|mkv|mov|m4v|webm|avi|mts|ts|m2ts)",name,re.I):
        raise ValueError("Unsupported file")
    parts=Path(path).parts
    if not parts or ".." in parts or "://" in path:
        raise ValueError("Not local")
    import pwd
    account=pwd.getpwuid(os.getuid()).pw_name
    if not account.isdecimal():
        raise ValueError("Invalid storage")
    matches=set()
    for root in Path("/tmp/zfsv3").glob("*/"+account):
        if not re.fullmatch(r"(sata|nvme|usb)\d+",root.parent.name):
            continue
        if root.parent.name in parts or not any(re.fullmatch(r"(sata|nvme|usb)\d+",p) for p in parts):
            if account in parts:
                tail=parts[parts.index(account)+1:]
            elif root.parent.name in parts:
                tail=parts[parts.index(root.parent.name)+1:]
            else:
                tail=parts[1:] if parts[0]=="/" else parts
            source=root.joinpath(*tail)
            if source.name!=name:
                source=source/name
            if source.resolve()==source and source.is_file():
                matches.add(source)
    if len(matches)!=1:
        raise ValueError("No unique local match")
    return matches.pop()

def launch(source,title,resume=None):
    m=re.search(r"S\d+E(\d{1,5})(?!\d)",source.name,re.I)
    files={1:source}
    if m:
        pattern=re.compile(re.escape(source.name[:m.start(1)])+r"(\d{1,5})(?!\d)",re.I)
        season={}
        for p in source.parent.iterdir():
            hit=pattern.match(p.name)
            if hit and p.suffix.lower()==source.suffix.lower() and not p.is_symlink() and p.is_file() and os.access(p,os.R_OK):
                n=int(hit[1])
                if n in season or len(season)>=200:
                    break
                season[n]=p
        else:
            if season.get(int(m[1]))==source:
                files=season
    numbers=sorted(files)
    key=series_key(source) if len(numbers)>1 else None
    index=numbers.index(next(n for n,p in files.items() if p==source))
    fds=array.array("i")
    with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as conn:
        conn.settimeout(18)
        try:
            for n in numbers:
                fd=os.open(files[n],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                fds.append(fd)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Not a regular file")
            conn.connect("/run/hdmi-player.sock")
            request=[title[:80],index,numbers]
            if resume is not None:
                request.append(resume)
                if key:
                    request.append(preferences(key) or (None,None))
            data=json.dumps(request).encode()
            conn.sendmsg([data],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,fds)])
        finally:
            for fd in fds:
                os.close(fd)
        if conn.recv(16)!=b"OK":
            raise RuntimeError("Player unavailable")
        if resume is not None:
            conn.settimeout(None)
            progress=None
            try:
                while packet:=conn.recv(128):
                    message=json.loads(packet)
                    if isinstance(message,dict):
                        values=message.get("skip")
                        if isinstance(values,list) and len(values)==2 and all(
                                v is None or (type(v)==int and 0<=v<=180) for v in values):
                            preferences(key,values)
                        continue
                    episode,seconds=message
                    if episode in numbers and type(seconds)==int and 0<seconds<=604800:
                        progress=[files[episode].name,seconds]
            except ConnectionError:
                pass
            print(json.dumps(progress))

if __name__=="__main__":
    name,path,title,*resume=json.load(sys.stdin)
    launch(locate(name,path),title or name,*resume)
