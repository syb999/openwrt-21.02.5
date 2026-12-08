/*
 * rkllm-demo —— RKLLM 运行时冒烟测试（glibc 程序，用 rkllm-run 启动）
 *
 *   rkllm-run rkllm-demo /path/model.rkllm "你好"
 *
 * 为什么是自己写的小客户端而不是用 SDK 的 llm_demo.cpp：
 *   1) SDK 的 rkllm.h 第一行是 #include <cstdint>，只有 C++ 能编；本机没有
 *      aarch64 的 g++（只有 aarch64-linux-gnu-gcc），而 OpenWrt 的 musl g++
 *      又链不上 glibc 的 librkllmrt.so。
 *   2) 这里只用到 4 个 API（init / run / destroy + 回调），结构体按 rkllm.h
 *      原样抄成 C 版，字段顺序和长度一一对应，ABI 一致。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <stdint.h>

#include "rkllm_c.h"

static int g_tokens = 0;

static int result_cb(RKLLMResult *result, void *userdata, LLMCallState state)
{
    (void)userdata;
    switch (state) {
    case RKLLM_RUN_NORMAL:
        if (result && result->text) {
            fputs(result->text, stdout);
            fflush(stdout);
            g_tokens++;
        }
        break;
    case RKLLM_RUN_FINISH:
        printf("\n[rkllm] finish\n");
        break;
    case RKLLM_RUN_ERROR:
        printf("\n[rkllm] ERROR state from runtime\n");
        break;
    case RKLLM_RUN_WAITING:
        break;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr,
                "usage: rkllm-run rkllm-demo <model.rkllm> [prompt]\n"
                "       (run through rkllm-run: it supplies the glibc loader)\n");
        return 2;
    }

    const char *model = argv[1];
    const char *prompt = (argc > 2) ? argv[2] : "你好，介绍一下你自己。";

    RKLLMParam param = rkllm_createDefaultParam();
    param.model_path = model;
    param.max_context_len = 4096;
    param.max_new_tokens = 256;
    param.top_k = 1;
    param.top_p = 0.9f;
    param.temperature = 0.8f;
    param.repeat_penalty = 1.1f;
    param.skip_special_token = true;
    param.extend_param.base_domain_id = 0;

    LLMHandle handle = NULL;
    RKLLMCallback cb;
    memset(&cb, 0, sizeof(cb));
    cb.result_callback = result_cb;

    printf("[rkllm] model : %s\n", model);
    printf("[rkllm] prompt: %s\n----\n", prompt);

    int ret = rkllm_init(&handle, &param, &cb);
    printf("[rkllm] rkllm_init -> %d (handle=%p)\n", ret, handle);
    if (ret != 0 || !handle)
        return 1;

    RKLLMInput input;
    memset(&input, 0, sizeof(input));
    input.input_type = RKLLM_INPUT_PROMPT;
    input.prompt_input = prompt;

    RKLLMInferParam infer;
    memset(&infer, 0, sizeof(infer));
    infer.mode = RKLLM_INFER_GENERATE;
    infer.keep_history = 0;

    ret = rkllm_run(handle, &input, &infer, NULL);
    printf("[rkllm] rkllm_run -> %d, %d callbacks\n", ret, g_tokens);

    rkllm_destroy(handle);
    return ret == 0 ? 0 : 1;
}
