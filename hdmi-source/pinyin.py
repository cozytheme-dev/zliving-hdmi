import ctypes as c
from ctypes.util import find_library
from functools import lru_cache

@lru_cache(maxsize=1)
def table():
    name = find_library("icui18n") or "libicui18n.so.74"
    lib = c.CDLL(name)
    suffix = "_" + name.split(".")[-1]
    create = getattr(lib, "utrans_openU"+suffix)
    create.restype = c.c_void_p
    convert = getattr(lib, "utrans_transUChars"+suffix)
    err = c.c_int()
    transform = "Han-Latin; Latin-ASCII; Lower".encode("utf-16le")
    tr = c.c_void_p(create(transform, len(transform)//2, 0, None, 0, None, c.byref(err)))
    if not tr:
        return {}
    result = {}
    try:
        common = "的我你他她是在有了不和一中人国大天小看电影音乐视剧搜狗猫动儿童画片电视剧西游记新世界爱好中国说上上海杭州北京浙江美我门们时光你好学习视频"
        letters = common + bytes(b for n in range(0xb0,0xf8) for i in range(0xa1,0xff) for b in (n,i)).decode("gb2312","ignore")
        for ch in dict.fromkeys(letters):
            buf = c.create_string_buffer(64)
            buf.raw = ch.encode("utf-16le")
            n, end = c.c_int(1), c.c_int(1)
            convert(tr, buf, c.byref(n), 32, 0, c.byref(end), c.byref(err))
            key = buf.raw[:2*n.value].decode("utf-16le")
            if key.isascii() and key.isalpha():
                result[key] = result.get(key,"") + ch
    finally:
        getattr(lib,"utrans_close"+suffix)(tr)
    return result
