"""HDMI player. Accept an already-open local media descriptor, never a URL."""
import ctypes as c
import os
import sys
import time
import subprocess
import threading
import json
import re

def chapter_ranges(chapters):
    ranges = {}
    for ch in chapters:
        name = re.sub(r"\s+", "", ch.get("tags", {}).get("title", "")).lower()
        if name in ("op", "opening", "intro", "openingcredits", "片头", "片头曲", "片頭", "片頭曲"):
            kind = "head"
        elif name in ("ed", "ending", "outro", "credits", "endcredits", "片尾", "片尾曲", "字幕表"):
            kind = "tail"
        else:
            continue
        start, end = (round(float(ch[k])*1000) for k in ("start_time", "end_time"))
        if 0 <= start < end and 1000 <= end-start <= 600000:
            ranges.setdefault(kind, (start, end))
    return ranges

def skip_target(kind, seconds, markers, t, total):
    if seconds == 0 or not 0 < t < total:
        return None
    if seconds is None:
        if kind not in markers:
            return None
        start, end = markers[kind]
    else:
        length = seconds*1000
        start, end = (0, length) if kind == "head" else (total-length, total)
    if end-start > total/3 or end > total+1000:
        return None
    if (kind == "head" and start >= total/2) or (kind == "tail" and start < total/2):
        return None
    if start <= t < end:
        return min(total, end)
    return None

def guard_memory():
    # Stop this trial before a runaway decoder puts pressure on NAS services.
    page=os.sysconf("SC_PAGE_SIZE")
    while True:
        with open("/proc/self/statm") as f:
            rss=int(f.read().split()[1])*page
        if rss>1536*1024**2:
            print("MemoryLimit: player stopped",flush=True)
            os._exit(75)
        time.sleep(.25)

threading.Thread(target=guard_memory,daemon=True).start()

c.CDLL("libX11.so.6").XInitThreads()
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkX11, GLib, Gtk, GdkPixbuf, Pango

test = "--test" in sys.argv
vlc = c.CDLL("libvlc.so.12")
P, I, T = c.c_void_p, c.c_int, c.c_int64

def api(name, result, *args):
    f = getattr(vlc, "libvlc_" + name)
    f.restype, f.argtypes = result, args
    return f

args = [b"--ignore-config", b"--no-plugins-cache", b"--aout=pulse",
        b"--avcodec-hw=vaapi"]
instance = api("new", P, I, P)(len(args), (c.c_char_p*len(args))(*args))
if not instance:
    raise RuntimeError("VLC initialization failed")
reply=None
progress_socket=None
resume_sec=0
last_report=0
html_request=False
skip_seconds = {"head": None, "tail": None}
skip_dirty=False
skip_choices=(None,0,15,30,45,60,75,90,105,120,150,180)
if sys.argv[1]=="--socket":
    import array, socket, json, stat, fcntl
    reply=socket.socket(fileno=os.dup(0))
    with open(os.devnull,"rb") as empty:
        os.dup2(empty.fileno(),0)
    reply.settimeout(5)
    fds=array.array("i")
    data,anc,flags,_=reply.recvmsg(8192,socket.CMSG_SPACE(200*fds.itemsize))
    if data == b"ZLiving.health/1" and not anc and not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        reply.sendall(b"ZLiving.ready/1")
        reply.close()
        sys.exit(0)
    for family,kind,payload in anc:
        if family==socket.SOL_SOCKET and kind==socket.SCM_RIGHTS:
            fds.frombytes(payload)
    request=json.loads(data)
    if isinstance(request,list) and len(request)==5:
        values=request.pop()
        if isinstance(values,list) and len(values)==2 and all(
                v is None or (type(v)==int and v in skip_choices) for v in values):
            skip_seconds["head"],skip_seconds["tail"]=values
    html_request=len(request)==4
    if html_request:
        resume_sec=request.pop()
        if type(resume_sec)!=int or not 0<=resume_sec<=604800:
            raise ValueError("Invalid resume position")
    title,index,episodes=request
    if (flags & (socket.MSG_CTRUNC|socket.MSG_TRUNC) or not isinstance(title,str)
        or len(title)>128 or not isinstance(episodes,list) or not 0<len(fds)==len(episodes)<=200
        or type(index)!=int or not 0<=index<len(fds)
        or not all(type(n)==int and 0<=n<=99999 for n in episodes)):
        raise ValueError("Invalid media request")
    for fd in fds:
        os.set_inheritable(fd,False)
        if not stat.S_ISREG(os.fstat(fd).st_mode) or fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE:
            raise ValueError("Read-only files required")
