#!/usr/bin/env python3
"""小说 → 分镜脚本（本机 llama.cpp / rkllm，OpenAI 兼容接口）

严格管控每次送模型的字数：按段落切成 chunk（上限 --chunk-chars），
每次只送一个 chunk，输出限 max_tokens；可断点续跑（next_chunk 记在 json 里）。

用法: novel.py --id <novelid>
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import uuid

NDIR = "/etc/aivideo/novels"
PROMPT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "novel_prompt.txt")
SYS = """严格按下面模板输出 {n} 个镜头，每个镜头 4 行，镜头之间用单独一行 --- 分隔。
标题必须是具体画面内容（例如“雨中负剑”“石门自开”），不要只写“镜头1”这种占位。
不要解释，不要额外说明，不要输出"画面描述"这四个字，不要输出 JSON。

# 镜头1 四字标题
@ratio 16:9
@duration 5
一句话画面描述（主体+动作+镜头运动+光线）

---
# 镜头2 四字标题
@ratio 16:9
@duration 5
一句话画面描述（主体+动作+镜头运动+光线）

---
# 镜头3 四字标题
@ratio 16:9
@duration 5
一句话画面描述（主体+动作+镜头运动+光线）"""


def uci_get(key, default=""):
    try:
        v = subprocess.check_output(["uci", "-q", "get", "aivideo." + key],
                                    stderr=subprocess.DEVNULL).decode().strip()
        return v or default
    except Exception:
        return default


def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def chunks_of(text, limit):
    """按自然段拼块，单块不超过 limit 字；超长段落硬切。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\r\n\s*\r\n", text) if p.strip()]
    if not paras:
        paras = [text.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:limit])
            p = p[limit:]
        if not p:
            continue
        if len(cur) + len(p) + 1 <= limit:
            cur = (cur + "\n" + p).strip()
        else:
            if cur:
                out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return [c for c in out if c]


def load_sys(shots_want):
    try:
        with open(PROMPT_FILE, encoding="utf-8") as f:
            t = f.read()
        if "{n}" in t:
            return t.replace("{n}", str(shots_want))
        return t
    except Exception:
        return SYS.format(n=shots_want)


