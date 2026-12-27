#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""matting.py —— 图片抠图（透明背景 PNG）

用法:
    matting.py <输入图片> <输出.png> [ai|color|auto] [trim=0|1]

ai    : U2NetP RKNPU 推理（模型 /opt/llama/matting/u2netp_rk3566.rknn，
        推理程序 /opt/llama/matting/matting_rknn，走 /opt/glibc loader）。
color : 纯 CPU 的“边缘取样 + 连通区域泛洪”抠图，适合理想纯色/简单背景；
        作为 AI 不可用时的兜底，也可显式指定。
auto  : 默认，优先 ai，失败时退回 color。

输出始终是 RGBA PNG：透明背景 + 原始主体。trim=1 时按 alpha 包围盒裁掉四周空白。
"""
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageFilter, ImageOps

WORK_ROOT = "/tmp/llama_agent"
MODEL_DIR = "/opt/llama/matting"
MODEL = os.path.join(MODEL_DIR, "u2netp_rk3566.rknn")
HELPER = os.path.join(MODEL_DIR, "matting_rknn")
GLIBC_LOADER = "/opt/glibc/ld-linux-aarch64.so.1"
MAX_SIDE = 4096


def _lanczos():
    return getattr(Image, "Resampling", Image).LANCZOS


def _open_rgb(path):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode == "RGBA":
        # 已有透明通道的图：铺到白底再抠（避免透明像素变黑影响模型）
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    if im.mode == "LA":
        return im.convert("RGB")
    return im.convert("RGB")


def _fit_max_side(im, max_side=MAX_SIDE):
    w, h = im.size
    m = max(w, h)
    if m <= max_side:
        return im
    s = float(max_side) / m
    return im.resize((max(1, int(round(w * s))), max(1, int(round(h * s)))), _lanczos())


def _ai_available():
    return (os.path.isfile(MODEL) and os.access(HELPER, os.X_OK)
            and os.access(GLIBC_LOADER, os.X_OK)
            and os.access("/opt/glibc/libc.so.6", os.R_OK))


def _predict_ai(im):
    """返回与原图同尺寸的 L 模式 alpha 图；失败抛 RuntimeError。"""
    if not _ai_available():
        raise RuntimeError("缺少 AI 抠图模型/程序（/opt/llama/matting）")

    # U2NetP 固定 320x320。rembg 的做法是先把像素除以全图最大值，再按
    # ImageNet mean/std 归一化；RKNN 模型里已经写入了 mean/std，这里只需
    # 把原图缩到 320x320，并把整体缩放到最大值=255，量化成 UINT8 送进去。
    im320 = im.resize((320, 320), _lanczos())
    px = np.asarray(im320).astype(np.float32)
    mx = max(float(px.max()), 1e-6)
    u = np.clip(np.rint(px * (255.0 / mx)), 0, 255).astype(np.uint8)

    tmp = tempfile.mkdtemp(prefix="matting_", dir="/tmp")
    try:
        in_path = os.path.join(tmp, "in.rgb")
        out_path = os.path.join(tmp, "out.f32")
        with open(in_path, "wb") as f:
            f.write(u.tobytes())
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = "/opt/glibc:/opt/rknpu"
        cmd = [GLIBC_LOADER, HELPER, MODEL, in_path, out_path]
        try:
            p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=90)
        except subprocess.TimeoutExpired:
            raise RuntimeError("NPU 抠图推理超时")
        if p.returncode != 0:
            err = (p.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError("NPU 抠图失败: " + (err[:300] or ("退出码 %d" % p.returncode)))
        if not os.path.isfile(out_path) or os.path.getsize(out_path) != 320 * 320 * 4:
            raise RuntimeError("NPU 抠图输出异常")
        pred = np.fromfile(out_path, dtype=np.float32).reshape((320, 320))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not np.all(np.isfinite(pred)):
        pred = np.nan_to_num(pred, nan=0.0, posinf=1.0, neginf=0.0)
    pred = np.clip(pred, 0.0, 1.0)
    ma, mi = float(pred.max()), float(pred.min())
    # rembg 的 stretch_probabilities：模型认为没有主体（整幅都很低）时不要
    # 硬拉伸，否则会把噪点变成不透明。
    if not (mi >= 0.0 and ma < 0.1):
        pred = (pred - mi) / max(ma - mi, 1e-6)
    pred = np.clip(pred, 0.0, 1.0)
    alpha = Image.fromarray((pred * 255.0 + 0.5).astype(np.uint8), mode="L")
    return alpha.resize(im.size, _lanczos())


def _dilate4(mask):
    p = np.pad(mask, 1, mode="constant", constant_values=False)
    return p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]


def _predict_color(im, tolerance=30):
    """边缘取样 + 连通泛洪的纯 CPU 抠图（适合纯色/简单背景）。"""
    work = im
    w, h = im.size
    s = min(1.0, 480.0 / max(w, h))
    if s < 1.0:
        work = im.resize((max(1, int(w * s)), max(1, int(h * s))), _lanczos())
    a = np.asarray(work).astype(np.float32)
    H, W, _ = a.shape

    bw = max(2, int(round(min(W, H) * 0.02)))
    border = np.concatenate([
        a[:bw, :, :].reshape(-1, 3),
        a[-bw:, :, :].reshape(-1, 3),
        a[:, :bw, :].reshape(-1, 3),
        a[:, -bw:, :].reshape(-1, 3),
    ], axis=0)
    # 在边缘像素里聚类出最多 5 个代表色（按 32 级粗量化频次挑中心）
    q = (border // 32).astype(np.int32)
    keys = q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]
    uniq, cnt = np.unique(keys, return_counts=True)
    order = np.argsort(-cnt)[:5]
    reps = []
    for oi in order:
        sel = border[keys == uniq[oi]]
        reps.append(sel.mean(axis=0))
    reps.append(np.median(border, axis=0))
    reps = np.stack(reps, axis=0).astype(np.float32)   # K x 3

    # 逐代表色算最短距离
    flat = a.reshape(-1, 3)
    thr = float(18 + max(0, tolerance) * 0.85)
    dmin = np.full((flat.shape[0],), 1e9, dtype=np.float32)
    for c in reps:
        d = flat - c
        d = np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1] + d[:, 2] * d[:, 2])
        np.minimum(dmin, d, out=dmin)
    cand = (dmin <= thr).reshape(H, W)

    seeds = np.zeros((H, W), dtype=bool)
    seeds[0, :] = True
    seeds[-1, :] = True
    seeds[:, 0] = True
    seeds[:, -1] = True
    reach = seeds & cand
    # 从四周泛洪（每次膨胀一圈，限制在 cand 里）
    for _ in range(H + W + 4):
        nxt = _dilate4(reach) & cand
        if np.array_equal(nxt, reach):
            break
        reach = nxt

    fg = ~reach
    cov = float(fg.mean())
    if cov < 0.005:
        raise RuntimeError("没有识别到前景主体（背景可能太复杂，建议用 AI 模式）")
    if cov > 0.995:
        raise RuntimeError("几乎没有识别到背景（可调高容差，或改用 AI 模式）")

    alpha = Image.fromarray((fg.astype(np.uint8) * 255), mode="L")
    # 轻微羽化，避免锯齿；但不把主体边缘传得太软
    alpha = alpha.filter(ImageFilter.GaussianBlur(radius=0.8))
    if work.size != im.size:
        alpha = alpha.resize(im.size, _lanczos())
    return alpha


def _trim(im, alpha, margin_frac=0.02):
    data = np.asarray(alpha)
    ys, xs = np.where(data > 16)
    if xs.size == 0:
        return im, alpha
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    m = int(round(max(x1 - x0, y1 - y0) * margin_frac)) + 2
    x0 = max(0, x0 - m); y0 = max(0, y0 - m)
    x1 = min(im.width, x1 + m); y1 = min(im.height, y1 + m)
    if x1 <= x0 or y1 <= y0:
        return im, alpha
    return im.crop((x0, y0, x1, y1)), alpha.crop((x0, y0, x1, y1))


def main(argv):
    if len(argv) < 3:
        sys.stderr.write("用法: matting.py 输入图片 输出.png [ai|color|auto] [trim=0|1]\n")
        return 2
    in_path, out_path = argv[1], argv[2]
    mode = (argv[3] if len(argv) > 3 else "auto").lower()
    trim = 0
    if len(argv) > 4:
        try:
            trim = 1 if int(float(argv[4])) else 0
        except Exception:
            trim = 0
    if mode in ("matting", "npu", ""):
        mode = "ai"
    if mode not in ("ai", "color", "auto"):
        mode = "auto"
    if not os.path.isfile(in_path):
        sys.stderr.write("输入图片不存在: %s\n" % in_path)
        return 2

    try:
        im = _fit_max_side(_open_rgb(in_path))
    except Exception as e:
        sys.stderr.write("读图失败（支持 jpg/png/bmp/webp）: %s\n" % e)
        return 3

    used = mode
    err_ai = None
    alpha = None
    if mode in ("ai", "auto") and _ai_available():
        try:
            alpha = _predict_ai(im)
            used = "ai"
        except Exception as e:
            err_ai = str(e)
            if mode == "ai":
                sys.stderr.write("AI 抠图失败: %s\n" % err_ai)
                return 4
    elif mode == "ai":
        err_ai = "缺少 AI 抠图模型或推理程序（/opt/llama/matting）"
        sys.stderr.write(err_ai + "\n")
        return 4

    if alpha is None:
        try:
            alpha = _predict_color(im, tolerance=30)
            used = "color"
        except Exception as e:
            if err_ai:
                sys.stderr.write("AI 抠图失败: %s；简单模式也失败: %s\n" % (err_ai, e))
            else:
                sys.stderr.write("%s\n" % e)
            return 5

    if trim:
        im, alpha = _trim(im, alpha)

    rgba = im.convert("RGB").convert("RGBA")
    rgba.putalpha(alpha)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    try:
        rgba.save(out_path, "PNG", compress_level=6)
    except Exception as e:
        sys.stderr.write("保存 PNG 失败: %s\n" % e)
        return 6

    a = np.asarray(alpha)
    cov = float((a > 128).mean())
    sys.stdout.write("mode=%s coverage=%.3f size=%dx%d\n" % (used, cov, rgba.width, rgba.height))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
