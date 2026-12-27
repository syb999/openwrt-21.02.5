/* image —— 图片修复/放大（Real-ESRGAN on RKNPU，独立包 realesrgan-rk3566）
 *
 * {"op":"fix","path":"/tmp/old.jpg","scale":4}     4 倍放大（最清晰）
 * {"op":"fix","path":"/tmp/old.jpg","scale":2}     2 倍（2x2 平均，噪点更少）
 * {"op":"status"}                                  看模型/程序在不在
 *
 * 底层：/usr/bin/imgup → /opt/realesrgan/sr_img（glibc，走 /opt/glibc loader）
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <unistd.h>
#include <sys/stat.h>
#include <time.h>
#include "plugin.h"

/* 本文件的 JSON 小工具（其它插件也都是各自一份 static） */
static int jget(const char *js, const char *key, char *out, size_t cap) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = js;
    while ((p = strstr(p, pat)) != NULL) {
        const char *q = p + strlen(pat);
        while (*q == ' ' || *q == '\t') q++;
        if (*q != ':') { p += strlen(pat); continue; }
        q++;
        while (*q == ' ' || *q == '\t') q++;
        if (*q != '"') { p = q; continue; }
        q++;
        size_t i = 0;
        while (*q && *q != '"' && i + 1 < cap) {
            if (*q == '\\' && q[1]) {
                q++;
                switch (*q) {
                case 'n': out[i++] = '\n'; break;
                case 't': out[i++] = '\t'; break;
                case 'r': out[i++] = '\r'; break;
                case '"': out[i++] = '"'; break;
                case '\\': out[i++] = '\\'; break;
                default: out[i++] = *q; break;
                }
                q++;
            } else out[i++] = *q++;
        }
        out[i] = 0;
        return 0;
    }
    out[0] = 0;
    return -1;
}


static int jget_int(const char *js, const char *key, int def) {
    char k[128], buf[32];
    snprintf(k, sizeof(k), "\"%s\"", key);
    const char *p = strstr(js, k);
    if (!p) return def;
    p = strchr(p + strlen(k), ':');
    if (!p) return def;
    p++;
    while (*p == ' ') p++;
    size_t n = 0;
    while (*p && (isdigit((unsigned char)*p) || *p == '-' || *p == '+') && n + 1 < sizeof(buf))
        buf[n++] = *p++;
    buf[n] = 0;
    return n ? atoi(buf) : def;
}

static float jget_float(const char *js, const char *key, float def) {
    char k[128], buf[32];
    snprintf(k, sizeof(k), "\"%s\"", key);
    const char *p = strstr(js, k);
    if (!p) return def;
    p = strchr(p + strlen(k), ':');
    if (!p) return def;
    p++;
    while (*p == ' ') p++;
    size_t n = 0;
    while (*p && (isdigit((unsigned char)*p) || *p == '-' || *p == '+' || *p == '.') && n + 1 < sizeof(buf))
        buf[n++] = *p++;
    buf[n] = 0;
    return n ? (float)atof(buf) : def;
}

static void jesc(const char *src, char *dst, size_t cap);

static char *jerr(const char *msg) {
    size_t sl = strlen(msg);
    char *esc = malloc(sl * 2 + 16);
    if (!esc) return NULL;
    jesc(msg, esc, sl * 2 + 16);
    size_t el = strlen(esc);
    char *o = malloc(el + 32);
    if (!o) { free(esc); return NULL; }
    snprintf(o, el + 32, "{\"error\":\"%s\"}", esc);
    free(esc);
    return o;
}

static void jesc(const char *src, char *dst, size_t cap) {
    size_t i = 0;
    for (const char *p = src; *p && i + 8 < cap; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '"' || c == '\\') { dst[i++] = '\\'; dst[i++] = (char)c; }
        else if (c == '\n') { dst[i++] = '\\'; dst[i++] = 'n'; }
        else if (c == '\r') { dst[i++] = '\\'; dst[i++] = 'r'; }
        else if (c == '\t') { dst[i++] = ' '; }
        else if (c < 0x20) dst[i++] = ' ';
        else dst[i++] = (char)c;
    }
    dst[i] = 0;
}


#define WORK_DIR "/tmp/llama_agent"

static const char *EXT_IN[] = {".jpg", ".jpeg", ".png", ".bmp", ".webp", NULL};

static int ext_ok(const char *p) {
    const char *d = strrchr(p, '.');
    if (!d) return 0;
    for (int i = 0; EXT_IN[i]; i++)
        if (!strcasecmp(d, EXT_IN[i])) return 1;
    return 0;
}


/* 内存守卫：板上 4GB，3B 模型常驻要占 2.2GB。图像处理（FFT/超分）一旦把内存吃满，
 * 内核 OOM 会先杀最大的进程 —— 正好是 llama-server，用户那边就是"模型连不上"。
 * 所以动手前先看 MemAvailable，不够就直接拒绝并说明。 */