def llm(prompt, host, port, model, keyfile, max_tokens, timeout, shots_want=3):
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": load_sys(shots_want)},
                     {"role": "user", "content": prompt}],
        "temperature": 0.8, "max_tokens": max_tokens, "stream": False,
    }, ensure_ascii=False).encode()
    req = urllib.request.Request("http://%s:%s/v1/chat/completions" % (host, port),
                                 data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if keyfile and os.path.exists(keyfile):
        with open(keyfile) as f:
            req.add_header("Authorization", "Bearer " + f.read().strip())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    return (d.get("choices") or [{}])[0].get("message", {}).get("content", "")


def parse_shots(text):
    shots = []
    for block in re.split(r"^\s*---+\s*$", text or "", flags=re.M):
        title, ratio, dur, body = "", "16:9", 5, []
        for line in block.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("#"):
                if not title and not body:
                    title = s.lstrip("#").strip()
                continue
            low = s.lower()
            if low.startswith("@ratio"):
                parts = s.split()
                if len(parts) > 1:
                    ratio = parts[1]
                continue
            if low.startswith("@duration"):
                m = re.search(r"\d+", s)
                if m:
                    dur = int(m.group(0))
                continue
            if s.startswith("画面描述"):
                s = s[4:].lstrip("：: ")
            body.append(s)
        if body:
            shots.append({"title": title, "ratio": ratio, "duration": dur,
                          "prompt": " ".join(body)})
    return shots


def norm(shots, start=0):
    lines = []
    for i, s in enumerate(shots, start + 1):
        t = (s.get("title") or "").strip()
        t = re.sub(r"^镜头\s*\d+\s*", "", t).strip()
        if not t or re.fullmatch(r"镜头\s*\d*", t):
            base = re.sub(r"[，。！？、,.!?\s]", "", s.get("prompt") or "")
            t = base[:6] or ("镜头%d" % i)
        lines.append("# %d %s" % (i, t))
        lines.append("@ratio %s" % (s["ratio"] if s["ratio"] in
                                    ("16:9", "9:16", "1:1", "4:3", "21:9") else "16:9"))
        lines.append("@duration %d" % (5 if s["duration"] not in (5, 10) else s["duration"]))
        lines.append(s["prompt"])
        lines.append("---")
    out = "\n".join(lines)
    return out[:-4] if out.endswith("\n---") else out


def main():
    nid = None
    for i, a in enumerate(sys.argv):
        if a == "--id" and i + 1 < len(sys.argv):
            nid = sys.argv[i + 1]
    if not nid:
        print(json.dumps({"ok": 0, "error": "缺少 --id"}))
        return 1
    txt_p = os.path.join(NDIR, nid + ".txt")
    js_p = os.path.join(NDIR, nid + ".json")
    sc_p = os.path.join(NDIR, nid + ".script")

    meta = load_json(js_p, {})
    if not meta:
        print(json.dumps({"ok": 0, "error": "小说不存在"}))
        return 1
    with open(txt_p, encoding="utf-8") as f:
        text = f.read()

    limit = int(meta.get("chunk_chars") or 800)
    spc = int(meta.get("shots_per_chunk") or 8)
    max_shots = int(meta.get("max_shots") or 400)
    host = uci_get("llm.host", "127.0.0.1")
    port = uci_get("llm.port", "8095")
    model = uci_get("llm.model", "")
    keyfile = uci_get("llm.key_file", "")
    mt = min(int(uci_get("llm.max_tokens", "900")), max(360, spc * 180))
    tmo = int(uci_get("llm.timeout", "1200"))

    if not model:
        try:
            with urllib.request.urlopen("http://%s:%s/v1/models" % (host, port), timeout=5) as r:
                model = (json.loads(r.read().decode())["data"][0]["id"])
        except Exception:
            model = "qwen3-4b_w4a16_rk3576"

    ch = chunks_of(text, limit)
    meta["total_chunks"] = len(ch)
    meta["state"] = "running"
    save_json(js_p, meta)

    done = 0
    for idx in range(int(meta.get("next_chunk") or 0), len(ch)):
        shots_now = int(meta.get("shots") or 0)
        if shots_now >= max_shots:
            meta["note"] = "已达到总镜头上限 %d" % max_shots
            break
        piece = ch[idx]
        prompt = ("小说片段（第 %d/%d 段，共 %d 字）：\n%s\n\n"
                  "请严格按系统模板输出约 %d 个镜头，每个镜头 70~110 字，"
                  "写清主体、动作、环境、镜头运动和光影风格，同一人物外貌服装保持一致。"
                  % (idx + 1, len(ch), len(piece), piece, spc))
        shots = []
        try:
            out = llm(prompt, host, port, model, keyfile, mt, tmo, spc)
            shots = parse_shots(out)
            if len(shots) < max(1, spc // 2):
                strict = (prompt + "\n\n注意：上一版格式不符合要求。必须输出 " + str(spc) +
                          " 段，每段第一行形如 '# 镜头3 标题'，四行一组，段与段之间单独一行 ---；"
                          "每段画面描述不少于 60 个汉字，写清主体、动作、环境、镜头运动、光影和风格。")
                out2 = llm(strict, host, port, model, keyfile, mt, tmo, spc)
                s2 = parse_shots(out2)
                if len(s2) >= len(shots):
                    out, shots = out2, s2
        except Exception as e:
            meta["state"] = "error"
            meta["error"] = "第 %d 段调用模型失败: %s" % (idx + 1, str(e)[:120])
            meta["next_chunk"] = idx
            save_json(js_p, meta)
            print(json.dumps({"ok": 0, "error": meta["error"]}))
            return 1
        if not shots:
            meta["next_chunk"] = idx + 1
            meta["empty_chunks"] = int(meta.get("empty_chunks") or 0) + 1
            save_json(js_p, meta)
            continue
        prev_shots = int(meta.get("shots") or 0)
        with open(sc_p, "a", encoding="utf-8") as f:
            f.write(("\n---\n" if os.path.getsize(sc_p) > 0 else "") + norm(shots, prev_shots))
        meta["next_chunk"] = idx + 1
        meta["shots"] = shots_now + len(shots)
        save_json(js_p, meta)
        done += 1

    shots_total = int(meta.get("shots") or 0)
    meta["state"] = "done" if int(meta.get("next_chunk") or 0) >= len(ch) else "partial"
    meta["finished"] = int(time.time())
    meta["seconds_total"] = shots_total * 5
    save_json(js_p, meta)
    print(json.dumps({"ok": 1, "shots": shots_total, "chunks_done": done,
                      "total_chunks": len(ch), "seconds": shots_total * 5,
                      "script": sc_p}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
