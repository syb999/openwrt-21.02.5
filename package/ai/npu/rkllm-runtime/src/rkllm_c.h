/*
 * rkllm_c.h —— Rockchip rkllm.h 的 C 版最小可行子集
 *
 * 上游 rkllm.h 第一行是 #include <cstdint>（C++ only），本机没有 aarch64 的
 * g++，所以这里按原头文件把用到的结构体/函数原样抄成 C。字段顺序、类型、
 * 对齐与上游一致（RKLLMParam 整份照抄；RKLLMInput / RKLLMInferParam /
 * RKLLMResult 只保留我们真正读写的字段 + 显式 padding，保证偏移不变）。
 *
 * 上游版本：rknn-llm main（rkllm-runtime 1.3.x）
 */
#ifndef RKLLM_C_H
#define RKLLM_C_H

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef void *LLMHandle;

typedef enum {
    RKLLM_RUN_NORMAL  = 0,
    RKLLM_RUN_WAITING = 1,
    RKLLM_RUN_FINISH  = 2,
    RKLLM_RUN_ERROR   = 3,
} LLMCallState;

typedef enum {
    RKLLM_INPUT_PROMPT     = 0,
    RKLLM_INPUT_TOKEN      = 1,
    RKLLM_INPUT_EMBED      = 2,
    RKLLM_INPUT_MULTIMODAL = 3,
} RKLLMInputType;

typedef enum {
    RKLLM_INFER_GENERATE              = 0,
    RKLLM_INFER_GET_LAST_HIDDEN_LAYER = 1,
    RKLLM_INFER_GET_LOGITS            = 2,
} RKLLMInferMode;

/* ---- 以下两个结构体与上游逐字段一致（rkllm_createDefaultParam 按值返回）---- */
typedef struct {
    int32_t  base_domain_id;
    int8_t   embed_flash;
    int8_t   enabled_cpus_num;
    uint32_t enabled_cpus_mask;
    uint8_t  n_batch;
    int8_t   use_cross_attn;
    uint8_t  reserved[104];
} RKLLMExtendParam;

typedef struct {
    const char *model_path;
    int32_t     max_context_len;
    int32_t     max_new_tokens;
    int32_t     top_k;
    int32_t     n_keep;
    float       top_p;
    float       temperature;
    float       repeat_penalty;
    float       frequency_penalty;
    float       presence_penalty;
    int32_t     mirostat;
    float       mirostat_tau;
    float       mirostat_eta;
    bool        skip_special_token;
    bool        ignore_eos_token;
    bool        is_async;
    RKLLMExtendParam extend_param;
} RKLLMParam;

/* ---- 只读 text 字段，但 token_id 等占位保持偏移正确 ---- */
typedef struct {
    const float *hidden_states;
    int          embd_size;
    int          num_tokens;
} RKLLMResultLastHiddenLayer;

typedef struct {
    const float *logits;
    int          vocab_size;
    int          num_tokens;
} RKLLMResultLogits;

typedef struct {
    float prefill_time_ms;
    int   prefill_tokens;
    float generate_time_ms;
    int   generate_tokens;
    float memory_usage_mb;
} RKLLMPerfStat;

typedef struct {
    const char *text;
    int32_t     token_id;
    RKLLMResultLastHiddenLayer last_hidden_layer;
    RKLLMResultLogits          logits;
    RKLLMPerfStat              perf;
} RKLLMResult;

typedef int (*LLMResultCallback)(RKLLMResult *result, void *userdata, LLMCallState state);
typedef int (*LLMTokenizerCallback)(void *userdata, const char *text, int32_t text_len,
                                    int32_t *tokens, int32_t n_tokens_max);
typedef int (*LLMGetEmbedCallback)(void *userdata, int32_t *tokens, uint64_t num_tokens,
                                   void *embed, uint64_t len);

typedef struct {
    LLMResultCallback    result_callback;
    void                *result_userdata;
    LLMTokenizerCallback tokenizer_callback;
    void                *tokenizer_userdata;
    LLMGetEmbedCallback  embed_callback;
    void                *embed_userdata;
} RKLLMCallback;

/*
 * RKLLMInput：上游是 { const char *role; bool enable_thinking; RKLLMInputType
 * input_type; union{...}; }。role 占 0..7，enable_thinking 在 8，input_type
 * 4 字节对齐落在 12..15，union 按 8 对齐从 16 开始 —— prompt_input 就在 16。
 * 这里只保留 prompt 分支，指针必须紧跟 input_type，不能插任何 padding。
 */
typedef struct {
    const char *role;
    bool        enable_thinking;
    int32_t     input_type;   /* RKLLMInputType */
    const char *prompt_input; /* union 起始偏移 16 */
} RKLLMInput;

/* RKLLMInferParam：4 + pad + 3 个指针 + int + int32 */
typedef struct {
    int32_t  mode;                 /* RKLLMInferMode */
    int32_t  _pad;
    void    *lora_params;
    void    *prompt_cache_params;
    void    *sampling_params;
    int      keep_history;
    int32_t  max_new_tokens;
} RKLLMInferParam;

/* RKLLMSamplingParam：上游 1.3.x 定义（int32 + 8 个 float/int32 混排） */
typedef struct {
    int32_t top_k;
    float   top_p;
    float   temperature;
    float   repeat_penalty;
    float   frequency_penalty;
    float   presence_penalty;
    int32_t mirostat;
    float   mirostat_tau;
    float   mirostat_eta;
} RKLLMSamplingParam;

RKLLMParam rkllm_createDefaultParam(void);
int rkllm_init(LLMHandle *handle, RKLLMParam *param, RKLLMCallback *callback);
int rkllm_run(LLMHandle handle, RKLLMInput *input, RKLLMInferParam *infer_params, void *userdata);
int rkllm_abort(LLMHandle handle);
int rkllm_clear_kv_cache(LLMHandle handle, int keep_system_prompt, int *start_pos, int *end_pos);
int rkllm_destroy(LLMHandle handle);

#ifdef __cplusplus
}
#endif
#endif /* RKLLM_C_H */
