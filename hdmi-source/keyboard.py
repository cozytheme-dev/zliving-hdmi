import ctypes as c
import os
import subprocess
import sys
import gi
gi.require_version("Gtk","3.0")
gi.require_version("Gdk","3.0")
from gi.repository import Gtk, Gdk, GdkX11, GLib
import focus
import pinyin

css = Gtk.CssProvider()
css.load_from_data(b"""
window {background:#151a22;}
button {background:#343d4c; color:white; font:24px sans-serif; border:0;
        box-shadow:none; text-shadow:none; border-radius:6px; padding:5px 10px;}
button:hover {background:#486e92;}
button:active {background:#238479;}
#action {background:#137867;}
#action:hover {background:#1e9884;}
label {color:#b7f6ed; font:22px sans-serif;}
#key {background:#384354;}
#key:hover {background:#52677d;}
#modifier {background:#26313f;}
#modifier:hover {background:#43566c;}
#modifier label, #action label {font-size:19px;}
button label {color:#f5f8fc;font:24px sans-serif;}
button {padding:2px 3px;min-width:0;min-height:0;}
""")
screen = Gdk.Screen.get_default()
Gtk.StyleContext.add_provider_for_screen(screen,css,800)
x = c.CDLL("libX11.so.6")
x.XOpenDisplay.restype = c.c_void_p
d = c.c_void_p(x.XOpenDisplay(None))
xt = c.CDLL("libXtst.so.6")
def keys(*codes):
    for code in codes:
        xt.XTestFakeKeyEvent(d,code,1,0)
    for code in reversed(codes):
        xt.XTestFakeKeyEvent(d,code,0,0)
    x.XFlush(d)

def window():
    w = Gtk.Window(type=Gtk.WindowType.POPUP)
    w.set_title("TV Keyboard")
    w.set_accept_focus(False)
    w.set_border_width(10)
    return w

def button(text, callback, action=False):
    b = Gtk.Button(label=text)
    b.set_can_focus(False)
    b.connect("clicked", lambda *_: callback())
    if action:
        b.set_name("action")
    return b