elif sys.argv[1]=="--season":
    import socket, array
    title,index=sys.argv[2],int(sys.argv[3])
    fds=array.array("i")
    with socket.socket(fileno=0) as channel:
        data,anc,flags,_=channel.recvmsg(4096,socket.CMSG_SPACE(200*fds.itemsize))
        for family,kind,payload in anc:
            if family==socket.SOL_SOCKET and kind==socket.SCM_RIGHTS:
                fds.frombytes(payload)
    episodes=list(map(int,data.split(b",")))
    if len(fds)!=len(episodes) or flags & socket.MSG_CTRUNC:
        raise RuntimeError("Incomplete episode list")
else:
    fds,episodes,index,title=[int(sys.argv[1])],[1],0,"客厅影院"
new_media=api("media_new_fd",P,I)
media = new_media(fds[index])
player = api("media_player_new", P, P, P, P)(instance, None, None)
if not media or not player:
    raise RuntimeError("Cannot open media")

def method(name, result, *args):
    f = api("media_player_"+name, result, P, *args)
    return lambda *a: f(player, *a)

play = method("play", I)
pause = method("set_pause", None, I)
current = method("get_time", T)
duration = method("get_length", T)
playback_state = method("get_state", I)
# The NAS build reports STOPPED and resets both clocks at EOF.
PLAYING, STOPPED, STOPPING = 3, 5, 6
seek=method("set_time",I,T,c.c_bool)
tracks = method("get_tracklist", P, I, c.c_bool)
count = api("media_tracklist_count", c.c_size_t, P)
at = api("media_tracklist_at", P, P, c.c_size_t)
release = api("media_tracklist_delete", None, P)
select = method("select_track", None, P)
disable = method("unselect_track_type", None, I)
volume = api("audio_set_volume", I, P, I)
stop = method("stop_async", I)
rate = method("set_rate",I,c.c_float)
speed=1.0

css = Gtk.CssProvider()
css.load_from_data(b"""
window {background:#080909;color:#fff;font:21px sans-serif;}
#bar {background:#141620;}
#corner {background:transparent;}
#corner button {color:rgba(255,255,255,.90);-gtk-icon-shadow:0 1px 4px black;}
#corner button:hover {background:rgba(25,25,25,.48);color:white;}
#corner #close:hover {background:rgba(185,44,50,.85);}
#episodes, #episodes viewport {background:#111319;}
#episodes button {border:2px solid transparent;}
#episodes button:hover {border-color:#c7ceda;background:#222630;}
#episodes #playing {border-color:#fff;background:#252938;}
#episodes #detail {color:#b5bed0;font:18px sans-serif;}
#episodes #now {color:#88a9ff;font:18px sans-serif;}
button:disabled {color:#666a76;}
menu, menuitem {background:#22282d;color:white;font:22px sans-serif;}
menuitem {padding:12px 24px;}
menuitem:hover {background:#177969;}
button {background:transparent;box-shadow:none;text-shadow:none;border:none;
        color:#fbfbfb;border-radius:6px;padding:4px 10px;font:22px sans-serif;}
button:hover {background:#39434b;}
button:active {background:#127569;}
#primary, #active {background:#365ce2;color:white;}
#primary:hover {background:#4973fa;}
#exit:hover {background:#ad413c;}
scale trough {background:#525b62;min-height:8px;border:none;}
scale highlight {background:#456fff;border:none;}
scale slider {min-height:20px;min-width:20px;background:white;border:none;}
""")
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, 800)
win = Gtk.Window(title="Living Room Player")
win.set_decorated(False)
win.set_default_size(1280,720)
win.set_position(Gtk.WindowPosition.CENTER)
canvas = Gtk.DrawingArea()
win.add(canvas)
header=Gtk.Window(type=Gtk.WindowType.POPUP)
header.set_title("Cinema Controls")
header.set_name("corner")
visual=win.get_screen().get_rgba_visual()
if visual:
    header.set_visual(visual)
header.set_transient_for(win)
header.set_accept_focus(False)
header.set_border_width(5)
corner=Gtk.Box(spacing=5)
header.add(corner)
corner_offset=76
bar = Gtk.Window(type=Gtk.WindowType.POPUP)
bar.set_title("Cinema Toolbar")
bar.set_name("bar")
bar.set_accept_focus(False)
bar.set_border_width(10)
bar.set_transient_for(win)
layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=0)
bar.add(layout)
row = Gtk.Box(spacing=4)
pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
paused = muted = updating = closing = False
full = True
last = None
stamp = time.monotonic()
level = 100
menu = None
pending = None
seek_time = 0
dragging = False
generation = 0
markers = {}
skipped = set()

