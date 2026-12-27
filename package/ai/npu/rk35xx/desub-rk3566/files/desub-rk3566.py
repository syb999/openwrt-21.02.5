#!/usr/bin/env python3
"""Video subtitle removal on rk3566: MI-GAN on the NPU + ffmpeg pipe.

  python3 desub_npu.py in.mp4 out.mp4 [--white 190] [--band 0.70]
                      [--model M] [--bin B] [--ffmpeg /usr/bin/ffmpeg-rkrga]

Frames go through: decode -> text mask (bbox in the bottom band) -> 512x512
MI-GAN inference (rknn) -> paste only the repaired box -> encode.
"""
import argparse
import atexit
import collections
import os
import queue
import threading
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

SZ = 512


_RCACHE = {}


def _idx(ih, iw, h, w):
    key = (ih, iw, h, w)
    c = _RCACHE.get(key)
    if c is None:
        ys = (np.arange(h) + 0.5) * (ih / float(h)) - 0.5
        xs = (np.arange(w) + 0.5) * (iw / float(w)) - 0.5
        y0 = np.clip(np.floor(ys).astype(np.int32), 0, ih - 1)
        x0 = np.clip(np.floor(xs).astype(np.int32), 0, iw - 1)
        c = (y0, np.clip(y0 + 1, 0, ih - 1), np.clip(ys - y0, 0, 1).astype(np.float32),
             x0, np.clip(x0 + 1, 0, iw - 1), np.clip(xs - x0, 0, 1).astype(np.float32))
        _RCACHE[key] = c
    return c


def resize_f(img, w, h):
    """float 版双线性缩放（背景估计用）。就地乘加，减少临时数组。"""
    ih, iw = img.shape[:2]
    y0, y1, wy, x0, x1, wx = _idx(ih, iw, h, w)
    a = img if img.dtype == np.float32 else img.astype(np.float32)
    wy0 = 1.0 - wy
    v = a[y0]
    v *= wy0[:, None, None]
    t = a[y1]
    t *= wy[:, None, None]
    v += t
    wx0 = 1.0 - wx
    out = v[:, x0]
    out *= wx0[None, :, None]
    t = v[:, x1]
    t *= wx[None, :, None]
    out += t
    return out


def resize_nn(img, w, h):
    """Nearest-neighbour resize (uint8 mask/detection path); much faster than bilinear."""
    ih, iw = img.shape[:2]
    key = ('nn', ih, iw, h, w)
    c = _RCACHE.get(key)
    if c is None:
        ys = np.clip(((np.arange(h) + 0.5) * ih / float(h)).astype(np.int32), 0, ih - 1)
        xs = np.clip(((np.arange(w) + 0.5) * iw / float(w)).astype(np.int32), 0, iw - 1)
        c = (ys, xs)
        _RCACHE[key] = c
    ys, xs = c
    return img[ys][:, xs]


def resize(img, w, h):
    """Bilinear resize, HxWxC uint8 -> hxwC uint8（可分离两趟 + 索引缓存）。

    原始版本对每个输出像素做 4 次全图 gather（0.11s/次）；
    这里先纵向插值再横向，并把索引/权重按尺寸缓存，降到 ~0.03s。
    """
    return np.clip(resize_f(img.astype(np.float32), w, h) + 0.5, 0, 255).astype(np.uint8)


def box_blur(g, r):
    """Integral-image box blur. 用两段一维索引代替 np.ix_（省掉 meshgrid，快 3~4 倍）。"""
    g = g.astype(np.float32)
    h, w = g.shape
    gi = np.zeros((h + 1, w + 1), np.float32)
    gi[1:, 1:] = np.cumsum(np.cumsum(g, 0), 1)
    y0 = np.clip(np.arange(h) - r, 0, h)
    y1 = np.clip(np.arange(h) + r + 1, 0, h)
    x0 = np.clip(np.arange(w) - r, 0, w)
    x1 = np.clip(np.arange(w) + r + 1, 0, w)
    s = (gi[y1][:, x1] - gi[y0][:, x1]) - (gi[y1][:, x0] - gi[y0][:, x0])
    n = ((y1 - y0)[:, None] * (x1 - x0)[None, :]).astype(np.float32)
    return s / n


def text_mask_lc(rgb, band_frac, contrast=30, radius=12):
    """Local-contrast (white top-hat) text mask.

    字幕是"比紧邻背景亮一截"的笔划；用绝对亮度阈值会把画面里本来就亮的
    东西（金币、白衣服、天空）也选进去，结果整片场景被重绘。
    用 gray - box_blur(gray) 只留下比周围亮的细节。

    但只比亮度时，白字落在亮黄色/青色/浅色背景上（亮度接近）会漏检，
    留下半截字并让后续补丁闪烁。白字在 RGB 三通道都高，彩色背景总有
    至少一个通道很低，因此再叠加 min(R,G,B) 的 top-hat 检测。
    """
    gray = gray_of(rgb).astype(np.float32)
    wmin = rgb.min(axis=2).astype(np.float32)
    bg = box_blur(gray, radius)
    mbg = box_blur(wmin, radius)
    m = ((gray - bg) > contrast) | ((wmin - mbg) > contrast)
    m[:int(gray.shape[0] * band_frac), :] = False
    return m


