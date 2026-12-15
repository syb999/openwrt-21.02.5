#!/usr/bin/env python3
"""sr-rk3566.py —— 视频画面优化（2 倍超分，Real-ESRGAN animevideov3 on RKNPU）

用法: sr-rk3566.py <输入.mp4> <输出.mp4>

自动按分辨率选模型：
    宽高比接近 4:3  → av3_res.rknn     切块 288x216
    宽高比接近 16:9 → av3_320x180.rknn 切块 320x180
源片高于 720p 直接拒绝（已经是高清，跑超分只会更慢）。
切块全部是原图裁剪，不缩放；每块 4 倍，拼完缩 2 倍得到 2x 输出。
"""
import json
import os
import shutil
import subprocess
import struct
import sys
import tempfile
import threading

import numpy as np

DIR = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(DIR, 'anime4k_rknn')
LOADER = '/opt/glibc/ld-linux-aarch64.so.1'
LIBPATH = '/opt/glibc:/opt/rknpu'
FF = '/usr/bin/ffmpeg' if os.path.exists('/usr/bin/ffmpeg') else ('/usr/bin/ffmpeg-rkrga' if os.path.exists('/usr/bin/ffmpeg-rkrga') else 'ffmpeg')

# 进度文件（可选，第 3 个参数）。video 插件的 op_job 只认 ffmpeg 的
# -progress 格式（out_time_us / progress=end），所以这里照那个格式写。
# 以前这个参数根本不存在，sr 任务的 .prog 永远是空文件 —— 页面上进度
# 一直 0%，跑完了还显示"已停止"。
PROG = sys.argv[3] if len(sys.argv) > 3 else ''


def progress(sec, done=False):
    if not PROG:
        return
    try:
        with open(PROG, 'w') as f:
            f.write('out_time_us=%d\n' % int(max(0.0, sec) * 1000000))
            f.write('progress=%s\n' % ('end' if done else 'continue'))
    except Exception:
        pass

# 块边缘丢弃宽度（源像素）。
# 模型在块边界做 zero-padding，边缘 M 像素的输出是坏的（偏暗/偏亮/发虚）。
# 每块只保留中心区域，边缘交给相邻块的中心来补 → 接缝两边都是"好像素"。
# M 越大越安全但块数越多；16 对 288x216 的块够用。SR_MARGIN=24 可再稳一点。
TILE_MARGIN = int(os.environ.get('SR_MARGIN', '32'))
FEATHER = int(os.environ.get('SR_FEATHER', '16'))      # 重叠区羽化宽度（源像素）