static long mem_avail_mb(void) {
    FILE *f = fopen("/proc/meminfo", "r");
    if (!f) return -1;
    char line[256];
    long kb = -1;
    while (fgets(line, sizeof(line), f))
        if (!strncmp(line, "MemAvailable:", 13)) { sscanf(line + 13, "%ld", &kb); break; }
    fclose(f);
    return kb < 0 ? -1 : kb / 1024;
}

static char *need_mem(long mb, const char *who) {
    long av = mem_avail_mb();
    if (av >= 0 && av < mb) {
        char m[300];
        snprintf(m, sizeof(m),
            "%s 需要约 %ldMB 可用内存，现在只剩 %ldMB —— 再跑就会被内核 OOM 杀掉，"
            "连带把 3B 模型（占 2.2GB）打死。先停掉模型或等它空闲再试。", who, mb, av);
        return jerr(m);
    }
    return NULL;
}

static char *run_fix(const char *json_in) {
    char path[600] = {0};
    if (jget(json_in, "path", path, sizeof(path)) != 0 || !path[0])   /* jget 返回 0 才是成功 */
        return jerr("要给 path=图片路径（jpg/png/bmp/webp）");
    int scale = (int)jget_int(json_in, "scale", 4);
    if (scale != 2 && scale != 4) scale = 4;

    char *memerr = need_mem(1200, "4 倍超分（分块推理 + 中间缓冲）");
    if (memerr) return memerr;
    if (access("/usr/bin/imgup", X_OK) != 0)
        return jerr("没装 realesrgan-rk3566（/usr/bin/imgup 不存在）");
    if (!ext_ok(path)) return jerr("只支持 jpg / png / bmp / webp");

    char out[900], stem[400];
    const char *bn = strrchr(path, '/');
    bn = bn ? bn + 1 : path;
    /* 去掉原扩展名，否则 输入.png → 输出 .png.png */
    snprintf(stem, sizeof(stem), "%s", bn);
    char *dot = strrchr(stem, '.');
    if (dot && dot != stem) *dot = 0;
    snprintf(out, sizeof(out), WORK_DIR "/gen/fix_%ld_%s.png", (long)time(NULL), stem);
    mkdir(WORK_DIR "/gen", 0777);

    char q1[1300], q2[1800];
    /* 简单 shell 引号：路径里不会有单引号就够用 */
    snprintf(q1, sizeof(q1), "'%s'", path);
    snprintf(q2, sizeof(q2), "'%s'", out);
    char logf[900];
    snprintf(logf, sizeof(logf), WORK_DIR "/gen/fix_%ld_%d.err", (long)time(NULL), (int)getpid());
    char cmd[4000];
    /* 保留 imgup 的 stderr：以前丢进 /dev/null，出错只能报一句含糊的
     * "NPU推理出错或内存不够"，没法知道是缺 sr_img / 缺 ffprobe / 图太大。 */
    snprintf(cmd, sizeof(cmd), "/usr/bin/imgup %s %s %d >%s 2>&1", q1, q2, scale, logf);
    int rc = system(cmd);
    if (rc != 0) {
        char reason[700] = {0};
        FILE *lf = fopen(logf, "r");
        if (lf) {
            size_t n = fread(reason, 1, sizeof(reason) - 1, lf);
            fclose(lf);
            /* 压成一行，去掉尾部不完整的 UTF-8 序列 */
            for (size_t i = 0; i < n; i++) {
                if (reason[i] == '\n' || reason[i] == '\r' || reason[i] == '\t') reason[i] = ' ';
            }
            while (n > 0 && reason[n - 1] == ' ') n--;
            if (n > 0 && ((unsigned char)reason[n - 1] & 0x80)) {
                size_t st = n;
                while (st > 0 && n - st < 4 && ((unsigned char)reason[st - 1] & 0xC0) == 0x80) st--;
                if (st > 0) st--;
                unsigned char lead = (unsigned char)reason[st];
                int need = lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1;
                if (n - st < (size_t)need) n = st;
            }
            reason[n] = 0;
        }
        unlink(out);
        unlink(logf);
        if (reason[0]) {
            char m[900];
            snprintf(m, sizeof(m), "修复失败：%s", reason);
            return jerr(m);
        }
        char m[200];
        snprintf(m, sizeof(m), "修复失败：imgup 退出码 %d（NPU 推理出错，或图片太大内存不够）", rc);
        return jerr(m);
    }
    unlink(logf);
    struct stat st;
    if (stat(out, &st) != 0 || st.st_size < 1000) { unlink(out); return jerr("没生成输出文件"); }

    char esc[1800];
    jesc(path, esc, sizeof(esc));
    char eout[1800];
    jesc(out, eout, sizeof(eout));
    char *o = malloc(6000);
    if (!o) return NULL;
    snprintf(o, 6000,
        /* 只给 file 一个字段：dlall() 会为 path/file/out 各生成一个下载链接，
         * 三个字段同值 → 气泡里出现 4 个一模一样的下载项。 */
        "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\","
        "\"scale\":%d,\"bytes\":%ld,"
        "\"engine\":\"Real-ESRGAN general-x4v3 (RKNPU int8)\","
        "\"answer\":\"图片已修复 %d 倍（%ld KB），点上面的文件下载\"}",
        eout, esc, scale, (long)st.st_size, scale, (long)(st.st_size / 1024));
    return o;
}


