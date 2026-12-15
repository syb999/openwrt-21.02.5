/*
 * sr_infer —— 常驻式 RKNN 超分推理器（RK3576，glibc）
 *
 * 用法: sr_infer <model.rknn> <W> <H> [out2x|out4x]
 *   stdin:  连续写入 W*H*3 字节的 RGB24 块（tile）
 *   stdout: 每块输出 (2W)*(2H)*3（out2x，默认，2x2 取平均）或
 *           (4W)*(4H)*3（out4x，原样 4 倍输出）
 *
 * 为什么需要它：原来 Python 每个 tile 都 fork 一次 anime4k_rknn 并写
 * t.rgb/o.rgb 到 /opt/rkllm/out（eMMC/overlay），每帧 16 块 = 16 次
 * RKNN 初始化 + 约 100MB 磁盘读写，实测 ~12 秒/帧。常驻后模型只加载
 * 一次、结果走管道，并把 RK3576 两个 NPU 核都打开。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <errno.h>
#include <time.h>
#include "rknn_api.h"

static int read_full(int fd, void *buf, size_t n) {
    uint8_t *p = buf;
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, p + got, n - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) return got == 0 ? 0 : -1;
        got += (size_t)r;
    }
    return 1;
}

static int write_full(int fd, const void *buf, size_t n) {
    const uint8_t *p = buf;
    size_t sent = 0;
    while (sent < n) {
        ssize_t r = write(fd, p + sent, n - sent);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        sent += (size_t)r;
    }
    return 0;
}

static void *readf(const char *p, size_t *sz) {
    FILE *f = fopen(p, "rb");
    if (!f) { perror(p); return NULL; }
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long n = ftell(f);
    if (n <= 0) { fclose(f); return NULL; }
    rewind(f);
    void *b = malloc((size_t)n);
    if (!b) { fclose(f); return NULL; }
    if (fread(b, 1, (size_t)n, f) != (size_t)n) { free(b); fclose(f); return NULL; }
    fclose(f);
    *sz = (size_t)n;
    return b;
}

/* fp16 bit-pattern → uint8 的 64KB 查找表：比逐像素 __fp16 标量转换快很多，
 * 而且和参考二进制的转换误差在 ±1 以内。 */
static uint8_t HALF_U8[65536];

static inline uint8_t f2u8(float v) {
    if (!(v > 0.0f)) return 0;
    if (v >= 255.0f) return 255;
    return (uint8_t)(int)(v + 0.5f);
}

