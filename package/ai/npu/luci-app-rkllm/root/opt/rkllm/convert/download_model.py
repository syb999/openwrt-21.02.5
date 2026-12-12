#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 ModelScope（魔搭）下载模型到本地目录 —— 不依赖 huggingface_hub / SSL 状态。

为什么不用 hf-mirror：那台机器上 hf CLI 报
  [SSL: UNEXPECTED_EOF_WHILE_READING]
说明它的 TLS 通道有问题；这里直接用 urllib 打 ModelScope 的 HTTP API + curl 拉文件，
curl 支持断点续传、失败重试，比 python 的 SSL 稳。

用法：
    python3 download_model.py ./Qwen2.5-7B-Instruct
    MODEL=Qwen/Qwen2.5-3B-Instruct python3 download_model.py ./Qwen2.5-3B-Instruct
    python3 download_model.py --list          # 只看文件清单，不下载
"""
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request

MODEL = os.environ.get("MODEL", "Qwen/Qwen2.5-7B-Instruct")
API = "https://modelscope.cn/api/v1/models/{}/repo".format(MODEL)


def list_files():
    url = API + "/files?Revision=master&Root="
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    files = data["Data"]["Files"]
    seen, out = set(), []
    for f in files:
        p = f["Path"]
        if p in seen:
            continue
        seen.add(p)
        out.append((p, f.get("Size", 0), f.get("Type", "blob")))
    return out


def fetch(path, size, dest):
    if os.path.exists(dest) and size and os.path.getsize(dest) == size:
        print("skip  %-45s (已完整)" % path, flush=True)
        return
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    url = API + "?Revision=master&FilePath=" + urllib.parse.quote(path)
    print("get   %-45s %8.1f MB" % (path, size / 1e6), flush=True)
    # curl -C - 支持断点续传；-f 让 4xx/5xx 变非零退出
    rc = subprocess.call(["curl", "-fL", "-C", "-", "--retry", "5",
                          "--retry-delay", "2", "-o", dest, url])
    if rc != 0:
        raise SystemExit("下载失败: %s (curl rc=%d)" % (path, rc))
    if size and os.path.getsize(dest) != size:
        raise SystemExit("大小不对: %s 期望 %d 实际 %d" %
                         (path, size, os.path.getsize(dest)))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    lst = "--list" in sys.argv
    dest_dir = args[0] if args else "./Qwen2.5-7B-Instruct"

    only = os.environ.get("ONLY", "").strip()
    files = list_files()
    if only:
        pats = [x.strip().lower() for x in only.split(",") if x.strip()]
        files = [f for f in files if any(p in f[0].lower() for p in pats)]
        if not files:
            raise SystemExit("ONLY=%r 没匹配到任何文件，用 --list 看清单" % only)
    total = sum(s for _, s, t in files if t != "tree")
    print("模型 %s：%d 个文件，合计 %.2f GB" % (MODEL, len(files), total / 1e9))
    if lst:
        for p, s, _ in files:
            print("%10.2f MB  %s" % (s / 1e6, p))
        return

    for p, s, t in files:
        if t == "tree":
            continue
        fetch(p, s, os.path.join(dest_dir, p))

    print("\n完成 → %s" % os.path.abspath(dest_dir))
    for name in ("config.json", "tokenizer_config.json", "generation_config.json"):
        f = os.path.join(dest_dir, name)
        if not os.path.exists(f):
            print("!! 缺 %s，检查是不是下全了" % name)


if __name__ == "__main__":
    main()