/* ---------- 背景取白 / 去阴影（文档扫描效果）----------
 * 拍照/打印的 A4 纸常有低频阴影或渐变，直接二值化会把细笔画吃掉。
 * 做法：估计背景（大核模糊）→ 光照校正 out = src*255/bg → 百分位对比度拉伸
 *      → 轻微白场提升，让背景变纯白、字仍是黑。纯 CPU，不占 NPU。
 */
static unsigned char *pgm_read(const char *f, int *pw, int *ph) {
    FILE *fp = fopen(f, "rb");
    if (!fp) return NULL;
    char magic[8] = {0};
    int w = 0, h = 0, mx = 0;
    if (fscanf(fp, "%2s", magic) != 1 || strcmp(magic, "P5") != 0 ||
        fscanf(fp, "%d %d %d", &w, &h, &mx) != 3 || w <= 0 || h <= 0 || w > 6000 || h > 6000) {
        fclose(fp); return NULL;
    }
    fgetc(fp);
    size_t n = (size_t)w * h;
    unsigned char *px = malloc(n);
    if (!px || fread(px, 1, n, fp) != n) { free(px); fclose(fp); return NULL; }
    fclose(fp);
    *pw = w; *ph = h;
    return px;
}

static int pgm_write(const char *f, const unsigned char *px, int w, int h) {
    FILE *fp = fopen(f, "wb");
    if (!fp) return -1;
    fprintf(fp, "P5\n%d %d\n255\n", w, h);
    fwrite(px, 1, (size_t)w * h, fp);
    fclose(fp);
    return 0;
}

static char *run_whiten(const char *json_in) {
    char path[600] = {0};
    if (jget(json_in, "path", path, sizeof(path)) != 0 || !path[0])
        return jerr("要给 path=图片路径");
    char *memerr = need_mem(600, "去阴影（整幅灰度 + 积分图）");
    if (memerr) return memerr;
    int strength = jget_int(json_in, "strength", 50);      /* 0..100 */
    if (strength < 0) strength = 0;
    if (strength > 100) strength = 100;

    char pgm[600], opgm[600], out[800], stem[400];
    const char *bn = strrchr(path, '/');
    bn = bn ? bn + 1 : path;
    snprintf(stem, sizeof(stem), "%s", bn);
    char *dot = strrchr(stem, '.');
    if (dot && dot != stem) *dot = 0;
    snprintf(pgm, sizeof(pgm), "/tmp/llama_agent/.wh_%ld.pgm", (long)getpid());
    snprintf(opgm, sizeof(opgm), "/tmp/llama_agent/.wh_%ld_o.pgm", (long)getpid());
    snprintf(out, sizeof(out), WORK_DIR "/gen/whiten_%ld_%s.png", (long)time(NULL), stem);

    char cmd[1400];
    snprintf(cmd, sizeof(cmd), "ffmpeg -v error -y -i '%s' -pix_fmt gray -f image2 '%s' 2>/dev/null", path, pgm);
    if (system(cmd) != 0) { unlink(pgm); return jerr("读图失败（支持 jpg/png/bmp/webp）"); }

    int w = 0, h = 0;
    unsigned char *px = pgm_read(pgm, &w, &h);
    unlink(pgm);
    if (!px) return jerr("解析图片失败");

    size_t n = (size_t)w * h;
    /* 1. 积分图 → 大核 box blur 当背景（半径 ≈ 短边/25，至少 8） */
    int R = (w < h ? w : h) / 25;
    if (R < 8) R = 8;
    double *ii = malloc(sizeof(double) * (size_t)(w + 1) * (h + 1));
    unsigned char *bg = malloc(n);
    if (!ii || !bg) { free(px); free(ii); free(bg); return jerr("内存不足"); }
    memset(ii, 0, sizeof(double) * (size_t)(w + 1) * (h + 1));
    for (int y = 0; y < h; y++) {
        double rowsum = 0;
        for (int x = 0; x < w; x++) {
            rowsum += px[(size_t)y * w + x];
            ii[(size_t)(y + 1) * (w + 1) + (x + 1)] = ii[(size_t)y * (w + 1) + (x + 1)] + rowsum;
        }
    }
    for (int y = 0; y < h; y++) {
        int y0 = y - R < 0 ? 0 : y - R, y1 = y + R >= h ? h - 1 : y + R;
        for (int x = 0; x < w; x++) {
            int x0 = x - R < 0 ? 0 : x - R, x1 = x + R >= w ? w - 1 : x + R;
            double sum = ii[(size_t)(y1 + 1) * (w + 1) + (x1 + 1)]
                       - ii[(size_t)y0 * (w + 1) + (x1 + 1)]
                       - ii[(size_t)(y1 + 1) * (w + 1) + x0]
                       + ii[(size_t)y0 * (w + 1) + x0];
            double area = (double)(y1 - y0 + 1) * (x1 - x0 + 1);
            double v = sum / area;
            bg[(size_t)y * w + x] = (unsigned char)(v < 1 ? 1 : (v > 255 ? 255 : v));
        }
    }
    free(ii);

    /* 2. 光照校正 */
    unsigned char *a = malloc(n);
    if (!a) { free(px); free(bg); return jerr("内存不足"); }
    for (size_t i = 0; i < n; i++) {
        int v = (int)px[i] * 255 / bg[i];
        a[i] = (unsigned char)(v > 255 ? 255 : v);
    }
    free(bg); free(px);

    /* 3. 百分位拉伸（2% ~ 98%） */
    int hist[256] = {0};
    for (size_t i = 0; i < n; i++) hist[a[i]]++;
    long lo = (long)(n * 0.02), hi = (long)(n * 0.98), acc = 0;
    int pl = 0, ph = 255;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc >= lo) { pl = i; break; } }
    acc = 0;
    for (int i = 0; i < 256; i++) { acc += hist[i]; if (acc >= hi) { ph = i; break; } }
    if (ph <= pl) { ph = 255; pl = 0; }
    for (size_t i = 0; i < n; i++) {
        int v = (int)a[i] - pl;
        v = v * 255 / (ph - pl);
        if (v < 0) v = 0;
        if (v > 255) v = 255;
        a[i] = (unsigned char)v;
    }

    /* 4. 白场提升：把接近白的直接压成纯白，字保持黑。
     * strength 越大越"白底黑字"（默认 50 → 阈值 205 起提） */
    int th = 255 - (int)(strength * 0.60);       /* 50 → 225 */
    if (th < 120) th = 120;
    for (size_t i = 0; i < n; i++) {
        int v = a[i];
        if (v >= th) { a[i] = 255; continue; }
        /* th 以下线性拉伸到 0..255，避免整片灰 */
        v = v * 255 / th;
        a[i] = (unsigned char)(v > 255 ? 255 : v);
    }

    if (pgm_write(opgm, a, w, h) != 0) { free(a); return jerr("写临时文件失败"); }
    free(a);
    snprintf(cmd, sizeof(cmd), "ffmpeg -v error -y -i '%s' '%s' 2>/dev/null", opgm, out);
    int rc = system(cmd);
    unlink(opgm);
    if (rc != 0) { unlink(out); return jerr("编码 PNG 失败"); }

    struct stat st;
    if (stat(out, &st) != 0) return jerr("没生成输出");
    char eout[1800], esrc[1800];
    jesc(out, eout, sizeof(eout));
    jesc(path, esrc, sizeof(esrc));
    char *o = malloc(4000);
    if (!o) return NULL;
    snprintf(o, 4000,
        "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\",\"w\":%d,\"h\":%d,\"bytes\":%ld,"
        "\"engine\":\"背景取白（积分图背景估计 + 光照校正 + 白场提升）\","
        "\"answer\":\"已去掉阴影、背景取白（%d×%d，%ld KB）\"}",
        eout, esrc, w, h, (long)st.st_size, w, h, (long)(st.st_size / 1024));
    return o;
}