def probe_chapters(fd, ticket):
    try:
        raw = subprocess.check_output(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
             "-show_entries", "chapter=start_time,end_time:chapter_tags=title",
             "-of", "json", f"/proc/self/fd/{fd}"],
            pass_fds=(fd,), env={"PATH":"/usr/local/bin:/usr/bin:/bin"},
            timeout=6, stderr=subprocess.DEVNULL)
        found = chapter_ranges(json.loads(raw).get("chapters", []))
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, OverflowError, TypeError):
        return
    def apply():
        if not closing and ticket == generation:
            markers.update(found)
        return False
    GLib.idle_add(apply)

def prepare_skip():
    skipped.clear()
    markers.clear()
    if len(fds)>1:
        threading.Thread(target=probe_chapters,args=(fds[index],generation),daemon=True).start()

end_ticket=None

def finish_episode():
    global end_ticket
    end_ticket=None
    if index+1<len(fds):
        switch(index+1)
    else:
        quit_player()

def natural_end(state,t,total):
    global end_ticket
    if closing or paused or dragging or pending is not None:
        end_ticket=None
    elif state==PLAYING and total>0:
        near_end=0<t and 0<=total-t<=max(1200,1000*speed)
        end_ticket=generation if near_end else None
    elif state==STOPPED and end_ticket==generation:
        finish_episode()
        return True
    elif state==STOPPING or (state==PLAYING and total<=0):
        # VLC can clear its clocks one poll before it reaches STOPPED.
        return False
    else:
        end_ticket=None
    return False

def auto_skip(t,total):
    if len(fds)<2 or paused or dragging or pending is not None or (menu and menu.get_visible()):
        return False
    for kind,seconds in skip_seconds.items():
        if kind in skipped:
            continue
        end=skip_target(kind,seconds,markers,t,total)
        if end is None:
            continue
        skipped.add(kind)
        if kind=="tail" and end>=total-300:
            finish_episode()
        else:
            jump(end,manual=False)
        return True
    return False

def info(*s):
    if test:
        print(*s,flush=True)

def button(label, action, width=62):
    b = Gtk.Button()
    if label.endswith("-symbolic"):
        icon = Gtk.Image.new_from_icon_name(label,Gtk.IconSize.BUTTON)
        icon.set_pixel_size(29)
        b.add(icon)
    else:
        b.set_label(label)
    b.set_size_request(width,56)
    b.set_can_focus(False)
    b.connect("clicked",lambda *_: action())
    row.pack_start(b,False,False,0)
    return b

def slider(maximum):
    s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,0,maximum,1)
    s.set_draw_value(False)
    s.set_can_focus(False)
    return s

