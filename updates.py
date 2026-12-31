"""Unprivileged release discovery and quarantine. Never runs the downloaded program."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import stat
import tempfile
import time

HOST = "zliving.cn"
FEED = "/releases/stable.json"
PRODUCT = "ZLiving.Z4ProPlus.x86_64"
CURRENT = "0.3.0-dev"
MAX_PACKAGE = 8 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def version(value, stable=False):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){2}(?:-dev)?", value, re.ASCII):
        raise ValueError("版本号异常")
    main, _, suffix = value.partition("-")
    if stable and suffix:
        raise ValueError("稳定通道不接受开发版")
    return (*map(int, main.split(".")), not suffix)


def get(path, limit):
    # A single origin; no automatic redirects, persistent sessions or credentials.
    conn = http.client.HTTPSConnection(HOST, timeout=10, context=ssl.create_default_context())
    try:
        conn.request("GET", path, headers={"Cache-Control": "no-cache"})
        response = conn.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
            raise ValueError("更新通道不可用，保留当前版本")
        if response.length is not None and response.length > limit:
            raise ValueError("文件过大")
        data = response.read(limit + 1)
        if not data or len(data) > limit or response.length not in (None, 0):
            raise ValueError("文件为空、过大或不完整")
        return data
    finally:
        conn.close()


def unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("清单字段重复")
    return dict(pairs)


def parse(data, current):
    if len(data) > 4096:
        raise ValueError("清单过大")
    local = version(current)
    entry = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(entry, dict) or set(entry) != {"product", "channel", "release"} or (
            entry["product"] != PRODUCT or entry["channel"] != "stable"):
        raise ValueError("更新通道或设备不匹配")
    item = entry["release"]
    if item is None:
        return "未开放稳定版", None
    if (not isinstance(item, dict) or set(item) != {"version", "sha256", "size", "from_version"}
            or not isinstance(item["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", item["sha256"])
            or type(item["size"]) is not int or not 0 < item["size"] <= MAX_PACKAGE):
        raise ValueError("更新包信息异常")
    target = version(item["version"], stable=True)
    if version(item["from_version"]) >= target:
        raise ValueError("升级路径无效")
    if target <= local:
        return "没有更高版本", None
    if item["from_version"] != current:
        return "当前版本不在本次升级范围", None
    return "发现候选版本 " + item["version"], item


def check(current, trusted=None, folder=None):
    version(current)
    raw = get(FEED, 4096)
    if trusted is not None and sha(raw) != trusted:
        raise ValueError("与独立发布记录中的清单摘要不一致")
    state, item = parse(raw, current)
    if trusted is None:
        return state + "。仅供提示，未下载程序。"
    if not item:
        raise ValueError(state)
    # Require a private, existing destination outside the privileged program store.
    folder = folder.absolute()
    info = folder.lstat()
    if (folder != folder.resolve() or not stat.S_ISDIR(info.st_mode) or
            info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("请使用本人独占的暂存目录")
    name = item["sha256"] + ".pyz"
    dest = folder / name
    if os.path.lexists(dest):
        raise ValueError("同名文件已存在，未覆盖")
    body = get("/releases/" + name, item["size"])
    if len(body) != item["size"] or sha(body) != item["sha256"]:
        raise ValueError("程序大小或摘要不符")
    with tempfile.NamedTemporaryFile(dir=folder) as temp:
        temp.write(body)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, dest)
    return state + "，已核对并暂存 " + name + "。未执行，仍需受信交付及维护审批。"


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--current", default=CURRENT, help="本地已核验版本，不自动探测设备")
    parser.add_argument("--watch", action="store_true", help="前台每 24 小时只读检查")
    parser.add_argument("--manifest-sha256", help="独立可信渠道提供的发布清单摘要")
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("请勿使用管理员权限")
    if (args.manifest_sha256 is None) != (args.cache is None) or (args.watch and args.cache):
        parser.error("仅单次检查可同时指定受信清单摘要和暂存目录")
    while True:
        try:
            print(check(args.current, args.manifest_sha256, args.cache), flush=True)
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            print("检查未完成：请核对通道、版本、摘要和目录；未执行安装。", flush=True)
            if not args.watch:
                return 1
        if not args.watch:
            return 0
        time.sleep(86400)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
