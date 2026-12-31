from pathlib import Path
import fcntl
import json
import os
import subprocess
import threading
import time
from datetime import datetime
import gi
import weather
from lunar import lunar

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib, Gtk
from monthview import MonthView, STYLE

os.environ["TZ"] = "Asia/Shanghai"
time.tzset()
preview = os.environ.get("HDMI_PREVIEW") == "1"
browser = os.environ.get("ZL_CHROME")
portal = os.environ.get("ZL_PORTAL")
runtime = Path(os.environ.get("ZL_RUNTIME_DIR", "."))
assets = Path(os.environ.get("ZL_DATA_DIR", "."))
lock = (runtime / "desktop.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
if browser and "ZL_RUNTIME_DIR" in os.environ:
    # Keep the browser page beside its local weather feed, outside the release.
    import tempfile
    with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as page:
        page.write(Path("index.html").read_bytes())
    os.replace(page.name, runtime / "index.html")
win = Gtk.Window(type=Gtk.WindowType.POPUP)
win.set_title("HDMI Browser Launcher")
win.set_accept_focus(False)
screen = win.get_screen()
css = Gtk.CssProvider()
css.load_from_data(b"""
window { background-color: #142431;
  background-image: linear-gradient(to bottom,rgba(4,16,27,.66),rgba(4,16,27,.08) 52%,rgba(4,16,27,.72)), url("WALLPAPER");
  background-size: cover; background-position: center; }
label { color: white; font: 26px sans-serif; text-shadow: 0 2px 6px rgba(0,0,0,.5); }
#clock { font: 104px sans-serif; font-feature-settings: "tnum"; }
#conditions { font: 36px sans-serif; }
#air { font: bold 24px sans-serif; }
window.compact #clock { font-size: 72px; }
window.compact #conditions { font-size: 23px; }
window.compact #source { font-size: 12px; }
window.compact #air { font-size: 17px; }
window.compact label { font-size: 21px; }
#source { font: 15px sans-serif; color: #dce5ea; }
button { background: rgba(255,255,255,.40); border: 2px solid rgba(255,255,255,.46);
  border-radius: 8px; padding: 18px 30px; box-shadow: none; }
button:hover { background: rgba(255,255,255,.90); border-color: white; }
button:active { background: rgba(255,255,255,.78); }
button label { font: bold 32px sans-serif; color: #0b141d; text-shadow: 0 1px 3px rgba(255,255,255,.7); }
window.compact button label { font-size: 25px; }
window.compact button { padding: 12px; }
""".replace(b"WALLPAPER", (assets / "lake.jpg").resolve().as_uri().encode()) + STYLE)
Gtk.StyleContext.add_provider_for_screen(screen, css, 800)

def column():
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

def label(box, name, value="", align=0):
    widget = Gtk.Label(label=value, xalign=align)
    widget.set_name(name)
    box.add(widget)
    return widget

layout = column()
win.add(layout)
top = Gtk.Box()
layout.pack_start(top, False, False, 0)
left, right = column(), column()
top.pack_start(left, False, False, 0)
top.pack_end(right, False, False, 0)
clock = label(left, "clock")
date = label(left, "date")
label(right, "city", "示例 · 北京", 1)
days = Gtk.Box(spacing=112, homogeneous=True)
days.set_halign(Gtk.Align.END)
right.add(days)
fields = []
for heading in ("今日天气", "明日天气"):
    panel = column()
    days.add(panel)
    label(panel, "heading", heading, 1)
    fields.extend([label(panel, "conditions", "…", 1), label(panel, "range", "", 1)])
quality = label(right, "air", "", 1)
credit = label(right, "source", "Open-Meteo · CAMS", 1)
month = MonthView()
layout.pack_start(month,False,False,0)
dock = Gtk.Box(spacing=24, homogeneous=True)
dock.set_halign(Gtk.Align.FILL)
logos = []
layout.pack_end(dock, False, False, 0)

def position(*args):
    area = screen.get_root_window().get_geometry()
    win.move(0, 0)
    win.resize(area.width, area.height)
    compact = area.width < 1500
    days.set_spacing(76 if compact else 112)
    style = win.get_style_context()
    (style.add_class if compact else style.remove_class)("compact")
    size = 76 if compact else 104
    for image, original in logos:
        image.set_from_pixbuf(original.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR))
    month.resize_for(compact)
    for section in (left,right,layout):
        section.set_spacing(2 if compact else 6)
    layout.set_margin_top(12 if compact else int(area.height*.045))
    layout.set_margin_bottom(13 if compact else int(area.height*.055))
    layout.set_margin_start(int(area.width*.085))
    layout.set_margin_end(int(area.width*.085))