def fmt(ms):
    h,r = divmod(max(0,ms)//1000,3600)
    return f"{h:02}:{r//60:02}:{r%60:02}"

def position():
    global pending
    if pending is not None and (paused or time.monotonic()-seek_time<0.45):
        return pending
    pending=None
    return current()

def sync_seek(pos):
    # Rebuild the audio clock at normal speed before accelerating 4K playback.
    ticket=generation
    if speed!=1:
        rate(1.0)
    result=seek(pos,False)
    if speed!=1:
        def resume_rate():
            if not closing and generation==ticket:
                rate(speed)
            return False
        GLib.timeout_add(350,resume_rate)
    return result==0

def jump(ms,manual=True):
    global pending,seek_time
    if duration()>0:
        pos=max(0,min(int(ms),duration()-300))
        # A seek while VLC's audio clock is stopped may stall video on resume.
        if paused or sync_seek(pos):
            pending,seek_time=pos,time.monotonic()
            if manual:
                # Seeking back into a skipped section must allow watching it.
                skipped.add("head")
                if skip_target("tail",skip_seconds["tail"],markers,pos,duration()) is not None:
                    skipped.add("tail")

def scrub(_,event):
    global dragging
    if event.button!=1 or event.type==Gdk.EventType.DOUBLE_BUTTON_PRESS:
        return False
    dragging=event.type==Gdk.EventType.BUTTON_PRESS
    if not dragging:
        jump(duration()*progress.get_value()/10000)
    return False

def toggle():
    global paused,seek_time,pending
    if tv_hold:
        resume_tv()
        return
    if not paused and current() >= duration()-150 and duration()>0:
        load_episode(index)
    else:
        if paused:
            target=pending
            paused=False
            pause(0)
            if target is not None and not sync_seek(target):
                pending=None
            seek_time=time.monotonic()
        else:
            pending=None
            paused=True
            pause(1)
    main.get_child().set_from_icon_name("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic",Gtk.IconSize.BUTTON)
    info("pause",paused,current())

def install_click_layer():
    # VLC owns a native child window. Stack an input-only sibling over that
    # child, leaving the independent toolbar and menus above both.
    x=c.CDLL("libX11.so.6")
    x.XOpenDisplay.restype=P
    display=P(x.XOpenDisplay(None))
    if not display:
        raise RuntimeError("No display")
    parent=canvas.get_window().get_xid()
    layer=x.XCreateWindow(display,parent,0,0,1,1,0,0,2,None,0,None)
    x.XSelectInput(display,layer,1<<2)
    x.XMapRaised(display,layer)
    event=(c.c_long*24)()
    last_size=None
    def stack():
        nonlocal last_size
        if closing:
            return False
        size=(canvas.get_allocated_width(),canvas.get_allocated_height())
        if size!=last_size:
            x.XResizeWindow(display,layer,*size)
            last_size=size
        x.XRaiseWindow(display,layer)
        x.XFlush(display)
        return True
    def clicks():
        if closing:
            x.XCloseDisplay(display)
            return False
        while x.XPending(display):
            x.XNextEvent(display,event)
            # XButtonEvent.button follows state in the Xlib LP64 layout.
            if event[0]==4 and event[10]>>32==1 and not (menu and menu.get_visible()):
                toggle()
        return True
    stack()
    GLib.timeout_add(350,stack)
    GLib.timeout_add(32,clicks)

def change_speed(value):
    global speed
    if rate(value)==0:
        speed=value
        speed_btn.set_label(f"{speed:g}x")

def update_title():
    win.set_title(f"{title}    第 {episodes[index]} 集" if len(fds)>1 else title)
    previous.set_sensitive(index>0)
    following.set_sensitive(index+1<len(fds))
    for j,(btn,tag) in enumerate(rows):
        btn.set_name("playing" if j==index else "episode")
        tag.set_text("正在播放" if j==index else "")

def switch(j):
    if j!=index and 0<=j<len(fds):
        load_episode(j)

def episode_fd(source):
    try:
        return os.open(f"/proc/self/fd/{source}",os.O_RDONLY)
    except OSError:
        # NAS virtual mounts can refuse a second open (ENOTCONN) while the
        # original SCM_RIGHTS handle is still readable. dup shares its offset.
        fd=os.dup(source)
        try:
            os.lseek(fd,0,os.SEEK_SET)
        except OSError:
            os.close(fd)
            raise
        return fd

def switch_failed():
    global stamp
    stamp=time.monotonic()
    episode_btn.set_label("切集失败")
    def reset():
        episode_btn.set_label("选集")
        return False
    GLib.timeout_add(3500,reset)

def load_episode(j,recover_at=None):
    global index,media,paused,pending,stamp,generation,seek_time,resume_sec,player
    global tv_hold,resume_requested
    # Reopen a descriptor with its own file offset. The previous decoder can
    # still be reading until libVLC finishes retiring the old media.
    try:
        fd=episode_fd(fds[j])
    except OSError:
        switch_failed()
        return
    new=new_media(fd)
    if not new:
        os.close(fd)
        switch_failed()
        return
    if recover_at is not None:
        replacement=api("media_player_new",P,P,P,P)(instance,None,None)
        if not replacement:
            api("media_release",None,P)(new)
            os.close(fd)
            return
        stop()
        api("media_player_release",None,P)(player)
        player=replacement
        method("set_xwindow",None,c.c_uint)(canvas.get_window().get_xid())
        api("media_add_option",None,P,c.c_char_p)(new,f":start-time={recover_at/1000:.3f}".encode())
    generation+=1
    tv_hold=resume_requested=False
    resume_sec=0
    serial=generation
    old=load_episode.fd
    load_episode.fd=fd
    rate(1.0)
    method("set_media",None,P)(new)
    api("media_release",None,P)(media)
    if old is not None:
        GLib.timeout_add(3000,lambda:os.close(old))
    media,index,paused,pending=new,j,False,None
    if recover_at is None:
        prepare_skip()
    stamp=seek_time=time.monotonic()
    update_title()
    main.get_child().set_from_icon_name("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic",Gtk.IconSize.BUTTON)
    if recover_at is not None:
        volume(player,0 if muted else level)
    if play()!=0:
        switch_failed()
        return
    def restore():
        if closing or generation!=serial:
            return False
        if current()<=0 and time.monotonic()-seek_time<4:
            return True
        sound()
        change_speed(speed)
        return False
    GLib.timeout_add(120,restore)

load_episode.fd=None

def popup(anchor,values,active,callback,columns=1):
    global menu
    menu=Gtk.Menu()
    for k,(value,label) in enumerate(values):
        item=Gtk.MenuItem(label=label)
        if value==active:
            item.set_name("active")
        item.connect("activate",lambda _,v=value:callback(v))
        col,line=k%columns,k//columns
        menu.attach(item,col,col+1,line,line+1)
    menu.show_all()
    menu.popup_at_widget(anchor,Gdk.Gravity.NORTH_EAST,Gdk.Gravity.SOUTH_EAST,None)

def speeds():
    popup(speed_btn,[(v,f"{v:g}x") for v in (.5,.75,1,1.25,1.5,1.75,2)],speed,change_speed)

def save_skip():
    global skip_dirty
    if skip_dirty and progress_socket is not None:
        try:
            progress_socket.send(json.dumps({"skip":[skip_seconds["head"],skip_seconds["tail"]]}).encode())
            skip_dirty=False
        except OSError:
            pass

def skip_menu():
    global menu
    drawer.hide()
    menu=Gtk.Menu()
    def select_time(_,kind,value):
        global skip_dirty
        skip_seconds[kind]=value
        skipped.discard(kind)
        skip_dirty=True
        save_skip()
    for col,(kind,label) in enumerate((("head","片头"),("tail","片尾"))):
        for line,value in enumerate(skip_choices):
            text=("按章节" if value is None else "不跳" if not value else f"{value} 秒")
            item=Gtk.MenuItem(label=f"{label} · {text}")
            if skip_seconds[kind]==value:
                item.set_name("active")
            item.connect("activate",select_time,kind,value)
            menu.attach(item,col,col+1,line,line+1)
    menu.show_all()
    menu.popup_at_widget(skip_btn,Gdk.Gravity.NORTH_EAST,Gdk.Gravity.SOUTH_EAST,None)

drawer=Gtk.Window(type=Gtk.WindowType.POPUP)
drawer.set_title("Episode List")
drawer.set_name("episodes")
drawer.set_accept_focus(False)
drawer.set_transient_for(win)
drawer.set_border_width(12)
body=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
drawer.add(body)
tools=Gtk.Box(spacing=12)
body.add(tools)
summary=Gtk.Label(label=f"选集    共 {len(fds)} 集")
tools.pack_start(summary,False,False,12)
order=Gtk.Button(label="↑  升序")
tools.pack_end(order,False,False,0)
scroll=Gtk.ScrolledWindow()
scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
body.pack_start(scroll,True,True,0)
items_box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=5)
scroll.add(items_box)
rows=[]
thumbs=[]
started=set()
reverse=False
until=0
busy=False