def _feather(w, h, ramp):
    """块内权重：中心 1.0，靠边缘 ramp 像素内按余弦降到 0（只对"内部边"羽化）。
    拼接时按权重加权平均 —— 硬切会在重叠区留下可见分割线。"""
    import numpy as _np
    wx = _np.ones(w, _np.float32)
    wy = _np.ones(h, _np.float32)
    r = min(ramp, max(0, (w - 1) // 2), max(0, (h - 1) // 2))
    if r > 1:
        t = (_np.arange(r, dtype=_np.float32) + 0.5) / r
        ramp_v = 0.5 - 0.5 * _np.cos(_np.pi * t)      # 0 → 1 余弦过渡
        wx[:r] = ramp_v
        wx[w - r:] = ramp_v[::-1]
        wy[:r] = ramp_v
        wy[h - r:] = ramp_v[::-1]
    return (wy[:, None] * wx[None, :])[:, :, None]



MODELS = [
    # RK3576 转换产物只有这两档：
    ('4:3', 4.0 / 3.0, os.path.join(DIR, 'av3_res.rknn'), 288, 216),
    ('16:9', 16.0 / 9.0, os.path.join(DIR, 'av3_320x180.rknn'), 320, 180),
]

# Real-ESRGAN general-x4v3（实拍/压缩片；animevideov3 是动画向的，对实拍过锐+出纹理）
# 也用 4 倍模型，外层同样 2x2 平均成 2 倍输出，和 av3 链路一致。
GEN_MODELS = [
    # 块尺寸和宽高比必须对得上：640x360 是 16:9，384x384 是 1:1，192x192 只能兜底。
    # （以前把 640x360 标成 4:3，4:3 片源也会选它 → 补边一半、推理全浪费）
    ('16:9', 16.0 / 9.0, os.path.join(DIR, 'realesr-general-x4v3_640x360.rknn'), 640, 360),
    ('4:3', 4.0 / 3.0, os.path.join(DIR, 'realesr-general-x4v3_384x384.rknn'), 384, 384),
    ('1:1', 1.0, os.path.join(DIR, 'realesr-general-x4v3_192x192.rknn'), 192, 192),
    ('16:9', 16.0 / 9.0, os.path.join(DIR, 'realesr-general-x4v3_192x192.rknn'), 192, 192),
    ('4:3', 4.0 / 3.0, os.path.join(DIR, 'realesr-general-x4v3_192x192.rknn'), 192, 192),
]

_SR_MODEL = os.environ.get('SR_MODEL', '').lower()
if _SR_MODEL in ('general', 'gen', 'realesr'):
    _g = [m for m in GEN_MODELS if os.path.exists(m[2])]
    if _g:
        MODELS = _g
        sys.stderr.write('模型：Real-ESRGAN general-x4v3（实拍向）\n')
    else:
        sys.stderr.write('SR_MODEL=general 但 /opt/sr-rk3566 里没有 general 的 rknn，退回 animevideov3\n')


def die(msg):
    sys.stderr.write('error: %s\n' % msg)
    sys.exit(1)


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                        '-show_entries', 'stream=width,height,r_frame_rate,sample_aspect_ratio,display_aspect_ratio:format=duration',
                        '-of', 'json', path], capture_output=True, text=True)
    try:
        j = json.loads(r.stdout)
        st = j['streams'][0]
        dur = float(j.get('format', {}).get('duration') or 0)
    except Exception:
        die('ffprobe 失败: %s' % path)
    w, h = int(st['width']), int(st['height'])
    num, den = st.get('r_frame_rate', '25/1').split('/')
    fps = float(num) / float(den or 1)
    if fps < 1 or fps > 240:
        fps = 25.0
    dar = 0.0
    d = st.get('display_aspect_ratio', '') or ''
    if ':' in d:
        a, b = d.split(':')
        try:
            dar = float(a) / float(b)
        except Exception:
            dar = 0.0
    if dar <= 0:
        sar = st.get('sample_aspect_ratio', '') or ''
        if ':' in sar and sar != '0:1':
            a, b = sar.split(':')
            try:
                dar = w / float(h) * float(a) / float(b)
            except Exception:
                dar = 0.0
    if dar <= 0:
        dar = w / float(h)
    return w, h, fps, dar, dur



def _pick_encoder():
    """挑视频编码器：老固件有 h264_rkmpp（硬件），新固件只有 libx264 / h264_v4l2m2m。
    以前写死 h264_rkmpp，刷机后直接报 Unknown encoder → BrokenPipeError。"""
    try:
        out = subprocess.run([FF, '-hide_banner', '-encoders'],
                             capture_output=True, text=True).stdout
    except Exception:
        out = ''
    for e in ('h264_rkmpp', 'h264_v4l2m2m', 'libx264'):
        if (' %s ' % e) in out or ('%s ' % e) in out:
            return e
    return 'libx264'

def pick_model(w, h):
    ar = w / float(h)
    best = None
    for name, tar, path, tw, th in MODELS:
        nx = (w + tw - 1) // tw
        ny = (h + th - 1) // th
        waste = (nx * tw * ny * th - w * h) / float(w * h)
        score = abs(ar - tar) * 2.0 + waste
        if best is None or score < best[0]:
            best = (score, name, path, tw, th, nx, ny, waste)
    return best


