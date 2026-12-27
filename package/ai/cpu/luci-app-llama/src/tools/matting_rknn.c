/*
 * matting_rknn —— 单张图片抠图（U2NetP）RKNN 推理小工具（RK3566，glibc）
 *
 * 用法:
 *   LD_LIBRARY_PATH=/opt/glibc:/opt/rknpu \
 *     /opt/glibc/ld-linux-aarch64.so.1 matting_rknn model.rknn in_320x320.rgb out_mask.f32
 *
 * 输入固定 320x320 RGB24（307200 字节，已按模型要求做过 resize/归一化前的缩放）；
 * 模型在转换时已写入 ImageNet mean/std，输入以 UINT8 NHWC 传给 RKNN 运行时；
 * 输出为 320x320 float32 概率图（0..1），由 Python 做拉伸、放大和 alpha 合成。
 *
 * 这是 glibc 程序，因为 Rockchip 的 librknnrt.so 是 glibc 构建；板上必须通过
 * /opt/glibc/ld-linux-aarch64.so.1 运行（同 realesrgan 的 sr_img）。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "rknn_api.h"

#define IN_W 320
#define IN_H 320
#define IN_SZ ((size_t)IN_W * IN_H * 3)

static void *readf(const char *path, size_t *sz) {
    FILE *f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "打不开 %s\n", path); return NULL; }
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long n = ftell(f);
    if (n <= 0) { fprintf(stderr, "文件为空或读不了大小: %s\n", path); fclose(f); return NULL; }
    rewind(f);
    void *buf = malloc((size_t)n);
    if (!buf) { fprintf(stderr, "内存不足（%ld 字节）\n", n); fclose(f); return NULL; }
    if (fread(buf, 1, (size_t)n, f) != (size_t)n) {
        fprintf(stderr, "读文件失败: %s\n", path);
        free(buf); fclose(f); return NULL;
    }
    fclose(f);
    *sz = (size_t)n;
    return buf;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "用法: %s model.rknn in_320x320.rgb out_mask.f32\n", argv[0]);
        return 2;
    }
    const char *model_path = argv[1];
    const char *in_path = argv[2];
    const char *out_path = argv[3];

    size_t msz = 0;
    void *mbuf = readf(model_path, &msz);
    if (!mbuf) return 1;

    size_t isz = 0;
    uint8_t *ibuf = readf(in_path, &isz);
    if (!ibuf) { free(mbuf); return 1; }
    if (isz != IN_SZ) {
        fprintf(stderr, "输入大小不对：要 %zu 字节（320x320 RGB24），实际 %zu\n", IN_SZ, isz);
        free(ibuf); free(mbuf); return 1;
    }

    rknn_context ctx = 0;
    int r = rknn_init(&ctx, mbuf, (uint32_t)msz, 0, NULL);
    if (r) { fprintf(stderr, "rknn_init 失败: %d\n", r); free(ibuf); free(mbuf); return 1; }

    rknn_input in;
    memset(&in, 0, sizeof(in));
    in.index = 0;
    in.buf = ibuf;
    in.size = (uint32_t)IN_SZ;
    in.type = RKNN_TENSOR_UINT8;
    in.fmt = RKNN_TENSOR_NHWC;
    in.pass_through = 0;
    r = rknn_inputs_set(ctx, 1, &in);
    if (r) { fprintf(stderr, "rknn_inputs_set 失败: %d\n", r); rknn_destroy(ctx); free(ibuf); free(mbuf); return 1; }

    r = rknn_run(ctx, NULL);
    if (r) { fprintf(stderr, "rknn_run 失败: %d\n", r); rknn_destroy(ctx); free(ibuf); free(mbuf); return 1; }

    rknn_tensor_attr oa;
    memset(&oa, 0, sizeof(oa));
    oa.index = 0;
    r = rknn_query(ctx, RKNN_QUERY_OUTPUT_ATTR, &oa, sizeof(oa));
    if (r) { fprintf(stderr, "查询输出失败: %d\n", r); rknn_destroy(ctx); free(ibuf); free(mbuf); return 1; }
    if (oa.n_elems != (uint32_t)(IN_W * IN_H)) {
        fprintf(stderr, "输出元素数不对: %u（期望 %d）\n", oa.n_elems, IN_W * IN_H);
        rknn_destroy(ctx); free(ibuf); free(mbuf); return 1;
    }

    rknn_output out;
    memset(&out, 0, sizeof(out));
    out.want_float = 1;
    out.index = 0;
    r = rknn_outputs_get(ctx, 1, &out, NULL);
    if (r) { fprintf(stderr, "rknn_outputs_get 失败: %d\n", r); rknn_destroy(ctx); free(ibuf); free(mbuf); return 1; }

    FILE *of = fopen(out_path, "wb");
    if (!of) {
        fprintf(stderr, "写不了 %s\n", out_path);
        rknn_outputs_release(ctx, 1, &out);
        rknn_destroy(ctx); free(ibuf); free(mbuf); return 1;
    }
    size_t osz = (size_t)IN_W * IN_H * sizeof(float);
    int ok = (fwrite(out.buf, 1, osz, of) == osz);
    if (fclose(of) != 0) ok = 0;

    rknn_outputs_release(ctx, 1, &out);
    rknn_destroy(ctx);
    free(ibuf);
    free(mbuf);
    if (!ok) { fprintf(stderr, "写输出失败: %s\n", out_path); return 1; }
    printf("ok %dx%d\n", IN_W, IN_H);
    return 0;
}