def pick(_,j):
    drawer.hide()
    switch(j)

for j,number in enumerate(episodes):
    btn=Gtk.Button()
    line=Gtk.Box(spacing=16)
    btn.add(line)
    image=Gtk.Image.new_from_icon_name("video-x-generic-symbolic",Gtk.IconSize.DIALOG)
    image.set_size_request(144,88)
    line.add(image)
    labels=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
    labels.set_valign(Gtk.Align.CENTER)
    line.pack_start(labels,True,True,0)
    labels.add(Gtk.Label(label=f"第 {number} 集",xalign=0))
    detail=Gtk.Label(label=title,xalign=0)
    detail.set_name("detail")
    detail.set_ellipsize(Pango.EllipsizeMode.END)
    labels.add(detail)
    tag=Gtk.Label()
    tag.set_name("now")
    line.pack_end(tag,False,False,2)
    btn.connect("clicked",pick,j)
    items_box.add(btn)
    rows.append((btn,tag))
    thumbs.append((image,detail))

def preview(j):
    # Read a single keyframe on demand, with a separate file offset.
    fd=fds[j]
    src=f"/proc/self/fd/{fd}"
    def read(cmd):
        return subprocess.check_output(cmd,pass_fds=(fd,),timeout=6,
            env={"PATH":"/usr/local/bin:/usr/bin:/bin"},stderr=subprocess.DEVNULL)
    try:
        length=float(read(["ffprobe","-v","error","-show_entries","format=duration",
                           "-of","csv=p=0",src]))
        jpg=read(["nice","-n","10","ffmpeg","-nostdin","-loglevel","error",
                  "-threads","1","-ss",str(min(length*.28,320)),"-noaccurate_seek",
                  "-skip_frame","nokey","-i",src,"-frames:v","1","-an","-vf",
                  "scale=144:82","-f","image2pipe","-vcodec","mjpeg","-"])
        GLib.idle_add(show_preview,j,length,jpg)
    except (ValueError,OSError,subprocess.SubprocessError):
        GLib.idle_add(show_preview,j,0,None)

