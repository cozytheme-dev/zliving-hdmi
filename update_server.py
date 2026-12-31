"""Serve an immutable, validated update snapshot on loopback or export it to OSS."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import ssl
import stat
import sys
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import updates as u


def read(path, limit):
    info = path.lstat()
    if (path.resolve() != path.absolute() or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or not 0 < info.st_size <= limit):
        raise ValueError("更新对象不是受信普通文件或长度越界")
    with path.open("rb") as fp:
        data = fp.read(limit + 1)
    if len(data) != info.st_size:
        raise ValueError("发布文件读取期间发生变化")
    return data


def snapshot(folder):
    raw = read(folder / "stable.json", 4096)
    u.parse(raw, u.CURRENT)
    result = {u.FEED: raw}
    item = json.loads(raw)["release"]
    if item:
        # Validate the declared route even if this server is running an older client.
        _, target = u.parse(raw, item["from_version"])
        name = target["sha256"] + ".pyz"
        body = read(folder / name, target["size"])
        if len(body) != target["size"] or u.sha(body) != target["sha256"]:
            raise ValueError("清单与实际更新包不符")
        result["/releases/" + name] = body
    return result


def export(objects, output):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for path, body in sorted(objects.items()):
            archive.writestr(zipfile.ZipInfo(path[1:]), body)
    data = buf.getvalue()
    if os.path.lexists(output):
        if read(output, len(data)) != data:
            raise ValueError("已有导出不同，不覆盖")
    else:
        with output.open("xb") as stream:
            stream.write(data)
    return u.sha(data)


def server(objects, port, context=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.serve(False)

        def do_GET(self):
            self.serve(True)

        def serve(self, send):
            if self.path not in objects:
                self.send_error(404)
                return
            data = objects[self.path]
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if self.path == u.FEED
                             else "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if send:
                self.wfile.write(data)

    class Local(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError)):
                super().handle_error(request, client_address)

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(10)
            if context:
                conn = context.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
            return conn, addr

    return Local(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--tls", nargs=2, metavar=("CERT", "KEY"))
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("请使用普通账号")
    files = snapshot(args.folder)
    print("stable.json SHA-256:", u.sha(files[u.FEED]))
    if args.export:
        print("ZIP SHA-256:", export(files, args.export))
        return
    ctx = None
    if args.tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*args.tls)
    with server(files, args.port, ctx) as service:
        scheme = "https" if ctx else "http"
        print(f"{scheme}://127.0.0.1:{service.server_port}{u.FEED}", flush=True)
        service.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RecursionError) as exc:
        sys.exit("更新服务未启动：" + str(exc))
