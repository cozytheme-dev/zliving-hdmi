import ctypes as c
import os
import sys
import time

x = c.CDLL("libX11.so.6")
ext = c.CDLL("libXext.so.6")
for fn in (x.XOpenDisplay, x.XPolygonRegion, x.XCreateRegion):
    fn.restype = c.c_void_p
d = c.c_void_p(x.XOpenDisplay(None))
if not d:
    sys.exit("No X display")
root = x.XDefaultRootWindow(d)
parent = int(sys.argv[1])

def arrow(base, color, points):
    points = [round(v * 0.68) for v in points]
    w = x.XCreateSimpleWindow(d, base, 0, 0, 24, 30, 0, 0, color)
    # Only override_redirect is read, so Openbox leaves the pointer unframed.
    attrs = (c.c_int * 64)(*([1] * 64))
    x.XChangeWindowAttributes(d, w, 1 << 9, attrs)
    coords = (c.c_short * len(points))(*points)
    shape = c.c_void_p(x.XPolygonRegion(coords, len(points)//2, 0))
    empty = c.c_void_p(x.XCreateRegion())
    ext.XShapeCombineRegion(d, w, 0, 0, 0, shape, 0)
    ext.XShapeCombineRegion(d, w, 2, 0, 0, empty, 0)
    x.XDestroyRegion(shape)
    x.XDestroyRegion(empty)
    return w

outer = arrow(root, 0x101010, [0,0, 0,36, 10,27, 17,42, 27,37, 20,23, 34,23])
inner = arrow(outer, 0xffffff, [3,6, 3,29, 11,22, 18,38, 23,36, 15,20, 25,20])
x.XStoreName(d, outer, b"HDMI Pointer")
x.XMapWindow(d, inner)
a, b = c.c_ulong(), c.c_ulong()
px, py, u, v, mask = (c.c_int() for _ in range(5))
args = [c.byref(i) for i in (a, b, px, py, u, v, mask)]
last = None
visible = False
while True:
    try:
        os.kill(parent, 0)
    except ProcessLookupError:
        break
    x.XQueryPointer(d, root, *args)
    pos = (px.value, py.value, mask.value)
    if pos != last:
        last = pos
        moved = time.monotonic()
        x.XMoveWindow(d, outer, px.value, py.value)
        x.XMapRaised(d, outer)
        visible = True
        x.XFlush(d)
    elif visible and time.monotonic() - moved > 6:
        x.XUnmapWindow(d, outer)
        x.XFlush(d)
        visible = False
    time.sleep(0.016 if visible else 0.05)