def show_preview(j,length,jpg):
    global busy
    busy=False
    if jpg and not closing:
        loader=GdkPixbuf.PixbufLoader.new_with_type("jpeg")
        try:
            loader.write(jpg)
            loader.close()
            thumbs[j][0].set_from_pixbuf(loader.get_pixbuf())
            thumbs[j][1].set_text(f"{title}   ·   {fmt(int(length*1000))}")
        except GLib.Error:
            pass
    return False

def visible_thumbs():
    global busy
    if busy:
        return
    adj=scroll.get_vadjustment()
    for j,(btn,_) in enumerate(rows):
        r=btn.get_allocation()
        if j not in started and r.y+r.height>adj.get_value() and r.y<adj.get_value()+adj.get_page_size():
            started.add(j)
            busy=True
            threading.Thread(target=preview,args=(j,),daemon=True).start()
            break

def center_episode():
    adj=scroll.get_vadjustment()
    adj.set_value(rows[index][0].get_allocation().y-adj.get_page_size()/3)
    return False

def reorder(_):
    global reverse
    reverse=not reverse
    order.set_label("↓  降序" if reverse else "↑  升序")
    for k,(btn,_) in enumerate(reversed(rows) if reverse else rows):
        items_box.reorder_child(btn,k)
    GLib.timeout_add(60,center_episode)

order.connect("clicked",reorder)

def picker(*_):
    global until
    if len(fds)<2 or (menu and menu.get_visible()):
        return
    until=time.monotonic()+.45
    if not drawer.get_visible():
        drawer.show_all()
        GLib.timeout_add(80,center_episode)

def drawer_tick(pos,now):
    global until,stamp
    if not drawer.get_visible():
        return
    x,y=win.get_window().get_origin()[-2:]
    width=min(650,int(win.get_allocated_width()*.44))
    height=win.get_allocated_height()-bar.get_size()[1]-corner_offset
    left=x+win.get_allocated_width()-width
    drawer.resize(width,height)
    drawer.move(left,y+corner_offset)
    if left<=pos[0]<left+width and y+corner_offset<=pos[1]<y+corner_offset+height:
        until=now+.35
    if now>until and not episode_btn.get_state_flags() & Gtk.StateFlags.PRELIGHT:
        drawer.hide()
    else:
        stamp=now
        visible_thumbs()

def adjust(n):
    global level,muted
    level = int(n)
    muted = not level
    sound()

def sound():
    volume(player,0 if muted else level)
    speaker.get_child().set_from_icon_name("audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic",Gtk.IconSize.BUTTON)
    info("volume",0 if muted else level)

def mute():
    global muted
    if not level:
        gain.set_value(100)
    else:
        muted=not muted
        sound()

def size():
    global full
    full=not full
    (win.fullscreen if full else win.unfullscreen)()
    corner_size.set_from_icon_name("window-restore-symbolic" if full else "window-maximize-symbolic",Gtk.IconSize.BUTTON)
    corner_size.set_pixel_size(48 if full else 40)
    expand.get_child().set_from_icon_name("view-restore-symbolic" if full else "view-fullscreen-symbolic",Gtk.IconSize.BUTTON)

def choose(kind,index):
    if index < 0:
        disable(kind)
    else:
        items=tracks(kind,False)
        if not items:
            return
        try:
            if index>=count(items):
                return
            select(at(items,index))
        finally:
            release(items)
    info("track",kind,index)