static void init_half_lut(void) {
    for (uint32_t i = 0; i < 65536; i++) {
        uint16_t h = (uint16_t)i;
        __fp16 hh;
        memcpy(&hh, &h, 2);
        float f = (float)hh;
        HALF_U8[i] = f2u8(f * 255.0f);
    }
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: %s model.rknn W H [out2x|out4x]\n", argv[0]);
        return 2;
    }
    const char *model_path = argv[1];
    int W = atoi(argv[2]), H = atoi(argv[3]);
    int out4 = (argc > 4 && strcmp(argv[4], "out4x") == 0);
    if (W <= 0 || H <= 0) { fprintf(stderr, "bad size\n"); return 2; }

    init_half_lut();

    size_t msz = 0;
    void *mbuf = readf(model_path, &msz);
    if (!mbuf) return 1;

    rknn_context ctx = 0;
    int r = rknn_init(&ctx, mbuf, (uint32_t)msz, 0, NULL);
    if (r) { fprintf(stderr, "rknn_init failed: %d\n", r); return 1; }

    /* RK3576 双 NPU 核：单核 62k 像素块约 225ms，双核约 137ms（实测） */
    r = rknn_set_core_mask(ctx, RKNN_NPU_CORE_0_1);
    if (r) r = rknn_set_core_mask(ctx, RKNN_NPU_CORE_ALL);
    if (r) fprintf(stderr, "warn: set_core_mask failed: %d\n", r);

    rknn_tensor_attr oa;
    memset(&oa, 0, sizeof(oa));
    oa.index = 0;
    r = rknn_query(ctx, RKNN_QUERY_OUTPUT_ATTR, &oa, sizeof(oa));
    if (r) { fprintf(stderr, "query output attr failed: %d\n", r); return 1; }
    if (oa.n_dims != 4 || oa.type != RKNN_TENSOR_FLOAT16 || oa.dims[1] != 3) {
        fprintf(stderr, "unsupported output attr: ndims=%u type=%d dims=%u,%u,%u,%u\n",
                oa.n_dims, oa.type, oa.dims[0], oa.dims[1], oa.dims[2], oa.dims[3]);
        return 1;
    }
    int OH = (int)oa.dims[2], OW = (int)oa.dims[3];
    if (OH != H * 4 || OW != W * 4) {
        fprintf(stderr, "unexpected model output %dx%d for input %dx%d\n", OW, OH, W, H);
        return 1;
    }

    size_t in_sz = (size_t)W * H * 3;
    size_t out_sz = out4 ? (size_t)OW * OH * 3
                         : (size_t)(OW / 2) * (OH / 2) * 3;
    uint8_t *batch_in = NULL;
    size_t batch_cap = 0;
    uint8_t *obuf = malloc(out_sz);
    if (!obuf) { fprintf(stderr, "oom\n"); return 1; }

    fprintf(stderr, "sr_infer: model=%s in=%dx%d out=%dx%d mode=%s\n",
            model_path, W, H, OW, OH, out4 ? "out4x" : "out2x");

    /* 协议：先发 4 字节小端 count，再发 count 个输入块；每块输出 out_sz 字节。
     * 一帧的 16 个 tile 一次发完，避免逐块管道往返的调度开销。 */
    for (;;) {
        uint32_t count = 0;
        int rr = read_full(STDIN_FILENO, &count, 4);
        if (rr == 0) break;                 /* EOF */
        if (rr < 0 || count == 0 || count > 64) {
            fprintf(stderr, "bad batch header count=%u\n", count);
            return 1;
        }
        size_t need = (size_t)count * in_sz;
        if (need > batch_cap) {
            free(batch_in);
            batch_in = malloc(need);
            if (!batch_in) { fprintf(stderr, "oom batch\n"); return 1; }
            batch_cap = need;
        }
        rr = read_full(STDIN_FILENO, batch_in, need);
        if (rr != 1) { fprintf(stderr, "short batch read\n"); return 1; }

        for (uint32_t bi = 0; bi < count; bi++) {
            rknn_input in;
            memset(&in, 0, sizeof(in));
            in.index = 0;
            in.buf = batch_in + (size_t)bi * in_sz;
            in.size = (uint32_t)in_sz;
            in.type = RKNN_TENSOR_UINT8;
            in.fmt = RKNN_TENSOR_NHWC;
            in.pass_through = 0;
            r = rknn_inputs_set(ctx, 1, &in);
            if (r) { fprintf(stderr, "rknn_inputs_set: %d\n", r); return 1; }

            r = rknn_run(ctx, NULL);
            if (r) { fprintf(stderr, "rknn_run: %d\n", r); return 1; }

            rknn_output out;
            memset(&out, 0, sizeof(out));
            out.want_float = 0;
            out.index = 0;
            r = rknn_outputs_get(ctx, 1, &out, NULL);
            if (r) { fprintf(stderr, "rknn_outputs_get: %d\n", r); return 1; }

            /* 输出是 NCHW FLOAT16 [0,1]；转成 NHWC RGB24（查表 *255、2x2 平均） */
            const uint16_t *h0 = (const uint16_t *)out.buf;
            const uint16_t *h1 = h0 + (size_t)OW * OH;
            const uint16_t *h2 = h1 + (size_t)OW * OH;
            if (out4) {
                size_t k = 0;
                for (int y = 0; y < OH; y++) {
                    const uint16_t *r0 = h0 + (size_t)y * OW;
                    const uint16_t *r1 = h1 + (size_t)y * OW;
                    const uint16_t *r2 = h2 + (size_t)y * OW;
                    for (int x = 0; x < OW; x++) {
                        obuf[k++] = HALF_U8[r0[x]];
                        obuf[k++] = HALF_U8[r1[x]];
                        obuf[k++] = HALF_U8[r2[x]];
                    }
                }
            } else {
                /* 先转 uint8 再 2x2 平均（(sum+2)>>2 = round(sum/4)），和原 Python 一致 */
                int TW = OW / 2, TH = OH / 2;
                size_t k = 0;
                for (int y = 0; y < TH; y++) {
                    const uint16_t *r0a = h0 + (size_t)(y * 2) * OW;
                    const uint16_t *r0b = h0 + (size_t)(y * 2 + 1) * OW;
                    const uint16_t *r1a = h1 + (size_t)(y * 2) * OW;
                    const uint16_t *r1b = h1 + (size_t)(y * 2 + 1) * OW;
                    const uint16_t *r2a = h2 + (size_t)(y * 2) * OW;
                    const uint16_t *r2b = h2 + (size_t)(y * 2 + 1) * OW;
                    for (int x = 0; x < TW; x++) {
                        int i = x * 2;
                        unsigned s0 = (unsigned)HALF_U8[r0a[i]] + HALF_U8[r0a[i + 1]] + HALF_U8[r0b[i]] + HALF_U8[r0b[i + 1]];
                        unsigned s1 = (unsigned)HALF_U8[r1a[i]] + HALF_U8[r1a[i + 1]] + HALF_U8[r1b[i]] + HALF_U8[r1b[i + 1]];
                        unsigned s2 = (unsigned)HALF_U8[r2a[i]] + HALF_U8[r2a[i + 1]] + HALF_U8[r2b[i]] + HALF_U8[r2b[i + 1]];
                        obuf[k++] = (uint8_t)((s0 + 2) >> 2);
                        obuf[k++] = (uint8_t)((s1 + 2) >> 2);
                        obuf[k++] = (uint8_t)((s2 + 2) >> 2);
                    }
                }
            }
            rknn_outputs_release(ctx, 1, &out);

            if (write_full(STDOUT_FILENO, obuf, out_sz) < 0) {
                fprintf(stderr, "write stdout failed (client gone?)\n");
                return 0;
            }
        }
    }
    rknn_destroy(ctx);
    free(batch_in); free(obuf); free(mbuf);
    return 0;
}