def main():
    if len(sys.argv) < 3:
        die('用法: sr-rk3566.py <输入.mp4> <输出.mp4>')
    src, dst = sys.argv[1], sys.argv[2]
    if not os.path.exists(src):
        die('文件不存在: %s' % src)

    w, h, fps, dar, dur = probe(src)
    if max(w, h) > 1280 and min(w, h) > 720:
        die('源片 %dx%d 已经是高清，不需要跑超分' % (w, h))
    score, mname, model, tw, th, nx, ny, waste = pick_model(w, h)
    if not os.path.exists(model):
        die('模型缺失: %s' % model)
    sys.stderr.write('源 %dx%d %.3ffps DAR=%.3f → 模型 %s（块 %dx%d，%dx%d=%d 块，补齐 %.1f%%）\n'
                     % (w, h, fps, dar, mname, tw, th, nx, ny, nx * ny, waste * 100))

    # 中间文件（整段未压缩 RGB）会很大：1080p 2x 输出约 25MB/帧，十分钟就 2GB+。
    # /tmp 是 tmpfs（内存盘，只有 1.9G），长片子必然 ENOSPC —— 所以按剩余空间挑目录。
    def _pick_tmpdir(need_bytes):
        cands = []
        env = os.environ.get('SR_TMP')
        if env:
            cands.append(env)
        cands += ['/opt/rkllm/out', '/opt/sr-tmp', '/tmp']
        best = None
        for d in cands:
            try:
                if not os.path.isdir(d):
                    os.makedirs(d, exist_ok=True)
                st = os.statvfs(d)
                free = st.f_bavail * st.f_frsize
            except Exception:
                continue
            if free >= need_bytes:
                return d
            if best is None or free > best[1]:
                best = (d, free)
        return best[0] if best else '/tmp'

    # 中间文件（整段未压缩 RGB）会很大：按帧数估算输入+输出总大小。
    # /tmp 是 tmpfs（内存盘，快很多，但会吃内存），只有剩余内存够才用它；
    # 否则退到磁盘 /opt/rkllm/out，避免把内存挤爆。
    nfr = int(dur * fps + 0.5) if dur > 0 else 1
    need_bytes = (w * h * 3 + (w * 2) * (h * 2) * 3) * max(1, nfr) + (64 << 20)
    mem_avail = 0
    try:
        with open('/proc/meminfo') as f:
            for ln in f:
                if ln.startswith('MemAvailable:'):
                    mem_avail = int(ln.split()[1]) * 1024
                    break
    except Exception:
        pass
    cands = []
    if os.environ.get('SR_TMP'):
        cands.append(os.environ['SR_TMP'])
    cands += ['/tmp', '/opt/rkllm/out', '/opt/sr-tmp']
    _tmpdir = None
    for d in cands:
        try:
            if not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            st = os.statvfs(d)
            free = st.f_bavail * st.f_frsize
        except Exception:
            continue
        if free < need_bytes:
            continue
        if d == '/tmp' and mem_avail and mem_avail < need_bytes + (768 << 20):
            continue
        _tmpdir = d
        break
    if not _tmpdir:
        _tmpdir = '/opt/rkllm/out'
    tmp = tempfile.mkdtemp(prefix='sr_', dir=_tmpdir)
    sys.stderr.write('临时目录：%s\n' % tmp)
    raw_in = os.path.join(tmp, 'in.rgb')
    raw_out = os.path.join(tmp, 'out.rgb')
    env = dict(os.environ, LD_LIBRARY_PATH=LIBPATH)
    fsz = w * h * 3
    n = 0                      # 提前定义：解码失败时 finally 里的进度也要能算
    proc = None                # 常驻推理子进程（异常时 finally 里收尸）

    try:
        sys.stderr.write('解码...\n')
        progress(0)
        # 解码这一大段（约占总时间三分之一）也要有进度。
        # ffmpeg 的 -progress 文件在收尾时会写 progress=end，直接拿给插件会被
        # 当成"任务完成"（推理还没开始），所以解码写到旁路文件，由线程把
        # out_time_us 转发到真正的进度文件，不转发那个 end。
        dec_prog = (PROG + '.dec') if PROG else '/dev/null'
        stop_poll = threading.Event()

        def mirror():
            while not stop_poll.is_set():
                try:
                    with open(dec_prog) as df:
                        for ln in df:
                            if ln.startswith('out_time_us='):
                                progress(int(ln.split('=')[1]) / 1000000.0)
                                break
                except Exception:
                    pass
                stop_poll.wait(1.0)

        pth = threading.Thread(target=mirror, daemon=True)
        if PROG:
            pth.start()
        try:
            subprocess.run([FF, '-y', '-v', 'error', '-nostats', '-progress', dec_prog,
                            '-i', src, '-f', 'rawvideo',
                            '-pix_fmt', 'rgb24', raw_in], check=True)
        finally:
            stop_poll.set()

        tw_out, th_out = w * 2, h * 2
        # SR_MODE=single：整帧一次推理，绝对没有块边界 → 绝对没有接缝。
        #   做法：把整帧按面积平均降到模型尺寸（288x216 / 320x180），跑一次 4 倍，
        #   输出正好是源片的 2 倍。代价是源片 1:1 细节先被降采样（整体略软），
        #   但换来彻底无缝，而且只要 1 次推理（比切块快 4~9 倍）。
        # SR_MODE=tile（默认）：切块保原图细节，块边界丢弃 M 像素交给邻块中心。
        single = os.environ.get('SR_MODE', '').lower() in ('1', 'single', 'one')
        if single:
            xs, ys, M = [0], [0], 0
            sys.stderr.write('单块模式（整帧一次推理，无接缝）\n')
        else:
            # 块边缘 M 个源像素的模型输出是坏的（模型在块边界做 zero-padding，
            # 感受野被截断 → 偏暗/偏亮/发虚）。所以每块只保留【中心】部分，
            # 边缘直接丢弃，由相邻块的中心来补 —— Real-ESRGAN 的标准做法。
            M = TILE_MARGIN
            sx = max(1, tw - 2 * M)
            sy = max(1, th - 2 * M)
            xs = list(range(0, max(1, w - tw + 1), sx))
            ys = list(range(0, max(1, h - th + 1), sy))
            if xs[-1] + tw < w:
                xs.append(max(0, w - tw))
            if ys[-1] + th < h:
                ys.append(max(0, h - th))
            sys.stderr.write('切块 %dx%d 块（丢弃边缘 %d px）\n' % (len(xs), len(ys), M))

        def fit_tile(img):
            """整帧 → th×tw（单块模式的输入）：整数比用面积平均，否则最近邻。"""
            hh, ww = img.shape[:2]
            f = img.astype(np.float32)
            if hh % th == 0 and ww % tw == 0:
                ry, rx = hh // th, ww // tw
                return f.reshape(th, ry, tw, rx, 3).mean(axis=(1, 3))
            yi = np.arange(th) * hh // th
            xi = np.arange(tw) * ww // tw
            return f[yi][:, xi]

        def fit_out(o4):
            """模型输出 → (th_out, tw_out)（单块模式：4x 输出约等于 2x 源）。"""
            H, W = o4.shape[:2]
            if H == th_out and W == tw_out:
                return o4.astype(np.float32)
            yi = np.arange(th_out) * H // th_out
            xi = np.arange(tw_out) * W // tw_out
            return o4[yi][:, xi].astype(np.float32)

        BIN2 = os.path.join(DIR, 'sr_infer')
        use_fast = os.path.exists(BIN2) and os.access(BIN2, os.X_OK)
        if not use_fast:
            die('缺少 %s（sr-rk3576 包没装全）' % BIN2)
        hmode = 'out4x' if single else 'out2x'
        proc = subprocess.Popen([LOADER, BIN2, model, str(tw), str(th), hmode],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env=env, bufsize=0)

        def pipe_send_batch(payload, count):
            hdr = struct.pack('<I', count)
            mv = memoryview(hdr + payload)
            fd = proc.stdin.fileno()
            while len(mv):
                n = os.write(fd, mv)
                if n <= 0:
                    raise IOError('sr_infer stdin closed')
                mv = mv[n:]

        def pipe_recv(n):
            fd = proc.stdout.fileno()
            chunks = []
            got = 0
            while got < n:
                b = os.read(fd, min(1 << 20, n - got))
                if not b:
                    raise IOError('sr_infer exited unexpectedly (rc=%s)' % proc.poll())
                chunks.append(b)
                got += len(b)
            return b''.join(chunks)

        if single:
            _H, _W = th * 4, tw * 4
            yi_single = (np.arange(th_out) * _H // th_out).astype(np.int32)
            xi_single = (np.arange(tw_out) * _W // tw_out).astype(np.int32)

        fin = open(raw_in, 'rb')
        # 输出不走中间文件：处理完一帧就塞进 ffmpeg 的 stdin，
        # 省掉"整段未压缩 RGB 落盘"（1080p 2x 约 25MB/帧，十分钟要 25GB）。
        # 注意：不要改成"管道直连 ffmpeg" —— 实测 mpp 编码器会和 RKNN 抢
        # DMA/NPU 内存，报 "failed to malloc npu memory, size: 190MB"。
        # 所以仍然先写文件，最后再编码；空间问题由上面的 tmpdir 选择解决。
        fout = open(raw_out, 'wb')
        n = 0
        while True:
            buf = fin.read(fsz)
            if len(buf) < fsz:
                break
            img = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)
            out = np.zeros((th_out, tw_out, 3), np.uint8)
            if single:
                tile = fit_tile(img)
                pipe_send_batch(np.ascontiguousarray(tile.astype(np.uint8)).tobytes(), 1)
                o4 = np.frombuffer(pipe_recv(th * 4 * tw * 4 * 3),
                                   dtype=np.uint8).reshape(th * 4, tw * 4, 3)
                frame_u8 = o4[yi_single][:, xi_single]
                fout.write(np.ascontiguousarray(frame_u8).tobytes())
                n += 1
                progress(n / fps)
                if n % 25 == 0:
                    sys.stderr.write('  %d frames\n' % n)
                continue
            # 一帧所有 tile 拼成一批：一次写、一次读，省掉 16 次管道同步
            tiles = []
            geo = []
            for y0 in ys:
                for x0 in xs:
                    tile = img[y0:y0 + th, x0:x0 + tw]
                    th_, tw_ = tile.shape[0], tile.shape[1]
                    if th_ < th or tw_ < tw:
                        tile = np.pad(tile, ((0, th - th_), (0, tw - tw_), (0, 0)),
                                      mode='edge')
                    tiles.append(np.ascontiguousarray(tile))
                    cx0 = 0 if x0 == 0 else M
                    cx1 = min(tw_, tw - M) if x0 + tw < w else tw_
                    cy0 = 0 if y0 == 0 else M
                    cy1 = min(th_, th - M) if y0 + th < h else th_
                    geo.append((y0, x0, cx0, cy0, cx1, cy1))
            batch = np.stack(tiles).tobytes()
            pipe_send_batch(batch, len(tiles))
            out_sz = (tw * 2) * (th * 2) * 3
            raws = pipe_recv(out_sz * len(tiles))
            for i, (y0, x0, cx0, cy0, cx1, cy1) in enumerate(geo):
                if cx1 <= cx0 or cy1 <= cy0:
                    continue
                half = np.frombuffer(raws, dtype=np.uint8,
                                     count=out_sz, offset=i * out_sz).reshape(th * 2, tw * 2, 3)
                out[(y0 + cy0) * 2:(y0 + cy1) * 2,
                    (x0 + cx0) * 2:(x0 + cx1) * 2] = \
                    half[cy0 * 2:cy1 * 2, cx0 * 2:cx1 * 2]
            fout.write(out.tobytes())
            n += 1
            progress(n / fps)
            if n % 25 == 0:
                sys.stderr.write('  %d frames\n' % n)
        fin.close()
        fout.close()
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        sys.stderr.write('编码...\n')
        enc_cands = []
        for e in (_pick_encoder(), 'h264_v4l2m2m', 'libx264'):
            if e and e not in enc_cands:
                enc_cands.append(e)
        last_err = ''
        for _ENC in enc_cands:
            _PF = 'nv12' if ('rkmpp' in _ENC or 'v4l2m2m' in _ENC) else 'yuv420p'
            _EOPT = []
            if _ENC == 'libx264':
                # 软件 x264 在高分辨率下很慢：默认 medium 约 11s/29 帧（1792x1344），
                # veryfast + crf 只要约 4s 且画质足够。
                _EOPT = ['-preset', 'veryfast', '-crf', '19']
            else:
                _EOPT = ['-b:v', '20M']
            r = subprocess.run([FF, '-y', '-v', 'error',
                                '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                                '-s', '%dx%d' % (tw_out, th_out), '-r', '%.6f' % fps,
                                '-i', raw_out, '-i', src,
                                '-map', '0:v:0', '-map', '1:a?',
                                '-aspect', ('%d:%d' % (round(dar * 1000), 1000)),
                                '-c:v', _ENC, '-pix_fmt', _PF] + _EOPT +
                               ['-c:a', 'copy', '-shortest', dst],
                               capture_output=True, text=True)
            if r.returncode == 0:
                break
            last_err = (r.stderr or '')[-300:]
            sys.stderr.write('编码器 %s 失败，换下一个：%s\n' % (_ENC, last_err))
        else:
            die('所有编码器都失败，最后错误：%s' % last_err)
        if n == 0:
            die('没读到帧')
        progress(n / fps)

    finally:
        # 失败时不要写 progress=end —— 那会让插件把崩溃当成"完成 100%"。
        # 正常结束的 end 在编码之后单独写。
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    progress(n / fps, done=True)
    sz = os.path.getsize(dst) if os.path.exists(dst) else 0
    sys.stderr.write('done: %d frames -> %s (%.1f MB, %dx%d, 模型 %s)\n'
                     % (n, dst, sz / 1048576.0, tw_out, th_out, mname))


main()