def options(kind,anchor):
    global menu
    items=tracks(kind,False)
    n=count(items) if items else 0
    if items:
        release(items)
    info("choices",kind,n)
    menu=Gtk.Menu()
    for index in range(-1 if kind==2 else 0,n):
        name="字幕" if kind==2 else "音轨"
        item=Gtk.MenuItem(label="关闭字幕" if index<0 else f"{name} {index+1}")
        item.connect("activate",lambda _,j=index:choose(kind,j))
        menu.append(item)
    if not n:
        item=Gtk.MenuItem(label="无内嵌字幕" if kind==2 else "无音轨")
        item.set_sensitive(False)
        menu.append(item)
    menu.show_all()
    menu.popup_at_widget(anchor,Gdk.Gravity.NORTH_WEST,Gdk.Gravity.SOUTH_WEST,None)

def pulse_id():
    try:
        st=os.stat("/run/pulse/native")
        return st.st_ino,st.st_ctime_ns
    except OSError:
        return None

audio_server=pulse_id()
audio_probe=False
tv_hold=resume_requested=False
tv_ready_since=None
tv_server=None
hdmi_status=os.environ.get("ZL_HDMI_STATUS")

def resume_tv():
    global resume_requested,tv_hold,audio_server
    if tv_ready_since is None:
        return
    if time.monotonic()-tv_ready_since<2 or tv_server!=pulse_id():
        resume_requested=True
        return
    resume_requested=False
    if tv_server!=audio_server:
        # Keep the paused frame visible until the user asks to resume.
        load_episode(index,recover_at=max(0,position()))
        if not tv_hold:
            audio_server=tv_server
        return
    tv_hold=False
    toggle()

def hdmi_tick(connected,server,now):
    global tv_hold,tv_ready_since,tv_server,resume_requested,paused,pending,end_ticket
    if not connected:
        tv_ready_since=None
        resume_requested=False
        if not tv_hold and (paused or playback_state()==PLAYING):
            pending=max(0,position())
            tv_hold=paused=True
            end_ticket=None
            pause(1)
            main.get_child().set_from_icon_name("media-playback-start-symbolic",Gtk.IconSize.BUTTON)
            report_position()
    elif tv_hold:
        if server is None or server!=tv_server or tv_ready_since is None:
            tv_server=server
            tv_ready_since=now if server is not None else None
        if resume_requested:
            resume_tv()

def watch_hdmi():
    if closing or not hdmi_status:
        return False
    try:
        with open(hdmi_status) as status:
            value=status.read().strip()
    except OSError:
        return True
    if value in ("connected","disconnected"):
        hdmi_tick(value=="connected",pulse_id(),time.monotonic())
    return True

def check_audio():
    global audio_probe
    if closing:
        return False
    server=pulse_id()
    if (not server or server==audio_server or audio_probe or paused or dragging
            or pending is not None or playback_state()!=PLAYING or current()<=0):
        return True
    ticket=generation
    audio_probe=True
    def finish(missing):
        global audio_server,audio_probe
        audio_probe=False
        if (missing is None or closing or paused or dragging or pending is not None
                or ticket!=generation or server!=pulse_id() or playback_state()!=PLAYING):
            return False
        pos=current()
        if pos<=0 or duration()-pos<2000:
            return False
        audio_server=server
        if missing:
            load_episode(index,recover_at=pos)
        return False
    def probe():
        def read(kind):
            return subprocess.check_output(["pactl","list",kind],timeout=2,
                stderr=subprocess.DEVNULL,env=dict(os.environ,LC_ALL="C"))
        missing=None
        try:
            sink=os.environ.get("PULSE_SINK","")
            if sink and sink.encode() in read("sinks"):
                missing=f'application.process.id = "{os.getpid()}"'.encode() not in read("sink-inputs")
        except (OSError,subprocess.SubprocessError):
            pass
        GLib.idle_add(finish,missing)
    threading.Thread(target=probe,daemon=True).start()
    return True

def report_position():
    save_skip()
    if progress_socket is None or resume_sec or duration()<=0:
        return
    seconds=position()//1000
    if seconds<=0:
        return
    try:
        progress_socket.send(json.dumps([episodes[index],seconds]).encode())
    except OSError:
        pass

def quit_player(*_):
    global closing
    if not closing:
        report_position()
        closing=True
        drawer.hide()
        header.hide()
        bar.hide()
        stop()
        GLib.timeout_add(350,Gtk.main_quit)
    return True