/* ---------- 去摩尔纹（拍屏幕 / 翻拍印刷品）----------
 * 摩尔纹是采样混叠：屏幕像素栅格与相机传感器栅格拍频产生规则条纹。
 * 最有效的办法是"先降到一半再升回来"（area 面积平均丢掉混叠成分），
 * 再用中值滤波打掉残留的周期性斑点，最后锐化补回清晰度。
 * 三级强度，全部用板上现成的 ffmpeg 滤镜，纯 CPU。
 */
static char *run_moire(const char *json_in) {
    char path[600] = {0};
    if (jget(json_in, "path", path, sizeof(path)) != 0 || !path[0])
        return jerr("要给 path=图片路径");
    char *memerr = need_mem(900, "去摩尔纹（FFT）");
    if (memerr) return memerr;
    int strength = jget_int(json_in, "strength", 2);      /* 1 轻 / 2 默认 / 3 重 */
    if (strength < 1) strength = 1;
    if (strength > 3) strength = 3;

    char out[800], stem[400], vf[600];
    const char *bn = strrchr(path, '/');
    bn = bn ? bn + 1 : path;
    snprintf(stem, sizeof(stem), "%s", bn);
    char *dot = strrchr(stem, '.');
    if (dot && dot != stem) *dot = 0;
    snprintf(out, sizeof(out), WORK_DIR "/gen/moire_%ld_%s.png", (long)time(NULL), stem);

    /* 真正的做法是"自适应频谱陷波"：
     * 摩尔纹在频域是几个孤立亮点，找到它们挖掉再反变换 —— 模糊/中值对低频条带无效。
     * 用板上的 python3 + numpy 算 FFT（比在 C 里手写 FFT 稳，也快）。
     * 万一 python/numpy 不可用，退回"降采样+中值"的弱办法并如实说明。 */
    char cmd[1600];
    /* 输出目录必须先建好：/tmp 被清过之后 gen 目录可能不存在，
     * 结果 python 保存失败 → 退回 ffmpeg 也失败 → 报"ffmpeg 处理出错"（实测踩过） */
    snprintf(cmd, sizeof(cmd), "mkdir -p " WORK_DIR "/gen 2>/dev/null");
    if (system(cmd) != 0) { /* 建不了就算了，后面会报具体错误 */ }
    snprintf(cmd, sizeof(cmd),
             "python3 /opt/llama/agent/demoire.py '%s' '%s' %d 8 2>/dev/null"
             " || python3 /opt/realesrgan/demoire.py '%s' '%s' %d 8 2>/dev/null",
             path, out, strength, path, out, strength);
    int rc = system(cmd);
    int used_fft = (rc == 0);
    if (!used_fft || access(out, R_OK) != 0) {
        if (strength == 1)
            snprintf(vf, sizeof(vf),
                "scale=iw/2:ih/2:flags=area,scale=iw*2:ih*2:flags=lanczos,unsharp=5:5:0.5");
        else if (strength == 2)
            snprintf(vf, sizeof(vf),
                "scale=iw/2:ih/2:flags=area,scale=iw*2:ih*2:flags=lanczos,median=3,unsharp=5:5:0.7");
        else
            snprintf(vf, sizeof(vf),
                "scale=iw/2:ih/2:flags=area,scale=iw*2:ih*2:flags=lanczos,"
                "hqdn3d=2:2:4:4,median=5,unsharp=5:5:0.9");
        used_fft = 0;
    }
    if (!used_fft) {
        snprintf(cmd, sizeof(cmd),
                 "ffmpeg -v error -y -i '%s' -vf \"%s\" '%s' 2>/dev/null", path, vf, out);
        if (system(cmd) != 0) { unlink(out); return jerr("去摩尔纹失败（ffmpeg 处理出错）"); }
    }

    struct stat st;
    if (stat(out, &st) != 0 || st.st_size < 1000) { unlink(out); return jerr("没生成输出"); }
    char eout[1800], esrc[1800];
    jesc(out, eout, sizeof(eout));
    jesc(path, esrc, sizeof(esrc));
    char *o = malloc(4000);
    if (!o) return NULL;
    snprintf(o, 4000,
        "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\",\"strength\":%d,\"bytes\":%ld,"
        "\"engine\":\"%s\","
        "\"answer\":\"已去摩尔纹（强度 %d，%ld KB）\"}",
        eout, esrc, strength, (long)st.st_size,
        used_fft ? "去摩尔纹（自适应频谱陷波，FFT）" : "去摩尔纹（降采样+中值，弱模式）",
        strength, (long)(st.st_size / 1024));
    return o;
}

