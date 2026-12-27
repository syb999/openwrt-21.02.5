#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""img2video.py —— 单张图片直接生成 7 秒视频（无模型，纯 CPU）

用法:
    img2video.py <输入图片> <输出文件> [宽度] [高度] [fps] [时长秒] [运动强度]

输出格式由扩展名决定：.avi（默认 MPEG-4 AVI）、.mp4（H.264）、.gif（循环 GIF）。
特点：Ken Burns 缓慢推近 + 轻微平移，首尾平滑循环（适合做横幅/循环短片）。
默认 640x360、12fps、7.0 秒；支持任意分辨率（最小 16x16，最大 3840x2160），
PvPGN 频道横幅可传 468x60。
"""
import math
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageOps

MAX_SIDE = 3840
MAX_PIXELS = 3840 * 2160
MIN_SIDE = 16


def _lanczos():
    return getattr(Image, "Resampling", Image).LANCZOS


def _open_rgb(path):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode == "RGBA":
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    return im.convert("RGB")


def _fit_cover(im, w, h):
    sw, sh = im.size
    scale = max(float(w) / sw, float(h) / sh)
    nw = max(w, int(math.ceil(sw * scale)))
    nh = max(h, int(math.ceil(sh * scale)))
    r = im.resize((nw, nh), _lanczos())
    left = (nw - w) // 2
    top = (nh - h) // 2
    return r.crop((left, top, left + w, top + h))


def _ffmpeg_bin():
    for p in ("/usr/bin/ffmpeg", "/usr/bin/ffmpeg-rkrga", shutil.which("ffmpeg")):
        if p and os.access(p, os.X_OK):
            return p
    raise RuntimeError("找不到 ffmpeg（需要 /usr/bin/ffmpeg 或 ffmpeg-rkrga）")


def _encoder_cmd(ff, fmt, w, h, fps, out_path):
    base = [ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", "%dx%d" % (w, h), "-r", str(fps), "-i", "-"]
    fmt = fmt.lower()
    if fmt == "avi":
        return base + ["-an", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p",
                       "-vtag", "XVID", out_path]
    if fmt == "mp4":
        return base + ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                       "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]
    if fmt == "gif":
        vf = ("split[a][b];[a]palettegen=max_colors=200:stats_mode=diff[p];"
              "[b][p]paletteuse=dither=bayer:bayer_scale=3")
        return base + ["-vf", vf, "-loop", "0", out_path]
    raise RuntimeError("不支持的输出格式: " + fmt)


def main(argv):
    if len(argv) < 3:
        sys.stderr.write("用法: img2video.py 输入图片 输出.(avi|gif|mp4) [宽] [高] [fps] [时长] [运动强度]\n")
        return 2
    in_path, out_path = argv[1], argv[2]
    try:
        w = int(float(argv[3])) if len(argv) > 3 else 640
        h = int(float(argv[4])) if len(argv) > 4 else 360
        fps = int(float(argv[5])) if len(argv) > 5 else 12
        dur = float(argv[6]) if len(argv) > 6 else 7.0
        motion = float(argv[7]) if len(argv) > 7 else 1.0
    except Exception:
        sys.stderr.write("参数不是数字\n")
        return 2
    if not os.path.isfile(in_path):
        sys.stderr.write("输入图片不存在: %s\n" % in_path)
        return 2

    ext = os.path.splitext(out_path)[1].lower().lstrip(".")
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ("avi", "gif", "mp4"):
        ext = "avi"
        out_path = os.path.splitext(out_path)[0] + ".avi"

    w = max(MIN_SIDE, min(MAX_SIDE, w))
    h = max(MIN_SIDE, min(MAX_SIDE, h))
    if w * h > MAX_PIXELS:
        sys.stderr.write("分辨率太大（最大 3840x2160 / 824 万像素）\n")
        return 2
    # yuv420p 视频编码要求宽高为偶数；GIF 也统一取偶数
    w += w & 1
    h += h & 1
    fps = max(2, min(30, fps))
    dur = max(1.0, min(15.0, dur))
    motion = max(0.0, min(2.0, motion))
    frames = max(4, int(round(fps * dur)))

    try:
        im = _open_rgb(in_path)
    except Exception as e:
        sys.stderr.write("读图失败（支持 jpg/png/bmp/webp）: %s\n" % e)
        return 3

    # 多留 12% 画布给推近/平移，避免边缘露黑
    cw0 = max(w + 2, int(round(w * 1.12)))
    ch0 = max(h + 2, int(round(h * 1.12)))
    src = _fit_cover(im, cw0, ch0)

    try:
        ff = _ffmpeg_bin()
        cmd = _encoder_cmd(ff, ext, w, h, fps, out_path)
    except Exception as e:
        sys.stderr.write("%s\n" % e)
        return 4

    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except Exception as e:
        sys.stderr.write("启动 ffmpeg 失败: %s\n" % e)
        return 4

    zoom_lo = 1.03
    zoom_delta = 0.07 * motion
    pan_x = 0.010 * motion
    pan_y = 0.006 * motion
    try:
        for n in range(frames):
            t = n / float(frames)
            e = 0.5 - 0.5 * math.cos(2.0 * math.pi * t)
            z = zoom_lo + zoom_delta * e
            ax = cw0 * pan_x * math.sin(2.0 * math.pi * t)
            ay = ch0 * pan_y * math.sin(2.0 * math.pi * t)
            cw = cw0 / z
            ch = ch0 / z
            x0 = cw0 / 2.0 + ax - cw / 2.0
            y0 = ch0 / 2.0 + ay - ch / 2.0
            if x0 < 0.0:
                x0 = 0.0
            if y0 < 0.0:
                y0 = 0.0
            if x0 + cw > cw0:
                x0 = cw0 - cw
            if y0 + ch > ch0:
                y0 = ch0 - ch
            frame = src.resize((w, h), _lanczos(), box=(x0, y0, x0 + cw, y0 + ch))
            p.stdin.write(frame.tobytes())
        p.stdin.close()
    except BrokenPipeError:
        pass
    except Exception as e:
        try:
            p.kill()
        except Exception:
            pass
        sys.stderr.write("生成视频帧失败: %s\n" % e)
        return 5

    err = (p.stderr.read() or b"").decode("utf-8", "replace").strip()
    rc = p.wait()
    if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 100:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        if len(err) > 300:
            err = err[-300:]
        sys.stderr.write("ffmpeg 编码失败%s\n" % ((": " + err) if err else "（退出码 %d）" % rc))
        return 6

    size = os.path.getsize(out_path)
    print("ok format=%s w=%d h=%d fps=%d frames=%d duration=%.2f bytes=%d" %
          (ext, w, h, fps, frames, dur, size))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
