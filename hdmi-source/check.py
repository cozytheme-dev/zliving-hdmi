"""Read-only desktop preflight. Run with python3 -B check.py from the extracted folder."""
import os
import sys
import platform
import shutil
from pathlib import Path
from ctypes.util import find_library

missing = []
def show(name, ok, required=False):
    print(("OK   " if ok else "缺少 " if required else "选配 ") + name)
    if required and not ok:
        missing.append(name)

os.chdir(Path(__file__).resolve().parent)
if platform.system() != "Linux" or os.geteuid() == 0:
    sys.exit("请在极空间 Linux 上用普通桌面账号运行，不用 sudo。")
sys.path.insert(0, str(Path("vendor").resolve()))
show("Python >= 3.9", sys.version_info >= (3, 9), True)
show("x86_64（原机架构）", platform.machine() == "x86_64")
try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gdk, GdkPixbuf
    show("GTK 3 / GdkPixbuf", True, True)
    show("当前账号可打开显示会话", Gdk.Display.get_default() is not None, True)
except (ImportError, ValueError, RuntimeError):
    show("GTK 3 / GdkPixbuf", False, True)
try:
    sys.path.insert(0, str(Path("lunar150.zip").resolve()))
    from lunar_python import Solar
    from lunar_python.util import HolidayUtil
    Solar.fromYmd(2026,1,1).getLunar()
    show("lunar_python", True, True)
except (ImportError, ValueError, AttributeError):
    show("lunar_python", False, True)
for name in ("desktop.py","weather.py","monthview.py","lunar.py"):
    show(name, Path(name).is_file(), True)
for name in ("curl","xrandr","dbus-run-session","pactl","ffprobe"):
    show(name, bool(shutil.which(name)))
show("Chrome", os.access("stable/opt/google/chrome/chrome",os.X_OK))
for name in ("icui18n","X11","Xtst","atspi","Xext"):
    show(name, bool(find_library(name)))
show("原机 VLC 库路径", Path("/var/appstore/pkg/HDMI/xnasplayer/lib/libvlc.so.12").is_file())
if missing:
    sys.exit("请先处理缺少项，暂不试开。")
print("桌面预检通过，不代表浏览器、音频或播放器已就绪。")