def refine_rows(mask, pad=4, frac=0.30, min_px=10, rgb=None):
    """保留字幕行（可多行）：优先取"行掩码密集"的连续段；此外按字形带兜底
    （单个汉字如"好"密度高但行像素少）。rgb 传入时按白色填充率过滤假掩码。"""
    H = mask.shape[0]
    rows = mask.sum(1)

    def band(y0, y1):
        out = np.zeros_like(mask)
        a = max(0, y0 - pad)
        b = min(H, y1 + pad + 1)
        out[a:b] = mask[a:b]
        return out

    def seg_stats(y0, y1):
        sub = mask[y0:y1 + 1]
        ys, xs = np.where(sub)
        if len(ys) == 0:
            return None
        x0, x1 = int(xs.min()), int(xs.max())
        ww = x1 - x0 + 1
        hh = y1 - y0 + 1
        n = int(sub.sum())
        st = dict(y0=y0, y1=y1, x0=x0, x1=x1, ww=ww, hh=hh, n=n,
                  d=n / float(ww * hh), cx=(x0 + x1) / 2.0 / mask.shape[1])
        if rgb is not None:
            wp = rgb[y0 + ys, xs]
            st['wf'] = float((wp.min(axis=1) > 215).mean())
        return st

    def white_ok(st):
        return rgb is None or st.get('wf', 0.0) >= 0.10

    valid = []
    # 密集行方案（宽字幕行效果最好；多行字幕会得到多个段，全部保留）
    if rows.max() >= min_px:
        thr = max(min_px, rows.max() * frac)
        sel = rows > thr
        cur = None
        for y in range(len(sel) + 1):
            on = y < len(sel) and sel[y]
            if on and cur is None:
                cur = [y, y]
            elif on:
                cur[1] = y
            elif cur is not None:
                y0, y1 = cur
                cur = None
                st = seg_stats(y0, y1)
                if not st or st['hh'] < 6 or st['ww'] < 4:
                    continue
                bottom_art = (st['y1'] >= H - 1 and st['hh'] < 12)
                narrow_sparse = (st['hh'] < 12 and st['ww'] < 40 and st['d'] < 0.20)
                if not bottom_art and not narrow_sparse and white_ok(st):
                    valid.append(st)

    # 兜底：按行带找字形（单字通常高度 15~20px @256、宽 10~16、填充率 0.25~0.40）
    idx = np.where(rows > 0)[0]
    if len(idx):
        segs = []
        st0 = prev = idx[0]
        for y in idx[1:]:
            if y - prev <= 3:
                prev = y
            else:
                segs.append((st0, prev))
                st0 = prev = y
        segs.append((st0, prev))
        for y0, y1 in segs:
            st = seg_stats(y0, y1)
            if not st:
                continue
            if (10 <= st['hh'] <= 30 and st['ww'] >= 4 and st['n'] >= 15
                    and 0.24 <= st['d'] <= 0.75 and 0.05 <= st['cx'] <= 0.95
                    and white_ok(st)):
                valid.append(st)

    if not valid:
        return np.zeros_like(mask)
    out = np.zeros_like(mask)
    seen = []
    for st in valid:
        y0, y1 = st['y0'], st['y1']
        if any(y0 >= a and y1 <= b for a, b in seen):
            continue
        seen.append((y0, y1))
        a = max(0, y0 - pad)
        b = min(H, y1 + pad + 1)
        out[a:b] |= mask[a:b]
    return out