/* ---------- 抠图（透明背景 PNG）----------
 * 主路径：U2NetP (RK3566 RKNPU) 显著主体分割；脚本 /opt/llama/agent/matting.py
 *         负责预处理、调用 /opt/llama/matting/matting_rknn（glibc loader）、
 *         后处理和 RGBA PNG 合成。NPU 模型/程序缺失或 mode=color 时退回纯 CPU
 *         的边缘取样 + 连通泛洪（适合纯色/简单背景）。
 */
static void log_reason(const char *logf, char *reason, size_t cap) {
    reason[0] = 0;
    FILE *lf = fopen(logf, "r");
    if (!lf) return;
    size_t n = fread(reason, 1, cap - 1, lf);
    fclose(lf);
    for (size_t i = 0; i < n; i++)
        if (reason[i] == '\n' || reason[i] == '\r' || reason[i] == '\t') reason[i] = ' ';
    while (n > 0 && reason[n - 1] == ' ') n--;
    if (n > 0 && ((unsigned char)reason[n - 1] & 0x80)) {
        size_t st = n;
        while (st > 0 && n - st < 4 && ((unsigned char)reason[st - 1] & 0xC0) == 0x80) st--;
        if (st > 0) st--;
        unsigned char lead = (unsigned char)reason[st];
        int need = lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1;
        if (n - st < (size_t)need) n = st;
    }
    reason[n] = 0;
}

