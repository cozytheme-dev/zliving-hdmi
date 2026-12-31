"""Format the Shanghai civil date with the NAS system ICU calendar."""
import ctypes as c
from ctypes.util import find_library
from functools import lru_cache
from datetime import datetime, time, timezone, timedelta


@lru_cache(maxsize=2)
def lunar(day):
    try:
        name = find_library("icui18n") or "libicui18n.so.74"
        lib = c.CDLL(name)
        suffix = "_" + name.rsplit(".", 1)[-1]
        create = getattr(lib, "udat_open" + suffix)
        create.restype = c.c_void_p
        render = getattr(lib, "udat_format" + suffix)
        close = getattr(lib, "udat_close" + suffix)
        err = c.c_int32()
        zone = "Asia/Shanghai".encode("utf-16le")
        pattern = "MMMM|d".encode("utf-16le")
        fmt = c.c_void_p(create(-2, -2, b"zh_CN@calendar=chinese", zone,
                               len(zone)//2, pattern, len(pattern)//2, c.byref(err)))
        if not fmt:
            return ""
        try:
            noon = datetime.combine(day, time(12), timezone(timedelta(hours=8)))
            buf = c.create_string_buffer(128)
            n = render(fmt, c.c_double(noon.timestamp()*1000), buf, 64, None, c.byref(err))
            if err.value > 0:
                return ""
            month, number = buf.raw[:2*n].decode("utf-16le").split("|")
        finally:
            close(fmt)
        d = int(number)
        digits = "一二三四五六七八九十"
        text = {10:"初十", 20:"二十", 30:"三十"}.get(d)
        if not text:
            text = "初十廿"[d//10] + digits[d%10-1]
        return "   农历" + month + text
    except (AttributeError, ValueError, IndexError, OSError):
        return ""