# ---- 字形级字幕 mask（纯 numpy，不依赖 cv2/scipy）----
# 在 256 宽的缩小帧上检测（板子上 Python 逐像素连通域非常慢，全分辨率约
# 3 秒/帧；256 宽约 0.1 秒/帧）。判据：亮白 + 低色度 + 邻近黑描边 → 小连
# 通域 + 深色外环过滤，再在包围盒内沿白色笔画补全。白衣服/白机体大面积块
# 会被过滤，压在亮背景上的字幕也能检出。
def _glyph_mask_pass(rgb_s, band_frac, mode):
    H, W = rgb_s.shape[:2]
    R = rgb_s[..., 0].astype(np.int32)
    G = rgb_s[..., 1].astype(np.int32)
    B = rgb_s[..., 2].astype(np.int32)
    Y = (R * 299 + G * 587 + B * 114) // 1000
    mx = np.maximum(np.maximum(R, G), B)
    mn = np.minimum(np.minimum(R, G), B)
    white = (Y >= 170) & ((mx - mn) <= 45)
    if mode == 'strict':
        # 白字压在米白/白衣服上时，普通白色阈值会和背景连成超大块；
        # 用更严格的“纯白 + 低色度”分离出字形内部。
        white = (Y >= 225) & ((mx - mn) <= 15)
    dark = (Y < 100)
    ii = np.zeros((H + 1, W + 1), np.int32)
    ii[1:, 1:] = np.cumsum(np.cumsum(dark.astype(np.int32), 0), 1)
    yy = np.arange(H); xx = np.arange(W)
    r = 2 if H >= 300 else 1
    ya = np.maximum(yy - r, 0); yb = np.minimum(yy + r, H - 1) + 1
    xa = np.maximum(xx - r, 0); xb = np.minimum(xx + r, W - 1) + 1
    dc = (ii[yb[:, None], xb[None, :]] - ii[ya[:, None], xb[None, :]]
          - ii[yb[:, None], xa[None, :]] + ii[ya[:, None], xa[None, :]])
    bs = int(H * band_frac)
    cand = white & (dc >= 1)
    cand[:bs, :] = False
    expand = cand
    if mode == 'strict':
        # 严格模式只负责定位字形；展开时仍用普通白色候选，把抗锯齿边缘补回来。
        expand = ((Y >= 170) & ((mx - mn) <= 45)) & (dc >= 1)
        expand[:bs, :] = False
    nz = np.nonzero(cand)
    pts = set((nz[0] * W + nz[1]).tolist())
    if not pts:
        return np.zeros((H, W), bool)
    comps = []
    while pts:
        p = pts.pop()
        comp = [p]
        st = [p]
        while st:
            q = st.pop()
            qy, qx = divmod(q, W)
            if qx > 0:
                n = q - 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qx < W - 1:
                n = q + 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qy > 0:
                n = q - W
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qy < H - 1:
                n = q + W
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qx > 0 and qy > 0:
                n = q - W - 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qx < W - 1 and qy > 0:
                n = q - W + 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qx > 0 and qy < H - 1:
                n = q + W - 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
            if qx < W - 1 and qy < H - 1:
                n = q + W + 1
                if n in pts: pts.remove(n); st.append(n); comp.append(n)
        comps.append(comp)
    white_flat = white.reshape(-1)
    maxh = int(H * 0.075)
    if maxh < 6: maxh = 6
    maxw = int(W * 0.15)
    if maxw < 8: maxw = 8
    maxarea = int(W * H * 0.005)
    if maxarea < 120: maxarea = 120
    rr = 2 if r == 2 else 1
    keep = []
    kpix = 0
    for comp in comps:
        x0 = x1 = comp[0] % W
        y0 = y1 = comp[0] // W
        for p in comp[1:]:
            py, px = divmod(p, W)
            if px < x0: x0 = px
            if px > x1: x1 = px
            if py < y0: y0 = py
            if py > y1: y1 = py
        w = x1 - x0 + 1; h = y1 - y0 + 1; area = len(comp)
        if x0 <= 0 or y0 <= bs or x1 >= W - 1 or y1 >= H - 1:
            continue
        if h < 4 or h > maxh or w < 2 or w > maxw or area < 4 or area > maxarea:
            continue
        fill = area / float(w * h)
        if fill < 0.12 or fill > 0.92:
            continue
        cs = set(comp)
        ring = 0; dk = 0
        for y in range(max(0, y0 - rr), min(H, y1 + rr + 1)):
            for x in range(max(0, x0 - rr), min(W, x1 + rr + 1)):
                p = y * W + x
                if p in cs: continue
                near = False
                for dy in range(-rr, rr + 1):
                    if near: break
                    for dx in range(-rr, rr + 1):
                        ny = y + dy; nx = x + dx
                        if 0 <= ny < H and 0 <= nx < W and (ny * W + nx) in cs:
                            near = True; break
                if not near: continue
                ring += 1
                if Y[y, x] < 100: dk += 1
        if ring and dk * 10 >= ring * 4:
            keep.append(comp); kpix += area
    scale = (W * H) / float(896 * 672)
    if kpix < 450 * scale or (len(keep) < 2 and kpix < 600 * scale):
        return np.zeros((H, W), bool)
    allow = np.zeros((H, W), bool)
    seed = []
    for comp in keep:
        xs = [p % W for p in comp]; ys = [p // W for p in comp]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        allow[max(0, y0 - 1):min(H, y1 + 2), max(0, x0 - 1):min(W, x1 + 2)] = True
        seed.extend(comp)
    allow_flat = allow.reshape(-1)
    m = bytearray(H * W)
    for p in seed: m[p] = 1
    st = list(seed)
    while st:
        q = st.pop()
        qy, qx = divmod(q, W)
        if qx > 0:
            n = q - 1
            if not m[n] and allow_flat[n] and white_flat[n]: m[n] = 1; st.append(n)
        if qx < W - 1:
            n = q + 1
            if not m[n] and allow_flat[n] and white_flat[n]: m[n] = 1; st.append(n)
        if qy > 0:
            n = q - W
            if not m[n] and allow_flat[n] and white_flat[n]: m[n] = 1; st.append(n)
        if qy < H - 1:
            n = q + W
            if not m[n] and allow_flat[n] and white_flat[n]: m[n] = 1; st.append(n)
    mm = np.frombuffer(bytes(m), np.uint8).reshape(H, W) > 0
    # 白字压在白色/米白衣服上时会和背景连成大片，连通域因超过 maxh/maxarea 被丢弃
    # （本片“等”“这”两字整字漏掉）；细横笔画“一”也会被 h>=4/fill<=0.92 拒绝。
    # 已确认的字形行带内，把所有“白 + 邻近黑描边”候选像素并入掩码，兜住这些漏字。
    rows = mm.sum(1)
    idx = np.where(rows > 0)[0]
    if len(idx):
        segs = []
        a = prev = idx[0]
        for y in idx[1:]:
            if y - prev <= 3:
                prev = y
            else:
                segs.append((a, prev)); a = prev = y
        segs.append((a, prev))
        band = np.zeros(H, bool)
        for a, b in segs:
            if mm[a:b + 1].sum() >= 8:
                band[max(0, a - 2):min(H, b + 3)] = True
        if band.any():
            mm = mm | (expand & band[:, None])
    return mm


def subtitle_glyph_mask(rgb_s, band_frac=0.70):
    m = _glyph_mask_pass(rgb_s, band_frac, 'normal')
    if m.any():
        return m
    # 兜底：整个字幕都压在白色/米白背景上时普通模式一个连通域都留不下
    # （本片“好快”前几帧），改用严格纯白检测。
    return _glyph_mask_pass(rgb_s, band_frac, 'strict')


def erode(mask, radius):
    return ~dilate(~mask, radius)


def feather_blend(base, filled, hole, width=5):
    """把填充结果按距离渐变地混进原图，消掉修补区的硬边框。

    只在掩码包围盒（外扩 width+2）里算 —— 全图算一次要 400ms，
    光是这步就吃掉一帧一半的时间。
    """
    ys, xs = np.nonzero(hole)
    if len(ys) == 0:
        return base
    y0 = max(0, int(ys.min()) - width - 2)
    y1 = min(hole.shape[0], int(ys.max()) + width + 3)
    x0 = max(0, int(xs.min()) - width - 2)
    x1 = min(hole.shape[1], int(xs.max()) + width + 3)

    sh = hole[y0:y1, x0:x1]
    core = erode(sh, width)
    alpha = np.zeros(sh.shape, np.float32)
    alpha[core] = 1.0

    cur = core.copy()
    for i in range(width, 0, -1):
        nxt = dilate(cur, 1) & sh
        # 核心区 alpha=1，向洞边界逐层衰减到 ~0（原来写成 1-i/(w+1) 会反向，
        # 在最外圈留下 0.86 的硬边 -> 字幕修补区边缘闪烁/矩形接缝）。
        alpha[nxt & ~cur] = i / float(width + 1)
        cur = nxt

    a = alpha[..., None]
    out = base.copy()
    sb = base[y0:y1, x0:x1].astype(np.float32)
    sf = filled[y0:y1, x0:x1].astype(np.float32)
    out[y0:y1, x0:x1] = np.clip(sb * (1.0 - a) + sf * a + 0.5, 0, 255).astype(np.uint8)
    return out


def ring_std(big, ring):
    """环带的鲁棒标准差：先按亮度中位数 3*MAD 剔除字幕白描边等离群点。"""
    ys, xs = np.nonzero(ring)
    if len(ys) == 0:
        return 255.0
    if len(ys) > 4000:
        pick = np.linspace(0, len(ys) - 1, 4000).astype(int)
        ys, xs = ys[pick], xs[pick]
    lum = big[ys, xs].astype(np.float32).mean(1)
    med = float(np.median(lum))
    mad = float(np.median(np.abs(lum - med)))
    keep = np.abs(lum - med) < 3.0 * max(mad, 3.0)
    if keep.sum() >= 100:
        ys, xs = ys[keep], xs[keep]
    return float(np.std(big[ys, xs].astype(np.float32), axis=0).max())


def match_background(gen, big, hole, ring, flat_thr=0.0, add_noise=False, seed=1234,
                     state=None, absorb=False):
    """把修补结果的低频色调对齐到周边背景。

    纯色底：铺拟合出来的平面色；纹理底：模型输出原样用。
    仅当显式传入 flat_thr>0 时启用纯色铺平；默认关闭（0），始终保留 NPU 模型修补结果。
    state 用于跨帧平滑（避免填充色逐帧微变造成的闪烁）。
    """
    if hole.sum() < 100 or ring.sum() < 200:
        return gen, hole
    if flat_thr <= 0:
        return gen, hole                      # 默认关闭纯色铺平，保留 NPU 结果

    out = gen.astype(np.float32).copy()
    ys, xs = np.nonzero(ring)
    if len(ys) > 4000:                      # 采样，够拟合就行
        pick = np.linspace(0, len(ys) - 1, 4000).astype(int)
        ys, xs = ys[pick], xs[pick]

    # 鲁棒剔除：字幕的白描边/晕光会落在掩码外，混进环带会把拟合色拉亮。
    # 按亮度中位数做 3*MAD 剔除，只留真正的背景像素。
    lum = big[ys, xs].astype(np.float32).mean(1)
    med = float(np.median(lum))
    mad = float(np.median(np.abs(lum - med)))
    keep = np.abs(lum - med) < 3.0 * max(mad, 3.0)
    if keep.sum() >= 100:
        ys, xs = ys[keep], xs[keep]

    A = np.stack([xs, ys, np.ones_like(xs)], 1).astype(np.float32)
    hy, hx = np.nonzero(hole)
    Hm = np.stack([hx, hy, np.ones_like(hx)], 1).astype(np.float32)

    # 周边是不是纯色（允许有线性渐变）：纯色时模型纹理毫无意义，
    # 直接用拟合出来的背景色铺平，才不会出现"另一种橙"的色块。
    # 注意 std 用"过滤后"的环带算，否则字幕白描边会把纹理场景也算成纯色。
    rstd = float(np.std(big[ys, xs].astype(np.float32), axis=0).max())
    flat = rstd < flat_thr
    if not flat:
        return gen, hole                      # 纹理场景：模型输出原样用，不做色调偏移

    # 局部背景估计：对"非洞"像素做归一化卷积（box blur 的分子/分母），
    # 得到每个像素处"周边只有背景时"的颜色。平面拟合在字幕带上下渐变时
    # 会整体偏高/偏低 5~6 个色阶，留下一块矩形；局部估计能精确跟随渐变。
    m = (~hole).astype(np.float32)
    hh = int(hy.max() - hy.min()) if len(hy) else 20
    rr = max(12, hh // 2 + 6)

    def background(mask):
        # 背景是低频的：在 1/4 分辨率上估计再放大，快 16 倍
        sm = 4
        si = big[::sm, ::sm].astype(np.float32)
        mk = mask[::sm, ::sm]
        r4 = max(2, rr // sm)
        d = box_blur((~mk).astype(np.float32), r4)
        out4 = np.empty_like(si)
        for cc in range(3):
            n = box_blur(si[..., cc] * (~mk), r4)
            out4[..., cc] = n / np.maximum(d, 1e-3)
        return resize_f(out4, SZ, SZ)

    bg = background(hole)

    # 残余吸收：字幕的抗锯齿/描边常常落在膨胀后的掩码之外。
    # 有 --margin 兜底时这步可以省掉（省一遍背景估计，约 50ms/帧）。
    if absorb:
        res = np.abs(big.astype(np.float32) - bg).max(2)
        near = dilate(hole, 6)
        extra = near & (res > 10.0) & ~hole
        if extra.sum() > 0:
            hole = hole | extra
            hy, hx = np.nonzero(hole)
            bg = background(hole)

    rng = np.random.default_rng(seed)
    for c in range(3):
        sigma = float(np.std((big[..., c].astype(np.float32) - bg[..., c])[ring])) if ring.any() else 0.0
        noise = (rng.normal(0.0, max(sigma, 0.8), size=len(hy)).astype(np.float32)
                 if add_noise else 0.0)
        out[hy, hx, c] = np.clip(bg[..., c][hy, hx] + noise, 0, 255)

    return out.astype(np.uint8), hole


def gray_of(rgb):
    """Rec.601 luma as uint8 array (H, W). 用 uint32 防止乘 299 溢出 uint16。"""
    g = (rgb[..., 0].astype(np.uint32) * 299 + rgb[..., 1].astype(np.uint32) * 587 +
         rgb[..., 2].astype(np.uint32) * 114) // 1000
    return g.astype(np.uint8)


def dilate(mask, radius):
    """Box dilation via cumulative sums (O(N) per axis, not 2r passes of np.roll).

    np.roll 版本在 radius=34 时要跑 136 次全图拷贝（~70ms/帧）；
    累积和窗口法两次扫描就够（~5ms）。
    """
    if radius <= 0:
        return mask
    r = radius
    h, w = mask.shape

    p = np.zeros((h, w + 2 * r), bool)
    p[:, r:r + w] = mask
    c = np.cumsum(p, axis=1, dtype=np.int32)
    c = np.concatenate([np.zeros((h, 1), np.int32), c], axis=1)
    m = (c[:, 2 * r + 1:] - c[:, :-2 * r - 1]) > 0

    p = np.zeros((h + 2 * r, w), bool)
    p[r:r + h] = m
    c = np.cumsum(p, axis=0, dtype=np.int32)
    c = np.concatenate([np.zeros((1, w), np.int32), c], axis=0)
    return (c[2 * r + 1:] - c[:-2 * r - 1]) > 0


def text_mask(rgb, white, band):
    """Bounding box of bright text pixels in the bottom band -> (x1,y1,x2,y2) or None."""
    h, w = rgb.shape[:2]
    y0 = int(h * band)
    sub = rgb[y0:, :, :]
    g = (sub[..., 0].astype(np.uint32) * 299 + sub[..., 1].astype(np.uint32) * 587 +
         sub[..., 2].astype(np.uint32) * 114) // 1000
    ys, xs = np.where(g > white)
    if len(ys) < 30:                     # 没有字幕
        return None
    pad = 10
    return (max(0, int(xs.min()) - pad), max(0, int(ys.min()) + y0 - pad),
            min(w, int(xs.max()) + pad), min(h, int(ys.max()) + y0 + pad))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('inp')
    ap.add_argument('out')
    ap.add_argument('--white', type=int, default=45, help='局部对比度阈值（gray - 邻域均值）')
    ap.add_argument('--band', type=float, default=0.78)
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument('--model', default=os.path.join(here, 'migan_noclip.rknn'))
    ap.add_argument('--bin', default=os.path.join(here, 'migan_rknn'))
    ap.add_argument('--loader', default='/opt/glibc/ld-linux-aarch64.so.1')
    ap.add_argument('--libpath', default='/opt/glibc:/opt/rknpu')
    ap.add_argument('--ffmpeg', default='/usr/bin/ffmpeg-rkrga')
    ap.add_argument('--hwdec', action='store_true', help='用 rkmpp 硬解（慢消费时会丢帧）')
    ap.add_argument('--dilate', type=int, default=3, help='文字掩码膨胀半径（像素，512 空间）')
    ap.add_argument('--ring', type=int, default=24, help='色调校准用的环带宽度（像素）')
    ap.add_argument('--ring-pad', type=int, default=28, help='取环带时包围盒外扩量')
    ap.add_argument('--feather', type=int, default=3, help='边界羽化宽度（像素）')
    ap.add_argument('--margin', type=int, default=2, help='掩码外再扩一圈，吞掉编码振铃')
    ap.add_argument('--absorb', action='store_true', help='再做一遍残余吸收（慢，通常不需要）')
    ap.add_argument('--no-thread', action='store_true', help='关掉流水线重叠（同步跑，调试用）')
    ap.add_argument('--no-reuse', action='store_true', help='关掉逐句复用')
    ap.add_argument('--reuse-mask', type=float, default=0.03, help='复用：掩码变化阈值')
    ap.add_argument('--reuse-bg', type=float, default=6.0, help='复用：背景平均差阈值')
    ap.add_argument('--flat-thr', type=float, default=0.0, help='纯色底判定阈值（0=关闭纯色铺平，始终走 NPU；>0 时低纹理背景会用局部背景色铺平，可能像模糊）')
    ap.add_argument('--noise', action='store_true', help='纯色底填充时加匹配噪声（默认不加）')
    ap.add_argument('--temporal', type=float, default=0.65, help='跨帧修补结果融合权重（0=只用当前帧，1=尽量用上一帧）')
    ap.add_argument('--no-temporal', action='store_true', help='关闭跨帧融合')
    ap.add_argument('--median', type=int, default=5, help='时域中值窗口（帧，3~7）')
    ap.add_argument('--no-median', action='store_true', help='关闭时域中值')
    ap.add_argument('--quality', type=float, default=32.0, help='修补区与环带色差门限，超过则回退')
    ap.add_argument('--lc-radius', type=int, default=12, help='局部对比度的邻域半径')
    ap.add_argument('--bitrate', default='6M')
    ap.add_argument('--frames', type=int, default=0, help='只处理前 N 帧（调试）')
    a = ap.parse_args()

    # 4GB 板子上 llama-server 常驻约 2.5GB，NPU 去字幕还要把整段视频解成裸 RGB
    # 放到 /dev/shm（10 秒 896x672 片就要 800MB+），两者同时存在会触发 OOM，
    # 内核会直接杀掉 llama-server（也会把编码器/任务一起拖垮）。跑视频前先停
    # 掉 llama-server，结束后自动恢复。
    _llama_paused = False
    if os.path.exists('/etc/init.d/llama'):
        _running = subprocess.run(['pgrep', '-f', 'llama-server'],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0
        if _running:
            subprocess.run(['/etc/init.d/llama', 'stop'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _llama_paused = True
            time.sleep(1.0)

    def _resume_llama():
        if _llama_paused:
            subprocess.run(['/etc/init.d/llama', 'start'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    atexit.register(_resume_llama)

    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
         'stream=width,height,r_frame_rate', '-of', 'csv=p=0', a.inp],
        capture_output=True, text=True).stdout.strip().split(',')
    W, H = int(probe[0]), int(probe[1])
    num, den = probe[2].split('/')
    fps = float(num) / float(den)
    sys.stderr.write('%dx%d @ %.2ffps\n' % (W, H, fps))

    tmp = os.environ.get('DESUB_TMP') or ('/dev/shm' if os.path.isdir('/dev/shm') else '/tmp')
    d = tempfile.mkdtemp(dir=tmp)

    # 三段式：① 先把整段快速解码成裸 rgb 文件（消费端不阻塞，硬解不会丢帧/中断），
    #         ② 逐帧过 NPU 处理并写入另一个裸文件，
    #         ③ 最后一次性用 h264_rkmpp 编码。
    #
    # 为什么不能边解边处理：下游每帧要 0.45s（NPU），实测 rkmpp 在这种慢消费下
    # 到第 111 帧就断了（250 帧只出来 111 帧）；软件解码同样在慢消费下丢帧。
    # 编码侧也一样，边处理边喂 h264_rkmpp 会按实时节奏丢帧，必须文件输入。
    raw_in = os.path.join(d, 'in.rgb')
    dec_cmd = [a.ffmpeg, '-y', '-v', 'error']
    if a.hwdec:
        dec_cmd += ['-hwaccel', 'rkmpp']
    dec_cmd += ['-i', a.inp, '-f', 'rawvideo', '-pix_fmt', 'rgb24', raw_in]
    r = subprocess.run(dec_cmd)
    if r.returncode != 0:
        sys.stderr.write('decode failed (rc=%d)\n' % r.returncode)
        return
    dec = open(raw_in, 'rb')
    rawpath = os.path.join(d, 'out.rgb')
    fw = open(rawpath, 'wb')
    p_img = os.path.join(d, 'i.rgb')
    p_msk = os.path.join(d, 'm.gray')
    p_out = os.path.join(d, 'o.rgb')
    fsz = SZ * SZ * 3

    n = 0
    tstate = {}          # 跨帧状态：掩码并集 / 迟滞 / 填充色 EMA
    history = collections.deque(maxlen=max(3, min(7, a.median)))  # 时域中值
    t_npu = 0.0
    cache = None         # 逐句复用：上一帧修好的补丁
    pending = collections.deque()

    class NpuWorker:
        """常驻推理进程 + 后台线程。

        NPU 本身是单线程的，重叠的意义是：主线程在准备第 N+1 帧（掩码/背景/
        羽化，约 0.6s）时，后台线程正在等第 N 帧的推理结果（1.15s），
        两者并行 → 每帧从 1.75s 降到 1.15s。
        """
        def __init__(self, args):
            self.a = args
            self.proc = None
            self.qin = queue.Queue(maxsize=3)
            self.qout = queue.Queue(maxsize=3)
            self.th = threading.Thread(target=self._loop, daemon=True)
            self.th.start()

        def _spawn(self):
            env = dict(os.environ)
            env['LD_LIBRARY_PATH'] = self.a.libpath
            if os.path.exists(self.a.loader):
                cmd = [self.a.loader, self.a.bin, self.a.model, 'x', 'x', 'x', 'inv', 'loop']
            else:
                cmd = [self.a.bin, self.a.model, 'x', 'x', 'x', 'inv', 'loop']
            # migan_rknn 是 glibc 二进制（librknnrt 也是），本系统是 musl，
            # 必须用 /opt/glibc 的 loader 启动并指定 LD_LIBRARY_PATH。
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env=env)

        def _loop(self):
            fsz = SZ * SZ * 3
            while True:
                item = self.qin.get()
                if item is None:
                    break
                img, msk = item
                out = b''
                try:
                    if self.proc is None:
                        self._spawn()
                    self.proc.stdin.write(img)
                    self.proc.stdin.write(msk)
                    self.proc.stdin.flush()
                    out = self.proc.stdout.read(fsz)
                except Exception:
                    self.proc = None
                    out = b''
                self.qout.put(out)

        def submit(self, img, msk):
            self.qin.put((img, msk))

        def collect(self):
            return self.qout.get()

        def close(self):
            self.qin.put(None)
            if self.proc is not None:
                try:
                    self.proc.stdin.close()
                    self.proc.wait(timeout=5)
                except Exception:
                    pass

    npu = NpuWorker(a)

    def paste(ctx, gen, hole_used):
        # 只缩放/羽化字幕洞的包围盒；整帧 512->W,H 双线性很吃 CPU。
        ys, xs = np.nonzero(hole_used)
        if len(ys) == 0:
            fw.write(ctx['frame'].tobytes())
            return
        fh, fw0 = ctx['frame'].shape[:2]
        # 留足羽化（feather+2 输出像素）所需的 512 空间边距，否则裁剪会截断羽化边，
        # 在修补区边界留下可见硬边并逐帧闪。
        mpad = max(8, int((a.feather + 4) * SZ / float(min(fh, fw0))) + 3)
        y0 = max(0, int(ys.min()) - mpad)
        y1 = min(SZ, int(ys.max()) + mpad + 1)
        x0 = max(0, int(xs.min()) - mpad)
        x1 = min(SZ, int(xs.max()) + mpad + 1)
        oy0 = max(0, y0 * fh // SZ)
        oy1 = min(fh, (y1 * fh + SZ - 1) // SZ)
        ox0 = max(0, x0 * fw0 // SZ)
        ox1 = min(fw0, (x1 * fw0 + SZ - 1) // SZ)
        rh, rw = oy1 - oy0, ox1 - ox0
        fill = resize(gen[y0:y1, x0:x1], rw, rh)
        hmask = resize_nn(hole_used[y0:y1, x0:x1].astype(np.uint8) * 255, rw, rh) > 127
        base = ctx['frame'][oy0:oy1, ox0:ox1]
        out = ctx['frame'].copy()
        out[oy0:oy1, ox0:ox1] = feather_blend(base, fill, hmask, a.feather)
        fw.write(out.tobytes())

    def finish(ctx, gen):
        """色调对齐 → 时域中值/融合 → 质量门限 → 贴回。

        逐帧 MI-GAN 会随机产生偏色块；单靠上一帧 EMA 不够。
        这里保留最近几帧修补结果取中值，单帧异常会被压掉；
        结果与环带色差过大时回退上一帧稳定补丁，宁可不动也不贴花。
        """
        nonlocal cache
        fi = tstate.get('fi', 0) + 1
        tstate['fi'] = fi
        g2, hh = match_background(gen, ctx['big'], ctx['hole'], ctx['ring'],
                                  a.flat_thr, a.noise, state=tstate, absorb=a.absorb)
        yy = int(SZ * a.band)
        bg_diff = 999.0
        if cache is not None and cache.get('big') is not None:
            bg_diff = float(np.abs(ctx['big'][yy:].astype(np.int16) -
                                   cache['big'][yy:].astype(np.int16)).mean())
        bg_thr = max(a.reuse_bg * 3.0, 24.0)
        # 转场/大变化：旧补丁属于旧镜头，必须彻底丢弃，不能混进新画面
        if cache is not None and bg_diff > bg_thr:
            cache = None
        common = hh if cache is None or cache.get('hole') is None else (hh & cache['hole'])
        valid_sum = 0
        med_on = 0
        q_diff = 0.0
        q_blend = 0
        ema_on = 0

        # 背景变化太大（转场/推拉）就清空历史，避免把上一镜头贴进来
        if bg_diff > bg_thr:
            history.clear()

        # 时域中值：只对"所有历史帧都被 hole 覆盖"的像素取中值。
        # 历史帧在各自 hole 之外存的是原始画面（可能带旧字幕），直接对当前
        # common 取中值会把旧字幕/旧背景混进来，表现为花屏和闪烁。
        if not a.no_median:
            history.append({'gen': g2.copy(), 'hole': hh.copy(), 'big': ctx['big']})
            if len(history) >= 3 and common.sum() > 80:
                valid = common.copy()
                for h in history:
                    valid &= h['hole']
                if valid.sum() > 80:
                    valid_sum = int(valid.sum())
                    med_on = 1
                    stack = np.stack([h['gen'][valid] for h in history]).astype(np.float32)
                    med = np.median(stack, axis=0)
                    g2 = g2.copy()
                    g2[valid] = np.clip(med + 0.5, 0, 255).astype(np.uint8)

        # 质量门限：洞内均值严重偏离环带，或方差爆炸 → 回退上一帧稳定结果
        bg_stable = bg_diff < a.reuse_bg
        if not a.no_temporal and cache is not None and cache.get('gen') is not None:
            ring = ctx['ring']
            hole = hh
            if ring.sum() > 100 and hole.sum() > 80:
                ring_mean = ctx['big'][ring].astype(np.float32).mean(0)
                hole_mean = g2[hole].astype(np.float32).mean(0)
                diff = float(np.abs(hole_mean - ring_mean).max())
                q_diff = diff
                if diff > a.quality and common.sum() > 80 and bg_stable:
                    q_blend = 1
                    prev = cache['gen'].astype(np.float32)
                    cur = g2.astype(np.float32)
                    w = max(0.0, min(0.95, a.temporal))
                    blend = prev * w + cur * (1.0 - w)
                    g2 = g2.copy()
                    g2[common] = np.clip(blend[common] + 0.5, 0, 255).astype(np.uint8)

            # 与上一稳定补丁再做一次温和 EMA（用户可用 --temporal 调）
            common2 = hh & cache['hole'] if cache.get('hole') is not None and cache['hole'].shape == hh.shape else None
            if common2 is not None and common2.sum() > 80 and bg_stable:
                ema_on = 1
                w = max(0.0, min(0.95, a.temporal))
                prev = cache['gen'].astype(np.float32)
                cur = g2.astype(np.float32)
                g2 = g2.copy()
                g2[common2] = np.clip((prev * w + cur * (1.0 - w))[common2] + 0.5, 0, 255).astype(np.uint8)

        if os.environ.get('DESUB_DEBUG'):
            sys.stderr.write('FIN f=%d hole=%d common=%d valid=%d bg=%.2f q=%.1f qb=%d med=%d ema=%d hist=%d\n' % (
                fi, int(hh.sum()), int(common.sum()), valid_sum, bg_diff, q_diff, q_blend, med_on, ema_on, len(history)))
        paste(ctx, g2, hh)
        cache = {'hole': hh, 'gen': g2, 'big': ctx['big']}

    def flush_one():
        ent = pending.popleft()
        if ent['kind'] == 'npu':
            outb = npu.collect()
            if len(outb) == fsz:
                finish(ent['ctx'], np.frombuffer(outb, dtype=np.uint8).reshape(SZ, SZ, 3))
            else:
                sys.stderr.write('inference failed (short read)\n')
                fw.write(ent['ctx']['frame'].tobytes())
        elif ent['kind'] == 'reuse':
            paste(ent['ctx'], ent['gen'], ent['hole'])
        elif ent['kind'] == 'flat':
            g2 = ent['ctx']['big'].copy()
            g2, hh = match_background(g2, ent['ctx']['big'], ent['ctx']['hole'],
                                      ent['ctx']['ring'], a.flat_thr, a.noise,
                                      state=tstate, absorb=a.absorb)
            paste(ent['ctx'], g2, hh)
        else:
            fw.write(ent['ctx']['frame'].tobytes())

    def push(entry):
        """入队；保持最多 2 帧在途，超出就按顺序吐出一个（保证输出帧序）。"""
        pending.append(entry)
        while len(pending) >= 2:
            flush_one()

    while True:
        buf = dec.read(W * H * 3)
        if len(buf) < W * H * 3:
            break
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3)

        # 字形级字幕检测：亮白 + 低色度 + 邻近黑描边 → 小连通域 + 深色外环过滤。
        # 旧的 text_mask_lc/refine_rows 在字幕压在米白/奶油色衣服上时会把整片
        # 亮背景当字幕行（行带 hh>30 被拒 → 整帧漏检），另一帧又检出，表现为
        # 字幕忽隐忽现/闪烁。这里在原始分辨率上按"白字+黑描边+小字形"找连通块，
        # 既不会把白衣服/白机体选进来，也能稳定检出压在亮背景上的字幕。
        # 插件传入的 --band 往往只到最下面一行字幕的起始位置；向上多找 12%，
        # 再封顶 0.68，保证多行字幕最上面一行不被 band 截掉（检测区域太小）。
        band_detect = max(0.0, min(a.band - 0.12, 0.68))
        fh0, fw0 = frame.shape[:2]
        # 缩到 448 宽做检测（保持宽高比）：板子上比全分辨率快约 4 倍，
        # 0.5 倍采样对细笔画仍足够（256 宽最近邻会漏掉个别字，如“联”）。
        if fw0 >= fh0:
            sw_det = 448
            sh_det = max(64, int(round(448.0 * fh0 / fw0)))
        else:
            sh_det = 448
            sw_det = max(64, int(round(448.0 * fw0 / fh0)))
        small = resize_nn(frame, sw_det, sh_det)
        hole_small = subtitle_glyph_mask(small, band_detect)
        hole = resize_nn(hole_small.astype(np.uint8) * 255, SZ, SZ) > 127

        # 时序稳定：① 迟滞（避免有字无字反复跳）
        #           ② 字幕段内保持并集掩码（区域不逐帧伸缩，边缘不抖）
        #           ③ 文本面积突变（换句/单字）时重置并集
        npx = int(hole.sum())
        prev_hole = tstate.get('hole')
        if npx >= 10:
            tstate['hold'] = 3
            if prev_hole is not None:
                pa = int(prev_hole.sum())
                if npx * 2 >= pa and npx <= pa * 2:
                    hole = hole | prev_hole
            tstate['hole'] = hole.copy()
        else:
            # 字幕消失立即停止修补；保留尾帧会在字幕结束处出现"补丁突然弹回原图"
            tstate['hole'] = None
            hole = np.zeros_like(hole)

        if hole.sum() < 30:            # 掩码为空（迟滞刚触发），原样输出
            push({'kind': 'none', 'ctx': {'frame': frame}})
        else:
            big = resize(frame, SZ, SZ)
            hole = dilate(hole, a.dilate)
            # 白字周围有编码器的 mosquito noise（振铃），把字填掉之后那圈噪声
            # 会单独暴露成"边框外一圈颗粒"。再向外扩 margin 像素，把它一起吞掉，
            # 让羽化落在干净背景上。
            hole = dilate(hole, a.margin)
            # 掩码外围环带：用来把修补结果的整体色调拉回周边色，
            # 否则纯色底上会留下一块"污渍"（模型输出偏亮/偏暗）。
            # 只取掩码包围盒外扩一圈的范围：带外的画面内容（金币/人脸）
            # 会把平均色拉偏，导致修补区变成一块更暗的方块。
            ring = dilate(hole, a.dilate + a.ring) & ~hole
            ys, xs = np.where(hole)
            pad = a.dilate + a.ring + a.ring_pad
            by1, by2 = max(0, ys.min() - pad), min(SZ, ys.max() + pad)
            bx1, bx2 = max(0, xs.min() - pad), min(SZ, xs.max() + pad)
            keep_box = np.zeros_like(ring)
            keep_box[by1:by2, bx1:bx2] = True
            ring &= keep_box

            ctx = {'frame': frame, 'big': big, 'hole': hole, 'ring': ring}

            # 纯色/渐变底：仅当显式开启 --flat-thr > 0 时才走局部背景铺平；
            # 默认 0 始终走 NPU 推理，避免 CPU 单线程铺色看起来像模糊。
            if a.flat_thr <= 0:
                mode = 'npu'
                tstate['mode'] = mode
            else:
                rs = ring_std(big, ring)
                mode = tstate.get('mode', 'flat' if rs < a.flat_thr else 'npu')
                if mode == 'flat' and rs > a.flat_thr + 3.0:
                    mode = 'npu'
                elif mode == 'npu' and rs < a.flat_thr - 3.0:
                    mode = 'flat'
                tstate['mode'] = mode

            if mode == 'flat':
                tstate['skip'] = tstate.get('skip', 0) + 1
                push({'kind': 'flat', 'ctx': ctx})
            elif (cache is not None and not a.no_reuse
                  and float((hole ^ cache['hole']).sum()) /
                      max(1.0, float((hole | cache['hole']).sum())) < a.reuse_mask
                  and float(np.abs(big[int(SZ * a.band):].astype(np.int16) -
                                   cache['big'][int(SZ * a.band):].astype(np.int16)).mean()) < a.reuse_bg):
                # 逐句复用：遮罩几乎重合（按并集面积算差异，避免多一行字幕占整帧比例小被漏判）、
                # 背景带几乎没变 → 直接贴上一帧修好的补丁。
                # 台词通常停 1~3 秒，这几帧不必重算，省推理又天然不抖。
                tstate['reuse'] = tstate.get('reuse', 0) + 1
                push({'kind': 'reuse', 'ctx': ctx, 'gen': cache['gen'],
                      'hole': ctx['hole']})
            else:
                tstate['npu'] = tstate.get('npu', 0) + 1
                keep = np.where(hole, 0, 255).astype(np.uint8)
                erased = big.copy()
                erased[hole] = 127
                npu.submit(erased.tobytes(), keep.tobytes())
                push({'kind': 'npu', 'ctx': ctx})
                if a.no_thread:
                    while pending:
                        flush_one()

        n += 1
        if n % 25 == 0:
            sys.stderr.write('  %d frames\n' % n)
        if a.frames and n >= a.frames:
            break

    while pending:
        flush_one()
    npu.close()

    dec.close()
    fw.close()

    # 音轨从原片直接复制过来（-map 1:a? 表示"有音轨就带上，没有也不报错"）。
    # 视频是从处理后的裸帧重新编码的，音频不重新编码 → 原片声音原样保留。
    enc_cmd = [a.ffmpeg, '-y', '-v', 'error',
               '-f', 'rawvideo', '-pix_fmt', 'rgb24',
               '-s', '%dx%d' % (W, H), '-r', '%.6f' % fps, '-i', rawpath]
    if a.inp:
        enc_cmd += ['-i', a.inp, '-map', '0:v:0', '-map', '1:a?', '-c:a', 'copy']
    # 只处理前 N 帧时，音频要比视频短，否则播放器会以为还有画面
    tail = ['-t', '%.3f' % (n / fps)] if (a.frames and fps > 0) else ['-shortest']
    last = None
    ok = False
    # 默认优先用硬件编码（RK3566 rkv-encoder-v1 / rk3576 RKVENC2 由各自的
    # kmod-rk-vcodec-* 提供）；只有硬件不可用时才回退 stock ffmpeg 的 libx264。
    enc_cands = [('/usr/bin/ffmpeg-rkrga', 'h264_rkmpp', 'nv12'),
                 ('/usr/bin/ffmpeg', 'libx264', 'yuv420p')]
    for ffbin, enc, pf in enc_cands:
        if not (os.path.exists(ffbin) or ffbin == a.ffmpeg):
            continue
        base = [ffbin] + enc_cmd[1:]
        cmd = base + ['-c:v', enc, '-pix_fmt', pf, '-b:v', a.bitrate] + tail + [a.out]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            ok = True
            break
        last = (r.stderr or '')[-300:]
        sys.stderr.write('encoder %s(%s) failed, try next: %s\n' % (enc, ffbin, last))
    if not ok:
        sys.stderr.write('encode failed: %s\n' % (last or 'unknown'))
        shutil.rmtree(d, ignore_errors=True)
        raise SystemExit(1)
    shutil.rmtree(d, ignore_errors=True)
    sys.stderr.write('NPU=%d 复用=%d 纯色跳过=%d\n' % (tstate.get('npu',0), tstate.get('reuse',0), tstate.get('skip',0)))
    sys.stderr.write('done: %d frames -> %s\n' % (n, a.out))


if __name__ == '__main__':
    main()