static char *run_matting(const char *json_in) {
    char path[600] = {0};
    if (jget(json_in, "path", path, sizeof(path)) != 0 || !path[0])
        return jerr("要给 path=图片路径（jpg/png/bmp/webp）");
    if (!ext_ok(path)) return jerr("只支持 jpg / png / bmp / webp");

    char mode[32] = "auto";
    jget(json_in, "mode", mode, sizeof(mode));
    if (!mode[0]) snprintf(mode, sizeof(mode), "auto");
    if (!strcasecmp(mode, "npu")) snprintf(mode, sizeof(mode), "ai");
    else if (!strcasecmp(mode, "classic")) snprintf(mode, sizeof(mode), "color");
    if (strcasecmp(mode, "ai") && strcasecmp(mode, "color") && strcasecmp(mode, "auto"))
        snprintf(mode, sizeof(mode), "auto");
    int trim = jget_int(json_in, "trim", 0) ? 1 : 0;

    char *memerr = need_mem(700, "AI 抠图（U2NetP on RKNPU + 图像内存）");
    if (memerr) return memerr;
    if (access("/opt/llama/agent/matting.py", R_OK) != 0)
        return jerr("缺少 /opt/llama/agent/matting.py（luci-app-llama 包未更新完整）");

    char out[900], stem[400];
    const char *bn = strrchr(path, '/');
    bn = bn ? bn + 1 : path;
    snprintf(stem, sizeof(stem), "%s", bn);
    char *dot = strrchr(stem, '.');
    if (dot && dot != stem) *dot = 0;
    snprintf(out, sizeof(out), WORK_DIR "/gen/matting_%ld_%s.png", (long)time(NULL), stem);
    mkdir(WORK_DIR "/gen", 0777);

    char logf[900];
    snprintf(logf, sizeof(logf), WORK_DIR "/gen/matting_%ld_%d.log", (long)time(NULL), (int)getpid());
    char cmd[4000];
    snprintf(cmd, sizeof(cmd),
             "python3 /opt/llama/agent/matting.py '%s' '%s' %s %d >%s 2>&1",
             path, out, mode, trim, logf);
    int rc = system(cmd);
    char logbuf[600] = {0};
    log_reason(logf, logbuf, sizeof(logbuf));
    unlink(logf);

    if (rc != 0) {
        unlink(out);
        char m[700];
        if (logbuf[0]) snprintf(m, sizeof(m), "抠图失败：%s", logbuf);
        else snprintf(m, sizeof(m), "抠图失败：matting.py 退出码 %d", rc);
        return jerr(m);
    }
    struct stat st;
    if (stat(out, &st) != 0 || st.st_size < 100) { unlink(out); return jerr("没生成抠图输出文件"); }

    char used[16] = "auto";
    float cov = -1.0f;
    int ow = 0, oh = 0;
    if (logbuf[0]) {
        char tmp[600];
        snprintf(tmp, sizeof(tmp), "%s", logbuf);
        if (sscanf(tmp, "mode=%15s coverage=%f size=%dx%d", used, &cov, &ow, &oh) < 1) {
            snprintf(used, sizeof(used), "auto");
        }
    }
    int is_ai = !strcasecmp(used, "ai");

    char esc[1800], eout[1800];
    jesc(path, esc, sizeof(esc));
    jesc(out, eout, sizeof(eout));
    char *o = malloc(6000);
    if (!o) return NULL;
    char covbuf[64] = "";
    if (cov >= 0.0f) snprintf(covbuf, sizeof(covbuf), "主体占画面 %d%%，", (int)(cov * 100.0f + 0.5f));
    if (ow > 0 && oh > 0) {
        snprintf(o, 6000,
            "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\",\"mode\":\"%s\",\"trim\":%d,"
            "\"coverage\":%.3f,\"w\":%d,\"h\":%d,\"bytes\":%ld,"
            "\"engine\":\"%s\","
            "\"answer\":\"已抠图，输出透明背景 PNG（%s%d×%d，%ld KB，%s）\"}",
            eout, esc, used, trim, cov >= 0 ? cov : 0.0, ow, oh, (long)st.st_size,
            is_ai ? "U2NetP（RKNPU）" : "边缘取样泛洪（CPU）",
            covbuf, ow, oh, (long)(st.st_size / 1024),
            is_ai ? "AI 主体识别" : "简单背景模式");
    } else {
        snprintf(o, 6000,
            "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\",\"mode\":\"%s\",\"trim\":%d,"
            "\"bytes\":%ld,\"engine\":\"%s\","
            "\"answer\":\"已抠图，输出透明背景 PNG（%ld KB，%s）\"}",
            eout, esc, used, trim, (long)st.st_size,
            is_ai ? "U2NetP（RKNPU）" : "边缘取样泛洪（CPU）",
            (long)(st.st_size / 1024), is_ai ? "AI 主体识别" : "简单背景模式");
    }
    return o;
}

