import ctypes as c
import os
import sys
import time
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GdkX11, GLib

parent = int(sys.argv[1])
screen = Gdk.Screen.get_default()
mouse = screen.get_display().get_default_seat().get_pointer()
x = c.CDLL("libX11.so.6")
x.XOpenDisplay.restype = c.c_void_p
d = c.c_void_p(x.XOpenDisplay(None))
root = x.XDefaultRootWindow(d)
xt = c.CDLL("libXtst.so.6")
motif = x.XInternAtom(d, b"_MOTIF_WM_HINTS", 0)
state_atom = x.XInternAtom(d, b"_NET_WM_STATE", 0)
maximized = {x.XInternAtom(d, b"_NET_WM_STATE_MAXIMIZED_"+axis, 0)
             for axis in (b"VERT", b"HORZ")}

def is_maximized(wid):
    # GDK's cached window state is unreliable for foreign Chrome windows.
    atom, count, rest = c.c_ulong(), c.c_ulong(), c.c_ulong()
    fmt, data = c.c_int(), c.POINTER(c.c_ulong)()
    x.XGetWindowProperty(d,wid,state_atom,0,64,0,4,c.byref(atom),c.byref(fmt),
                         c.byref(count),c.byref(rest),c.byref(data))
    try:
        return bool(data) and fmt.value == 32 and maximized.issubset(data[:count.value])
    finally:
        if data:
            x.XFree(data)

css = Gtk.CssProvider()
css.load_from_data(b"""
window {background: #171e27;}
button {background:#343e4a;color:white;border:0;box-shadow:none;text-shadow:none;
        border-radius:6px;font:23px sans-serif;padding:4px 10px;}
button:hover {background:#146f83;}
#close:hover {background:#b23b42;}
button:active {background:#218476;}
#library, #library button {background:transparent;}
#library button {color:rgba(255,255,255,.90);-gtk-icon-shadow:0 1px 4px black;}
#library button:hover {background:rgba(25,25,25,.48);color:white;}
#library #close:hover {background:rgba(185,44,50,.85);}
""")
Gtk.StyleContext.add_provider_for_screen(screen, css, 800)

def identify(wid):
    hint = (c.c_void_p*2)()
    if not x.XGetClassHint(d, wid, hint):
        return None
    pair = tuple(c.string_at(p) if p else b"" for p in hint)
    for p in hint:
        if p:
            x.XFree(c.c_void_p(p))
    if pair == (b"xnasplayer", b"xnasplayer"):
        return "player"
    if pair == (b"127.0.0.1__home_video_index", b"Google-chrome"):
        return "library"

def request(wid, name, *args):
    event = (c.c_long*24)(33,0,0,d.value,wid,x.XInternAtom(d,name,0),32,*args)
    x.XSendEvent(d, root, 0, 0x180000, event)
    x.XFlush(d)

def send(btn, action):
    w = screen.get_active_window()
    if not w or w.get_xid() != target or not kind:
        return
    if action == "close":
        request(target, b"_NET_CLOSE_WINDOW", 0, 2)
    elif action == "size":
        request(target, b"_NET_WM_STATE", 2,
                x.XInternAtom(d,b"_NET_WM_STATE_MAXIMIZED_VERT",0),
                x.XInternAtom(d,b"_NET_WM_STATE_MAXIMIZED_HORZ",0),2)
    elif action == "back" and kind == "library":
        # The factory detail view is an overlay, not a browser history entry.
        key = x.XKeysymToKeycode(d, Gdk.KEY_Escape)
        for down in (1,0):
            xt.XTestFakeKeyEvent(d,key,down,0)
        x.XFlush(d)

def bar(items, library=False):
    win = Gtk.Window(type=Gtk.WindowType.POPUP)
    if library:
        win.set_name("library")
        visual = screen.get_rgba_visual()
        if visual:
            win.set_visual(visual)
    win.set_title("TV Controls")
    win.set_accept_focus(False)
    win.set_border_width(5)
    row = Gtk.Box(spacing=5)
    win.add(row)
    for label, action in items:
        btn = Gtk.Button()
        btn.set_can_focus(False)
        btn.set_size_request(68,54)
        if label.isascii():
            icon = Gtk.Image.new_from_icon_name(label+"-symbolic", Gtk.IconSize.BUTTON)
            icon.set_pixel_size({"back":24, "size":48, "close":42}[action])
            btn.add(icon)
        else:
            btn.set_label(label)
        btn.set_name(action)
        btn.connect("clicked", send, action)
        row.add(btn)
    return win

bars = {
    "library":bar([("edit-undo","back"),("window-restore","size"),("window-close","close")], True),
    "player":bar([("退出播放","close")])
}
target,kind,last,stamp = 0,None,None,0
size_icon = bars["library"].get_child().get_children()[1].get_child()

def foreground(w):
    # The desktop is a non-focusable popup. Check stacking as well as focus.
    if not w or not w.is_viewable():
        return 0
    r = w.get_frame_extents()
    above, child = c.c_ulong(), c.c_ulong()
    a, b = c.c_int(), c.c_int()
    args = (c.byref(a), c.byref(b))
    if not x.XTranslateCoordinates(d,root,root,r.x+r.width//2,r.y+r.height//2,
                                   *args,c.byref(above)) or not above.value:
        return 0
    wid = w.get_xid()
    if above.value == wid:
        return wid
    x.XTranslateCoordinates(d,root,above,r.x+r.width//2,r.y+r.height//2,
                            *args,c.byref(child))
    return wid if child.value == wid else 0

def poll():
    global target,kind,last,stamp
    if os.getppid() != parent and not os.path.exists("/proc/"+str(parent)):
        Gtk.main_quit()
        return False
    w = screen.get_active_window()
    wid = foreground(w)
    if target != wid:
        for win in bars.values():
            win.hide()
        target,kind,last = wid,identify(wid) if wid else None,None
        if kind == "library":
            # Only the poster wall: no frame; allow resize, move, maximize, close.
            hints = (c.c_ulong*5)(3,2|4|16|32,0,0,0)
            x.XChangeProperty(d,wid,motif,motif,32,0,hints,5)
            x.XFlush(d)
    if not kind:
        return True
    pos = mouse.get_position()[1:]
    if pos != last:
        last,stamp = pos,time.monotonic()
    win = bars[kind]
    if time.monotonic()-stamp > 5:
        win.hide()
        return True
    if not win.get_visible():
        win.show_all()
        win.get_window().raise_()
    width,height = win.get_size()
    r = w.get_frame_extents()
    if kind == "player":
        win.move(r.x+(r.width-width)//2,r.y+48)
    else:
        name = "window-restore-symbolic" if is_maximized(wid) else "window-maximize-symbolic"
        if size_icon.get_icon_name()[0] != name:
            size_icon.set_from_icon_name(name, Gtk.IconSize.BUTTON)
            size_icon.set_pixel_size(48 if name == "window-restore-symbolic" else 40)
        win.move(r.x+r.width-width-14,r.y+10)
    return True

GLib.timeout_add(130,poll)
Gtk.main()
