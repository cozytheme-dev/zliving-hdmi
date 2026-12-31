import ctypes as c

lib = c.CDLL("libatspi.so.0")
ptr = c.c_void_p
def bind(name, result, *args):
    fn = getattr(lib, "atspi_" + name)
    fn.argtypes = args
    fn.restype = result
    return fn

role = bind("accessible_get_role_name", ptr, ptr, ptr)
document = bind("accessible_get_document_iface", ptr, ptr)
child = bind("accessible_get_child_at_index", ptr, ptr, c.c_int, ptr)
count = bind("accessible_get_child_count", c.c_int, ptr, ptr)
unref = c.CDLL("libgobject-2.0.so.0").g_object_unref
unref.argtypes = [ptr]
free = c.CDLL("libglib-2.0.so.0").g_free
free.argtypes = [ptr]
def string(p):
    if not p:
        return ""
    try:
        return c.string_at(p).decode("utf-8", "replace")
    finally:
        free(p)

class Event(c.Structure):
    _fields_ = [("name", c.c_char_p), ("source", ptr), ("detail", c.c_int)]

callback = c.CFUNCTYPE(None, c.POINTER(Event), ptr)
def watch(change, check_login=None):
    from gi.repository import GLib
    lib.atspi_init()
    def empty(node, depth=0):
        # Only check structural roles, never names, values or keystrokes.
        if depth > 8 or count(node, None) > 6:
            return False
        for i in range(count(node, None)):
            item = child(node, i, None)
            if item:
                try:
                    if string(role(item, None)) not in ("section","panel","filler","grouping","unknown","redundant object") or not empty(item, depth+1):
                        return False
                finally:
                    unref(item)
        return True

    def check(doc):
        try:
            if count(doc,None) >= 0 and empty(doc):
                check_login()
        finally:
            unref(doc)
        return False

    @callback
    def handle(event, data):
        e = event.contents
        if not e.detail and not e.name.startswith(b"document:"):
            return
        kind = string(role(e.source, None))
        if check_login and kind == "document web":
            doc = document(e.source)
            if doc:
                GLib.timeout_add(2200, check, doc)
        if e.detail and e.name.startswith(b"object:"):
            change(kind)
    listener = bind("event_listener_new", ptr, callback, ptr, ptr)(handle, None, None)
    register = bind("event_listener_register", c.c_int, ptr, c.c_char_p, ptr)
    for name in [b"object:state-changed:focused", b"document:load-complete"]:
        register(listener, name, None)
    return handle, listener