children = []
def launch(button, url):
    if preview:
        Gtk.main_quit()
        return
    button.set_sensitive(False)
    children.append(subprocess.Popen(["/bin/sh", "./browser.sh", url]))
    GLib.timeout_add(1600, button.set_sensitive, True)

def shortcut(title, icon, url):
    if preview:
        button = Gtk.Button(label=title)
        button.connect("clicked", launch, url)
        dock.add(button)
        return
    button = Gtk.Button()
    row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    row.set_size_request(116, -1)
    try:
        logo = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(assets / icon), 104, 104, True)
    except GLib.Error:
        logo = None
    if logo:
        image = Gtk.Image.new_from_pixbuf(logo)
        logos.append((image, logo))
        row.add(image)
    row.add(Gtk.Label(label=title))
    button.add(row)
    button.connect("clicked", launch, url)
    dock.add(button)

if preview or browser:
    shortcut("极影视", "video.png", "--app=http://127.0.0.1:20123/home/video/index")
    if preview or portal:
        shortcut("极音乐", "music.png", (portal or "") + "/apphome_music/music/home")
    shortcut("浏览器", "browser.png", "chrome://newtab/")
    if preview or portal:
        shortcut("极相册", "photos.png", (portal or "") + "/apphome_photoAlbum/album/photo")
    shortcut("退出预览" if preview else "客厅影院", "cinema.png", "")

def update(today="暂无", lowhigh="", tomorrow="暂无", tomorrow_range="", stamp=""):
    for widget, text in zip(fields, (today, lowhigh, tomorrow, tomorrow_range)):
        widget.set_text(text)
    credit.set_text(("天气 " + stamp + "   " if stamp else "") + "Open-Meteo · CAMS")

def update_air(value="暂无", color="#eeeeee", stamp=""):
    quality.set_markup(f'国标 AQI 估算   <span foreground="{color}">{value}</span> {stamp}')
    state["air"] = [value, color, stamp]

state = {}
published = None

def publish():
    global published
    state.update(date=date.get_text(), days=[w.get_text() for w in fields], credit=credit.get_text())
    if state != published:
        with (runtime / "conditions.tmp").open("w") as out:
            out.write("renderConditions(" + json.dumps(state) + ");")
        os.replace(runtime / "conditions.tmp", runtime / "conditions.js")
        published = state.copy()

def tick():
    now = datetime.now()
    clock.set_text(now.strftime("%H:%M:%S"))
    month.update(now.date())
    date.set_text(f'{now.month}月{now.day}日   星期{"一二三四五六日"[now.weekday()]}' + lunar(now.date()))
    if not preview:
        publish()
    children[:] = [p for p in children if p.poll() is None]
    if not preview:
        win.get_window().lower()
    return True

screen.connect("size-changed", position)
win.connect("destroy", Gtk.main_quit)
position()
win.show_all()
tick()
GLib.timeout_add_seconds(1, tick)
if preview:
    credit.set_text("预览模式 · 点任一应用退出 · 60 秒自动关闭")
    GLib.timeout_add_seconds(60, Gtk.main_quit)
else:
    threading.Thread(target=weather.run, args=(update,), daemon=True).start()
    threading.Thread(target=weather.run, args=(update_air, weather.air), daemon=True).start()
    if browser and "-nocursor" in subprocess.getoutput("ps -C Xorg -o args=").split():
        pointer = subprocess.Popen(["python3", "pointer.py", str(os.getpid())])
    if browser:
        children.append(subprocess.Popen(["python3", "controls.py", str(os.getpid())]))
Gtk.main()