panel, tab = window(), window()
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
panel.add(box)
unit = min(90,(screen.get_width()-80)//15)
width = unit*15-6
height = 54 if screen.get_height()>=900 else 43
top = False
mode = "ABC"
caps = False
shift = ctrl = False
secret = False
pending = ""
page = 0
login_offered = False

# Chrome menus and the keyboard are both unmanaged X11 popups. Keep the
# menu above the keyboard even when focus changes re-show the keyboard.
menus = {}
display = screen.get_display()
def raise_menus():
    for menu in menus.values():
        display.error_trap_push()
        menu.raise_()
        display.error_trap_pop_ignored()
    return False

def window_events(fd, condition):
    event = (c.c_ulong*24)()
    while x.XPending(d):
        x.XNextEvent(d, event)
        kind, wid = event[0] & 0xffffffff, event[5]
        if kind in (17,18):  # DestroyNotify, UnmapNotify
            menus.pop(wid,None)
        elif kind == 19 and event[6]:
            display.error_trap_push()
            try:
                win = GdkX11.X11Window.foreign_new_for_display(display,wid)
                if win and win.get_type_hint() in (Gdk.WindowTypeHint.MENU,
                        Gdk.WindowTypeHint.POPUP_MENU, Gdk.WindowTypeHint.DROPDOWN_MENU):
                    menus[wid] = win
                    raise_menus()
            finally:
                display.error_trap_pop_ignored()
    return True

x.XSelectInput(d,x.XDefaultRootWindow(d),1<<19)  # SubstructureNotifyMask
x.XFlush(d)
GLib.io_add_watch(x.XConnectionNumber(d),GLib.IO_IN,window_events)

def place():
    panel.show_all()
    size = panel.get_preferred_size()[1]
    w,h = size.width,size.height
    panel.resize(w,h)
    panel.move((screen.get_width()-w)//2, 42 if top else screen.get_height()-h-42)
    panel.get_window().raise_()
    raise_menus()

def small():
    global pending, shift, ctrl
    pending, shift, ctrl = "", False, False
    panel.hide()
    tab.show_all()
    tab.move(screen.get_width()-190,screen.get_height()-110)
    tab.get_window().raise_()

def strip(labels, fn):
    row = Gtk.Box(spacing=6, homogeneous=True)
    row.set_size_request(width,height)
    for ch in labels:
        row.add(button(ch,lambda key=ch: fn(key),ch in ("回车","登录极空间")))
    box.add(row)

symbols = dict(zip("`1234567890-=[]\\;',./", "~!@#$%^&*()_+{}|:\"<>?"))
special = {"Tab":23,"空格":65,"退格":22,"回车":36,"←":113,"↑":111,"↓":116,"→":114}

def keyrow(*items):
    row = Gtk.Box(spacing=6)
    for item in items:
        key, span = item if isinstance(item,tuple) else (item,1)
        if len(key)==1 and key.isascii():
            if key.isalpha():
                key = key.upper() if (caps != shift) and mode=="ABC" else key
            elif shift:
                key = symbols.get(key,key)
        active = (key=="Shift" and shift or key=="Caps Lock" and caps or
                  key=="Ctrl" and ctrl or key=="回车")
        b = button(key,lambda k=key:press(k))
        b.set_name("action" if active else "modifier" if len(key)>1 else "key")
        b.set_size_request(round(unit*span)-6,height)
        row.add(b)
    box.add(row)

def render():
    global page
    tab.hide()
    for w in box.get_children():
        w.destroy()
    if mode == "拼音":
        choices = pinyin.table().get(pending,"")
        page = page % max(1,(len(choices)+8)//9)
        strip([pending or "拼音"] + list(choices[page*9:page*9+9].ljust(9)) + ["上页","下页"],candidate)
    keyrow(*"`1234567890-=",("退格",2))
    keyrow(("Tab",1.5),*"qwertyuiop[]",("\\",1.5))
    keyrow(("Caps Lock",1.75),*"asdfghjkl;'",("回车",2.25))
    keyrow(("Shift",2.25),*"zxcvbnm,./",("Shift",2.75))
    language = "@" if secret else "拼音" if mode=="ABC" else "英文"
    keyrow(("Ctrl",1.25),(language,1.25),("空格",6),"←","↑","↓","→",
           ("下移" if top else "上移",1.25),("收起",1.25))
    place()

def candidate(ch):
    global page,pending
    if ch in ("上页","下页"):
        page += 1 if ch=="下页" else -1
    elif len(ch)==1 and not ch.isascii() and not secret:
        # Only the selected Chinese character goes through the clipboard.
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(ch,-1)
        keys(37,55)
        pending = ""
        page = 0
    render()

def press(key):
    global mode,caps,top,pending,page,shift,ctrl
    if key=="收起":
        return small()
    if key in ("上移","下移"):
        top = not top
    elif key in ("英文","拼音"):
        mode = "ABC" if key=="英文" else key
        caps = shift = ctrl = False
        pending = ""
        page = 0
    elif key=="Shift":
        shift = not shift
    elif key=="Ctrl":
        ctrl = not ctrl
    elif key=="Caps Lock":
        caps = not caps
    elif key=="退格" and pending:
        pending = pending[:-1]
        page = 0
    elif mode=="拼音" and not ctrl and len(key)==1 and key.isalpha():
        pending = (pending+key)[:7]
        page = 0
    elif pending and key in ("空格","回车"):
        choices = pinyin.table().get(pending,"")
        if choices:
            candidate(choices[page*9])
        return
    else:
        if key in special:
            code, shifted = special[key], shift
        else:
            found,entries = Gdk.Keymap.get_default().get_entries_for_keyval(ord(key))
            if not found:
                return
            code, shifted = entries[0].keycode, entries[0].level
        keys(*([37] if ctrl else []),*([50] if shifted else []),code)
        was_modified = ctrl or shift
        ctrl = shift = False
        if key=="回车":
            return small()
        if not was_modified:
            return
    render()

def change(kind):
    global secret,pending,caps,mode,page,shift,ctrl
    shift = ctrl = False
    pending, caps, mode, page = "", False, "ABC", 0
    secret = kind=="password text"
    if kind in ("entry","password text","text","combo box"):
        render()
    else:
        panel.hide()
        tab.hide()

portal = os.environ.get("ZL_PORTAL")

def open_login():
    profile = os.environ["ZL_PORTAL_PROFILE"]
    if os.path.islink(profile) or (os.path.lexists(profile) and not os.path.isdir(profile)):
        return
    panel.hide()
    subprocess.Popen([os.environ["ZL_CHROME"],"--user-data-dir="+profile,
                      portal + "/home/"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def offer():
    global login_offered
    if login_offered or panel.get_visible():
        return
    login_offered = True
    for w in box.get_children():
        w.destroy()
    strip(["登录极空间","关闭"],lambda key: open_login() if key=="登录极空间" else panel.hide())
    place()

tab.add(button("键盘",render))
hooks = focus.watch(change,offer if portal and len(sys.argv)>1 and sys.argv[1].startswith(portal + "/apphome_") else None)
Gtk.main()