progress=slider(10000)
layout.add(progress)
layout.add(row)
progress.connect("button-press-event",scrub)
progress.connect("button-release-event",scrub)
main=button("media-playback-pause-symbolic",toggle,76)
main.set_name("primary")
previous=button("media-skip-backward-symbolic",lambda:switch(index-1))
following=button("media-skip-forward-symbolic",lambda:switch(index+1))
button("-10s",lambda:jump(position()-10000))
button("+30s",lambda:jump(position()+30000))
clock=Gtk.Label(label="00:00:00 / 00:00:00")
clock.set_size_request(233,-1)
row.pack_start(clock,False,False,0)
row.pack_start(Gtk.Box(),True,True,0)
speed_btn=button("1x",speeds,95)
if len(fds)>1:
    skip_btn=button("跳过",skip_menu)
sub=button("字幕",lambda:options(2,sub))
audio=button("音轨",lambda:options(0,audio))
episode_btn=button("选集",picker)
episode_btn.connect("enter-notify-event",picker)
episode_btn.set_sensitive(len(fds)>1)
speaker=button("audio-volume-high-symbolic",mute)
gain=slider(100)
gain.set_size_request(110,-1)
gain.set_value(level)
gain.connect("value-changed",lambda s:adjust(s.get_value()))
row.pack_start(gain,False,False,0)
expand=button("view-restore-symbolic",size)
button("退出",quit_player).set_name("exit")

def corner_button(name,icon,pixels,action):
    btn=Gtk.Button()
    btn.set_name(name)
    btn.set_can_focus(False)
    btn.set_size_request(68,54)
    image=Gtk.Image.new_from_icon_name(icon+"-symbolic",Gtk.IconSize.BUTTON)
    image.set_pixel_size(pixels)
    btn.add(image)
    btn.connect("clicked",lambda _:action())
    corner.add(btn)
    return image

corner_button("back","edit-undo",24,quit_player)
corner_size=corner_button("size","window-restore",48,size)
corner_button("close","window-close",42,quit_player)
corner.show_all()

def key(_,event):
    action={Gdk.KEY_Escape:quit_player,Gdk.KEY_space:toggle,Gdk.KEY_Left:lambda:jump(position()-10000),
            Gdk.KEY_Right:lambda:jump(position()+30000),Gdk.KEY_f:size}.get(event.keyval)
    if action:
        action()
    return bool(action)

def poll():
    global updating,last,stamp,reply,progress_socket,resume_sec,last_report
    if reply is not None and duration()>0 and current()>0:
        try:
            reply.send(b"OK")
        except OSError:
            quit_player()
        if html_request and not closing:
            progress_socket=reply
            progress_socket.setblocking(False)
            save_skip()
        else:
            reply.close()
        reply=None
        if resume_sec and not closing:
            if resume_sec*1000 < duration()-1000:
                jump(resume_sec*1000)
            resume_sec=0
    if closing:
        return False
    now=time.monotonic()
    if now-last_report>=5:
        report_position()
        last_report=now
    pos=pointer.get_position()[1:]
    if pos!=last:
        last,stamp=pos,now
    drawer_tick(pos,now)
    state=playback_state()
    total=duration()
    t=int(total*progress.get_value()/10000) if dragging else position()
    if natural_end(state,t,total) or auto_skip(t,total):
        return not closing
    clock.set_text(fmt(t)+" / "+fmt(total))
    updating=True
    if total>0 and not dragging:
        progress.set_value(max(0,t)*10000/total)
    updating=False
    if menu and menu.get_visible():
        stamp=now
        return True
    if not win.is_active() or (not paused and now-stamp>5):
        drawer.hide()
        bar.hide()
        header.hide()
        return True
    x,y=win.get_window().get_origin()[-2:]
    w=win.get_allocated_width()
    header.move(x+w-header.get_preferred_width()[1]-14,y+10)
    if not header.get_visible():
        header.show_all()
    bar.resize(w,bar.get_preferred_height()[1])
    bar.move(x,y+win.get_allocated_height()-bar.get_size()[1])
    if not bar.get_visible():
        bar.show_all()
        bar.get_window().raise_()
    return True

update_title()
win.connect("delete-event",quit_player)
win.connect("key-press-event",key)
win.fullscreen()
win.show_all()
method("set_xwindow",None,c.c_uint)(canvas.get_window().get_xid())
method("set_media",None,P)(media)
if play()!=0:
    raise RuntimeError("Playback failed")
install_click_layer()
prepare_skip()
GLib.timeout_add(500,sound)
GLib.timeout_add(120,poll)
GLib.timeout_add(2000,check_audio)
GLib.timeout_add(400,watch_hdmi)
if test:
    GLib.timeout_add_seconds(118,quit_player)
Gtk.main()