/* ---------- 单图转 7 秒视频（img2video.py：Ken Burns 推拉/平移，AVI/GIF/MP4） ---------- */
static char *run_animate(const char *json_in) {
    char path[600] = {0};
    if (jget(json_in, "path", path, sizeof(path)) != 0 || !path[0])
        return jerr("要给 path=图片路径（jpg/png/bmp/webp）");
    if (!ext_ok(path)) return jerr("只支持 jpg / png / bmp / webp");

    char fmt[16] = "avi";
    jget(json_in, "format", fmt, sizeof(fmt));
    if (!fmt[0]) snprintf(fmt, sizeof(fmt), "avi");
    for (char *q = fmt; *q; q++) *q = (char)tolower((unsigned char)*q);
    if (strcmp(fmt, "av") == 0) snprintf(fmt, sizeof(fmt), "avi");
    if (strcmp(fmt, "avi") && strcmp(fmt, "gif") && strcmp(fmt, "mp4"))
        snprintf(fmt, sizeof(fmt), "avi");

    int w = jget_int(json_in, "w", 0);
    if (w <= 0) w = jget_int(json_in, "width", 640);
    int h = jget_int(json_in, "h", 0);
    if (h <= 0) h = jget_int(json_in, "height", 360);
    if (w < 16) w = 16;
    if (h < 16) h = 16;
    if (w > 3840) w = 3840;
    if (h > 2160) h = 2160;
    if ((long)w * h > 3840L * 2160L) return jerr("分辨率太大（最大 3840x2160 / 824 万像素）");
    int fps = jget_int(json_in, "fps", 12);
    if (fps < 2) fps = 2;
    if (fps > 30) fps = 30;
    float dur = jget_float(json_in, "duration", 7.0f);
    if (dur < 1.0f) dur = 1.0f;
    if (dur > 15.0f) dur = 15.0f;
    float motion = jget_float(json_in, "motion", 1.0f);
    if (motion < 0.0f) motion = 0.0f;
    if (motion > 2.0f) motion = 2.0f;

    char *memerr = need_mem(300, "单图转视频（ffmpeg + Python 图像处理）");
    if (memerr) return memerr;
    if (access("/opt/llama/agent/img2video.py", R_OK) != 0)
        return jerr("缺少 /opt/llama/agent/img2video.py（luci-app-llama 包未更新完整）");

    char out[900], stem[400];
    const char *bn = strrchr(path, '/');
    bn = bn ? bn + 1 : path;
    snprintf(stem, sizeof(stem), "%s", bn);
    char *dot = strrchr(stem, '.');
    if (dot && dot != stem) *dot = 0;
    snprintf(out, sizeof(out), WORK_DIR "/gen/vid_%ld_%s.%s", (long)time(NULL), stem, fmt);
    mkdir(WORK_DIR "/gen", 0777);

    char logf[900];
    snprintf(logf, sizeof(logf), WORK_DIR "/gen/vid_%ld_%d.log", (long)time(NULL), (int)getpid());
    char cmd[4000];
    snprintf(cmd, sizeof(cmd),
             "python3 /opt/llama/agent/img2video.py '%s' '%s' %d %d %d %.2f %.3f >%s 2>&1",
             path, out, w, h, fps, (double)dur, (double)motion, logf);
    int rc = system(cmd);
    char logbuf[600] = {0};
    log_reason(logf, logbuf, sizeof(logbuf));
    unlink(logf);

    if (rc != 0) {
        unlink(out);
        char m[700];
        if (logbuf[0]) snprintf(m, sizeof(m), "生成视频失败：%s", logbuf);
        else snprintf(m, sizeof(m), "生成视频失败：img2video.py 退出码 %d", rc);
        return jerr(m);
    }
    struct stat st;
    if (stat(out, &st) != 0 || st.st_size < 100) { unlink(out); return jerr("没生成视频输出文件"); }

    char used[15] = "avi";
    int ow = w, oh = h, ofps = fps, oframes = 0;
    float odur = dur;
    long obytes = (long)st.st_size;
    if (logbuf[0]) {
        char tmp[600];
        snprintf(tmp, sizeof(tmp), "%s", logbuf);
        float sdur = 0;
        if (sscanf(tmp, "ok format=%15s w=%d h=%d fps=%d frames=%d duration=%f bytes=%ld",
                   used, &ow, &oh, &ofps, &oframes, &sdur, &obytes) >= 4) {
            odur = sdur;
        }
    }

    char esc[1800], eout[1800];
    jesc(path, esc, sizeof(esc));
    jesc(out, eout, sizeof(eout));
    char *o = malloc(5000);
    if (!o) return NULL;
    const char *fmt_label = !strcmp(used, "gif") ? "GIF 动图" : (!strcmp(used, "mp4") ? "MP4 视频" : "AVI 视频");
    snprintf(o, 5000,
        "{\"ok\":1,\"file\":\"%s\",\"src\":\"%s\",\"format\":\"%s\",\"w\":%d,\"h\":%d,"
        "\"fps\":%d,\"frames\":%d,\"duration\":%.2f,\"bytes\":%ld,"
        "\"engine\":\"单图转视频（Ken Burns 推拉/平移，无 AI 模型）\","
        "\"answer\":\"已生成%s（%d×%d，%d 帧，%d fps，%.1f 秒，%ld KB）\"}",
        eout, esc, used, ow, oh, ofps, oframes, (double)odur, obytes,
        fmt_label, ow, oh, oframes, ofps, (double)odur, (long)(obytes / 1024));
    return o;
}

static char *run_status(const char *json_in) {
    (void)json_in;
    int bin = access("/opt/realesrgan/sr_img", X_OK) == 0;
    int m1 = access("/opt/realesrgan/models/realesr-general-x4v3_640x360.rknn", R_OK) == 0;
    int m2 = access("/opt/realesrgan/models/realesr-general-x4v3_384x384.rknn", R_OK) == 0;
    int m3 = access("/opt/realesrgan/models/realesr-general-x4v3_192x192.rknn", R_OK) == 0;
    int mbin = access("/opt/llama/matting/matting_rknn", X_OK) == 0;
    int mmod = access("/opt/llama/matting/u2netp_rk3566.rknn", R_OK) == 0;
    int mready = (mbin && mmod);
    int vscript = access("/opt/llama/agent/img2video.py", R_OK) == 0;
    int vff = access("/usr/bin/ffmpeg", X_OK) == 0 || access("/usr/bin/ffmpeg-rkrga", X_OK) == 0;
    int vready = (vscript && vff);
    char *o = malloc(1600);
    if (!o) return NULL;
    snprintf(o, 1600,
        "{\"ok\":1,\"binary\":%d,\"models\":{\"640x360\":%d,\"384x384\":%d,\"192x192\":%d},"
        "\"matting\":{\"binary\":%d,\"model\":%d,\"ready\":%d},"
        "\"animate\":{\"binary\":%d,\"model\":%d,\"ready\":%d},"
        "\"answer\":\"图片修复：%s；抠图：%s；单图转视频：%s\"}",
        bin, m1, m2, m3, mbin, mmod, mready, vscript, vff, vready,
        (bin && m1) ? "就绪（Real-ESRGAN general-x4v3 on NPU）" : "未就绪：缺 realesrgan-rk3566 或模型",
        mready ? "就绪（U2NetP on RKNPU）" : "仅简单背景模式（缺 NPU 模型/程序）",
        vready ? "就绪（默认 7 秒，AVI/MP4/GIF，可自定义分辨率）" : "未就绪：缺 img2video.py 或 ffmpeg");
    return o;
}

static char *run(const char *json_in) {
    char op[32] = {0};
    jget(json_in, "op", op, sizeof(op));
    if (!strcmp(op, "fix") || !strcmp(op, "修复") || !strcmp(op, "upscale")
        || !strcmp(op, "zoom") || !strcmp(op, "enhance"))
        return run_fix(json_in);
    if (!strcmp(op, "status") || !strcmp(op, "probe")) return run_status(json_in);
    if (!strcmp(op, "moire") || !strcmp(op, "demoiré") || !strcmp(op, "去摩尔纹")
        || !strcmp(op, "screen")) return run_moire(json_in);
    if (!strcmp(op, "whiten") || !strcmp(op, "scan") || !strcmp(op, "去阴影")
        || !strcmp(op, "背景取白") || !strcmp(op, "deshadow")) return run_whiten(json_in);
    if (!strcmp(op, "matting") || !strcmp(op, "cutout") || !strcmp(op, "removebg")
        || !strcmp(op, "remove_bg") || !strcmp(op, "bgremove") 
        || !strcmp(op, "抠图") || !strcmp(op, "去背景") || !strcmp(op, "扣图")
        || !strcmp(op, "透明背景") || !strcmp(op, "换背景")) return run_matting(json_in);
    if (!strcmp(op, "animate") || !strcmp(op, "img2video") || !strcmp(op, "i2v")
        || !strcmp(op, "gif") || !strcmp(op, "avi") || !strcmp(op, "mp4")
        || !strcmp(op, "动态图") || !strcmp(op, "动图")
        || !strcmp(op, "图片转视频") || !strcmp(op, "照片转视频")
        || !strcmp(op, "图生视频") || !strcmp(op, "7秒视频") || !strcmp(op, "七秒视频"))
        return run_animate(json_in);
    return jerr("支持的 op：fix（修复/放大，path+scale=2|4）、whiten（去阴影/背景取白）、"
                "moire（去摩尔纹）、matting（抠图/透明背景，path+mode=ai|color|auto）、"
                "animate（单图转 7 秒视频：path+format=avi|mp4|gif+w+h+fps+duration）、status（查就绪）");
}

static plugin_desc_t desc = {
    PLUGIN_API_VERSION,
    "image",
    "图片处理：Real-ESRGAN 超分放大（RKNPU）、去阴影/背景取白、去摩尔纹、"
    "U2NetP 抠图（主体识别，透明背景 PNG，RKNPU），以及单图转 7 秒视频"
    "（Ken Burns 推拉/平移，无 AI 模型，AVI/MP4/GIF，可自定义分辨率）。"
    "本插件不做谱面识别：拍的乐谱（五线谱 / 简谱）先用 whiten 去阴影或 fix 放大，"
    "再交给 music 插件的 omr（五线谱）/ jianpu（简谱）转成 MIDI。",
    "{\"op\":\"fix\",\"path\":\"/tmp/old.jpg\",\"scale\":4} 放大；{\"op\":\"whiten\",\"path\":\"/tmp/paper.jpg\",\"strength\":50} 去阴影/背景取白；{\"op\":\"animate\",\"path\":\"/tmp/photo.jpg\",\"format\":\"avi\",\"w\":640,\"h\":360,\"fps\":12,\"duration\":7} 单图转 7 秒视频；{\"op\":\"matting\",\"path\":\"/tmp/photo.jpg\",\"mode\":\"ai\",\"trim\":0} 抠图；op=status 查就绪",
    run,
    NULL
};

plugin_desc_t *plugin_entry(void) { return &desc; }
