/*
 * rkllm-server —— RKLLM NPU 推理的 OpenAI 兼容 HTTP 服务（glibc，aarch64）
 *
 * 设计目标：让现成的 llama.cpp 前端（/www/llama.htm 那套）不改一行就能用 NPU：
 *   GET  /health                  -> {"status":"ok"}
 *   GET  /v1/models               -> OpenAI 模型列表
 *   POST /v1/chat/completions     -> OpenAI chat（stream=true 走 SSE）
 * 与 llama-server 的差异：单模型、单 NPU、请求串行（全局锁）；每次都把完整
 * 对话塞进 prompt，keep_history=0，不做服务端会话。
 *
 * 运行方式（musl 系统 + glibc 闭源库）：
 *   rkllm-run rkllm-server /root/models/x.rkllm 8090 [/etc/rkllm.key]
 *
 * 参数：
 *   argv[1] 模型路径
 *   argv[2] 端口
 *   argv[3] 可选：访问口令文件（一行），设置后要求 Authorization: Bearer
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <ctype.h>
#include <errno.h>
#include <unistd.h>
#include <signal.h>
#include <time.h>
#include <pthread.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#include "rkllm_c.h"

#define MAX_BODY   (1 << 20)
#define MAX_HDR    (1 << 16)
#define MAX_PROMPT (1 << 20)

static LLMHandle        g_handle;
static pthread_mutex_t  g_lock = PTHREAD_MUTEX_INITIALIZER;
static char             g_model_name[128] = "rkllm";
static char             g_key[256];
static int              g_ctx = 4096;
static int              g_max_new = 512;
static int              g_req_count = 0;   /* 已处理请求数（/health 展示） */
/* Qwen3 默认会先输出 思考过程，慢一倍。0 = 关掉思考（追加 /no_think），1 = 保留 */
static int              g_thinking = 0;
/* Qwen3 的思考壳标记；用 \x3c 转义，避免源码里出现裸尖括号 */
#define THINK_OPEN  "\x3cthink\x3e"
#define THINK_CLOSE "\x3c/think\x3e"

/* ------------------------------------------------------------------ */
/* 极简 JSON 解析（只覆盖 OpenAI 请求里会出现的东西）                    */
/* ------------------------------------------------------------------ */
typedef struct jval {
    int type;            /* 0 null 1 bool 2 num 3 str 4 arr 5 obj */
    double num;
    int b;
    char *str;
    struct jval **items;
    char **keys;
    int n;
} jval;

typedef struct { const char *s; size_t i, n; } jp;

static void jskip(jp *p) {
    while (p->i < p->n && isspace((unsigned char)p->s[p->i])) p->i++;
}

static jval *jnew(int t) {
    jval *v = calloc(1, sizeof(*v));
    v->type = t;
    return v;
}

static void jfree(jval *v) {
    if (!v) return;
    free(v->str);
    for (int i = 0; i < v->n; i++) {
        jfree(v->items[i]);
        if (v->keys) free(v->keys[i]);
    }
    free(v->items);
    free(v->keys);
    free(v);
}

static int jhex(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void utf8_put(char **out, size_t *len, size_t *cap, unsigned cp) {
    char b[4]; int n = 0;
    if (cp < 0x80) b[n++] = (char)cp;
    else if (cp < 0x800) { b[n++] = (char)(0xC0 | (cp >> 6)); b[n++] = (char)(0x80 | (cp & 0x3F)); }
    else if (cp < 0x10000) { b[n++] = (char)(0xE0 | (cp >> 12)); b[n++] = (char)(0x80 | ((cp >> 6) & 0x3F)); b[n++] = (char)(0x80 | (cp & 0x3F)); }
    else { b[n++] = (char)(0xF0 | (cp >> 18)); b[n++] = (char)(0x80 | ((cp >> 12) & 0x3F)); b[n++] = (char)(0x80 | ((cp >> 6) & 0x3F)); b[n++] = (char)(0x80 | (cp & 0x3F)); }
    if (*len + n + 1 > *cap) { *cap = (*cap + n) * 2 + 64; *out = realloc(*out, *cap); }
    memcpy(*out + *len, b, n);
    *len += n;
    (*out)[*len] = 0;
}

static char *jparse_string(jp *p) {
    if (p->i >= p->n || p->s[p->i] != '"') return NULL;
    p->i++;
    size_t cap = 32, len = 0;
    char *out = malloc(cap);
    out[0] = 0;
    while (p->i < p->n) {
        unsigned char c = (unsigned char)p->s[p->i++];
        if (c == '"') return out;
        if (c == '\\') {
            if (p->i >= p->n) break;
            char e = p->s[p->i++];
            switch (e) {
            case '"': case '\\': case '/': utf8_put(&out, &len, &cap, (unsigned)e); break;
            case 'b': utf8_put(&out, &len, &cap, '\b'); break;
            case 'f': utf8_put(&out, &len, &cap, '\f'); break;
            case 'n': utf8_put(&out, &len, &cap, '\n'); break;
            case 'r': utf8_put(&out, &len, &cap, '\r'); break;
            case 't': utf8_put(&out, &len, &cap, '\t'); break;
            case 'u': {
                unsigned cp = 0;
                for (int k = 0; k < 4 && p->i < p->n; k++) {
                    int h = jhex(p->s[p->i++]);
                    if (h < 0) break;
                    cp = cp * 16 + (unsigned)h;
                }
                if (cp >= 0xD800 && cp <= 0xDBFF && p->i + 6 <= p->n &&
                    p->s[p->i] == '\\' && p->s[p->i + 1] == 'u') {
                    unsigned lo = 0;
                    p->i += 2;
                    for (int k = 0; k < 4 && p->i < p->n; k++) {
                        int h = jhex(p->s[p->i++]);
                        if (h < 0) break;
                        lo = lo * 16 + (unsigned)h;
                    }
                    if (lo >= 0xDC00 && lo <= 0xDFFF)
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                }
                utf8_put(&out, &len, &cap, cp);
                break;
            }
            default: utf8_put(&out, &len, &cap, (unsigned)e); break;
            }
        } else {
            /* 原始字节必须原样保留：上面按码点处理会把 UTF-8 的每个
             * 字节再编码一次，中文就被拆成乱码（"ä»‹ç»"）。 */
            if (len + 2 > cap) { cap = (cap + 2) * 2 + 64; out = realloc(out, cap); }
            out[len++] = (char)c;
            out[len] = 0;
        }
    }
    free(out);
    return NULL;
}

static jval *jparse_value(jp *p, int depth);

static jval *jparse_array(jp *p, int depth) {
    jval *v = jnew(4);
    p->i++; /* [ */
    int cap = 8;
    v->items = calloc(cap, sizeof(*v->items));
    jskip(p);
    if (p->i < p->n && p->s[p->i] == ']') { p->i++; return v; }
    while (p->i < p->n) {
        jval *it = jparse_value(p, depth + 1);
        if (!it) { jfree(v); return NULL; }
        if (v->n == cap) { cap *= 2; v->items = realloc(v->items, cap * sizeof(*v->items)); }
        v->items[v->n++] = it;
        jskip(p);
        if (p->i < p->n && p->s[p->i] == ',') { p->i++; continue; }
        if (p->i < p->n && p->s[p->i] == ']') { p->i++; return v; }
        jfree(v); return NULL;
    }
    jfree(v); return NULL;
}

static jval *jparse_object(jp *p, int depth) {
    jval *v = jnew(5);
    p->i++; /* { */
    int cap = 8;
    v->items = calloc(cap, sizeof(*v->items));
    v->keys  = calloc(cap, sizeof(*v->keys));
    jskip(p);
    if (p->i < p->n && p->s[p->i] == '}') { p->i++; return v; }
    while (p->i < p->n) {
        jskip(p);
        char *k = jparse_string(p);
        if (!k) { jfree(v); return NULL; }
        jskip(p);
        if (p->i >= p->n || p->s[p->i] != ':') { free(k); jfree(v); return NULL; }
        p->i++;
        jval *it = jparse_value(p, depth + 1);
        if (!it) { free(k); jfree(v); return NULL; }
        if (v->n == cap) {
            cap *= 2;
            v->items = realloc(v->items, cap * sizeof(*v->items));
            v->keys  = realloc(v->keys,  cap * sizeof(*v->keys));
        }
        v->keys[v->n] = k;
        v->items[v->n++] = it;
        jskip(p);
        if (p->i < p->n && p->s[p->i] == ',') { p->i++; continue; }
        if (p->i < p->n && p->s[p->i] == '}') { p->i++; return v; }
        jfree(v); return NULL;
    }
    jfree(v); return NULL;
}

static jval *jparse_value(jp *p, int depth) {
    if (depth > 32) return NULL;
    jskip(p);
    if (p->i >= p->n) return NULL;
    char c = p->s[p->i];
    if (c == '{') return jparse_object(p, depth);
    if (c == '[') return jparse_array(p, depth);
    if (c == '"') { jval *v = jnew(3); v->str = jparse_string(p); if (!v->str) { free(v); return NULL; } return v; }
    if (c == 't' && p->i + 3 < p->n && !strncmp(p->s + p->i, "true", 4))  { p->i += 4; jval *v = jnew(1); v->b = 1; return v; }
    if (c == 'f' && p->i + 4 < p->n && !strncmp(p->s + p->i, "false", 5)) { p->i += 5; jval *v = jnew(1); v->b = 0; return v; }
    if (c == 'n' && p->i + 3 < p->n && !strncmp(p->s + p->i, "null", 4))  { p->i += 4; return jnew(0); }
    char *end = NULL;
    double d = strtod(p->s + p->i, &end);
    if (end && end > p->s + p->i) {
        jval *v = jnew(2);
        v->num = d;
        p->i = (size_t)(end - p->s);
        return v;
    }
    return NULL;
}

static jval *jget(jval *o, const char *k) {
    if (!o || o->type != 5) return NULL;
    for (int i = 0; i < o->n; i++)
        if (!strcmp(o->keys[i], k)) return o->items[i];
    return NULL;
}

/* ------------------------------------------------------------------ */
/* 输出缓冲 / JSON 转义                                                 */
/* ------------------------------------------------------------------ */
typedef struct { char *p; size_t len, cap; } buf_t;

static void bput(buf_t *b, const char *s, size_t n) {
    if (b->len + n + 1 > b->cap) {
        b->cap = (b->cap + n) * 2 + 256;
        b->p = realloc(b->p, b->cap);
    }
    memcpy(b->p + b->len, s, n);
    b->len += n;
    b->p[b->len] = 0;
}

static void bputs(buf_t *b, const char *s) { bput(b, s, strlen(s)); }

static void bprintf(buf_t *b, const char *fmt, ...) {
    char tmp[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);
    if (n > 0) bput(b, tmp, (size_t)n < sizeof(tmp) ? (size_t)n : sizeof(tmp) - 1);
}

static void jesc(buf_t *b, const char *s) {
    if (!s) return;
    while (*s) {
        unsigned char c = (unsigned char)*s++;
        switch (c) {
        case '"':  bputs(b, "\\\""); break;
        case '\\': bputs(b, "\\\\"); break;
        case '\n': bputs(b, "\\n"); break;
        case '\r': bputs(b, "\\r"); break;
        case '\t': bputs(b, "\\t"); break;
        case '\b': bputs(b, "\\b"); break;
        case '\f': bputs(b, "\\f"); break;
        default:
            if (c < 0x20) bprintf(b, "\\u%04x", c);
            else bput(b, (const char *)&c, 1);
        }
    }
}

/* ------------------------------------------------------------------ */
/* HTTP 小工具                                                          */
/* ------------------------------------------------------------------ */
static int send_all(int fd, const void *data, size_t n) {
    const char *p = data;
    while (n) {
        ssize_t w = send(fd, p, n, MSG_NOSIGNAL);
        if (w <= 0) return -1;
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

static void send_headers(int fd, int code, const char *ctype, size_t clen) {
    char h[512];
    const char *reason = code == 200 ? "OK" : code == 204 ? "No Content" :
                         code == 400 ? "Bad Request" : code == 401 ? "Unauthorized" :
                         code == 404 ? "Not Found" : code == 503 ? "Service Unavailable" : "Error";
    int n = snprintf(h, sizeof(h),
        "HTTP/1.1 %d %s\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %zu\r\n"
        "Access-Control-Allow-Origin: *\r\n"
        "Access-Control-Allow-Headers: *\r\n"
        "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n", code, reason, ctype, clen);
    send_all(fd, h, (size_t)n);
}

static void send_sse_headers(int fd) {
    static const char h[] =
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: text/event-stream\r\n"
        "Access-Control-Allow-Origin: *\r\n"
        "Access-Control-Allow-Headers: *\r\n"
        "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n";
    send_all(fd, h, sizeof(h) - 1);
}

static void send_json(int fd, int code, buf_t *b) {
    send_headers(fd, code, "application/json", b->len);
    if (b->len) send_all(fd, b->p, b->len);
}

static void send_err(int fd, int code, const char *msg) {
    buf_t b = {0};
    bputs(&b, "{\"error\":{\"message\":\"");
    jesc(&b, msg);
    bputs(&b, "\"}}");
    send_json(fd, code, &b);
    free(b.p);
}

static const char *header_val(const char *hdrs, const char *name, char *out, size_t outsz) {
    size_t nl = strlen(name);
    const char *p = hdrs;
    while (p && *p) {
        const char *e = strstr(p, "\r\n");
        if (!e) break;
        if ((size_t)(e - p) > nl && !strncasecmp(p, name, nl) && p[nl] == ':') {
            const char *v = p + nl + 1;
            while (*v == ' ') v++;
            size_t l = (size_t)(e - v);
            if (l >= outsz) l = outsz - 1;
            memcpy(out, v, l);
            out[l] = 0;
            return out;
        }
        p = e + 2;
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* 推理                                                                 */
/* ------------------------------------------------------------------ */
typedef struct {
    int fd;
    int stream;
    int max_tokens;
    int top_k;
    float top_p, temperature, repeat_penalty;
    int with_sampling;
    char *prompt;
    buf_t acc;
    const char *id;
    int write_failed;
    int prologue_done;
    int skip_ws;       /* 刚剥完思考壳，后续块开头的空白要丢掉 */
    int error;
    RKLLMPerfStat perf;
} req_t;

static void *abort_thread(void *arg);

/* 把一段文本作为 SSE delta 发出去 */
static int sse_text(req_t *q, const char *txt) {
    buf_t b = {0};

    bprintf(&b, "data: {\"id\":\"%s\",\"object\":\"chat.completion.chunk\","
                "\"created\":%ld,\"model\":\"%s\",\"choices\":[{\"index\":0,"
                "\"delta\":{\"content\":\"",
            q->id, (long)time(NULL), g_model_name);
    jesc(&b, txt);
    bputs(&b, "\"},\"finish_reason\":null}]}\n\n");
    int rc = send_all(q->fd, b.p, b.len);
    free(b.p);
    return rc;
}

static int result_cb(RKLLMResult *r, void *ud, LLMCallState st) {
    req_t *q = ud;
    if (st == RKLLM_RUN_NORMAL && r && r->text && r->text[0]) {
        /*
         * Qwen3 即使 /no_think 也会先吐一个空的  블록。流式时先攒住，
         * 见到  之后再把后面的正文发出去（攒到 64 字节还没见到就按普通文本处理）。
         */
        if (q->stream && !q->prologue_done) {
            /*
             * Qwen3 即使 /no_think 也会先吐  + \n\n + /think ，再是正文。
             * 流式下先攒住，见到 /think 之后才把正文发出去；攒到 256 字节
             * 还没见到就当普通文本整段发出（兼容非 Qwen3 模型）。
             */
            bputs(&q->acc, r->text);
            char *c = strstr(q->acc.p, THINK_CLOSE);
            char *out;

            if (c) {
                out = c + strlen(THINK_CLOSE);
            } else if (q->acc.len < 256) {
                return 0;                       /* 继续攒 */
            } else {
                out = q->acc.p;                 /* 没有思考壳 */
            }
            while (*out == '\n' || *out == ' ' || *out == '\t') out++;
            if (*out) {
                if (sse_text(q, out) < 0) {
                    q->write_failed = 1;
                    return 0;
                }
            } else {
                q->skip_ws = 1;
            }
            q->prologue_done = 1;
            q->acc.len = 0;
            if (q->acc.p) q->acc.p[0] = 0;
            return 0;
        }
        if (q->stream && !q->write_failed) {
            buf_t b = {0};
            const char *txt = r->text;

            if (q->skip_ws) {
                while (*txt == '\n' || *txt == ' ' || *txt == '\t') txt++;
                if (!*txt) return 0;
                q->skip_ws = 0;
            }
            bprintf(&b, "data: {\"id\":\"%s\",\"object\":\"chat.completion.chunk\","
                        "\"created\":%ld,\"model\":\"%s\",\"choices\":[{\"index\":0,"
                        "\"delta\":{\"content\":\"",
                    q->id, (long)time(NULL), g_model_name);
            jesc(&b, txt);
            bputs(&b, "\"},\"finish_reason\":null}]}\n\n");
            if (send_all(q->fd, b.p, b.len) < 0) {
                /* 客户端断了就立刻让运行时停下来：不然它会白跑满 max_new_tokens
                 * （3.2 tok/s 下最多浪费几分钟 NPU 时间）。 */
                if (!q->write_failed) {
                    pthread_t th;

                    q->write_failed = 1;
                    if (pthread_create(&th, NULL, abort_thread, NULL) == 0)
                        pthread_detach(th);
                }
            }
            free(b.p);
        } else {
            bputs(&q->acc, r->text);
        }
    } else if (st == RKLLM_RUN_ERROR) {
        q->error = 1;
    }
    if (st == RKLLM_RUN_FINISH && r) q->perf = r->perf;
    return 0;
}

/* 客户端断开 → 另起线程 abort，避免 NPU 空转到 max_new_tokens */
static void *abort_thread(void *arg) {
    (void)arg;
    rkllm_abort(g_handle);
    return NULL;
}

/* 把 messages 拼成 ChatML；超长时从最旧的消息丢起 */
static char *build_prompt(jval *msgs, int reserve_tokens) {
    size_t budget = (size_t)(g_ctx > reserve_tokens + 64 ? g_ctx - reserve_tokens - 64 : 512) * 3;
    int n = msgs && msgs->type == 4 ? msgs->n : 0;
    int start = 0;
    size_t total = 0;

    /* 先按原顺序算长度 */
    for (int i = 0; i < n; i++) {
        jval *m = msgs->items[i];
        jval *c = jget(m, "content");
        if (c && c->type == 3) total += strlen(c->str) + 32;
    }
    while (start < n && total > budget) {
        jval *m = msgs->items[start];
        jval *c = jget(m, "content");
        if (c && c->type == 3) total -= strlen(c->str) + 32;
        start++;
    }

    /* 最后一条 user 消息的下标：Qwen3 的 /no_think 要贴在它的末尾 */
    int last_user = -1;
    for (int i = start; i < n; i++) {
        jval *m = msgs->items[i];
        jval *role = jget(m, "role");

        if (role && role->type == 3 && !strcmp(role->str, "user"))
            last_user = i;
    }

    buf_t b = {0};
    bputs(&b, "");
    for (int i = start; i < n; i++) {
        jval *m = msgs->items[i];
        jval *role = jget(m, "role");
        jval *c = jget(m, "content");
        if (!c || c->type != 3) continue;
        const char *r = (role && role->type == 3) ? role->str : "user";
        bputs(&b, "<|im_start|>");
        bputs(&b, r);
        bputs(&b, "\n");
        bputs(&b, c->str);
        /* Qwen3 默认先输出 很长一段推理，3.2 tok/s 下等于白烧一倍时间。
         * g_thinking=0 时给最后一条 user 消息贴 /no_think 软开关。 */
        if (!g_thinking && i == last_user && !strstr(c->str, "/no_think"))
            bputs(&b, "/no_think");
        bputs(&b, "<|im_end|>\n");
    }
    /* 不要少了这个：模型是 base 补全接口，没有 assistant 起始标记就会
     * 变成"续写"（问"你好"答得像在自言自语）。 */
    bputs(&b, "<|im_start|>assistant\n");
    return b.p;
}

static void handle_chat(int fd, const char *hdrs, const char *body, size_t blen) {
    (void)hdrs;
    jp p = { body, 0, blen };
    jval *root = jparse_value(&p, 0);
    if (!root) { send_err(fd, 400, "invalid json"); return; }

    req_t q;
    memset(&q, 0, sizeof(q));
    q.fd = fd;
    q.stream = 0;
    q.max_tokens = g_max_new;
    q.top_k = 1;
    q.top_p = 0.9f;
    q.temperature = 0.7f;
    q.repeat_penalty = 1.1f;

    jval *v;
    if ((v = jget(root, "stream")) && v->type == 1) q.stream = v->b;
    if ((v = jget(root, "max_tokens")) && v->type == 2) q.max_tokens = (int)v->num;
    if ((v = jget(root, "top_k")) && v->type == 2) { q.top_k = (int)v->num; q.with_sampling = 1; }
    if ((v = jget(root, "top_p")) && v->type == 2) { q.top_p = (float)v->num; q.with_sampling = 1; }
    if ((v = jget(root, "temperature")) && v->type == 2) { q.temperature = (float)v->num; q.with_sampling = 1; }
    if ((v = jget(root, "repeat_penalty")) && v->type == 2) { q.repeat_penalty = (float)v->num; q.with_sampling = 1; }
    if (q.max_tokens <= 0 || q.max_tokens > g_ctx) q.max_tokens = g_ctx / 2;

    jval *msgs = jget(root, "messages");
    if (!msgs || msgs->type != 4 || msgs->n == 0) { send_err(fd, 400, "messages required"); jfree(root); return; }

    q.prompt = build_prompt(msgs, q.max_tokens);
    q.id = "chatcmpl-rkllm";

    if (q.stream) send_sse_headers(fd);

    RKLLMSamplingParam sp;
    memset(&sp, 0, sizeof(sp));
    sp.top_k = q.top_k;
    sp.top_p = q.top_p;
    sp.temperature = q.temperature;
    sp.repeat_penalty = q.repeat_penalty;

    RKLLMInput in;
    memset(&in, 0, sizeof(in));
    in.input_type = RKLLM_INPUT_PROMPT;
    in.prompt_input = q.prompt;

    RKLLMInferParam ip;
    memset(&ip, 0, sizeof(ip));
    ip.mode = RKLLM_INFER_GENERATE;
    ip.keep_history = 0;
    ip.max_new_tokens = q.max_tokens;
    ip.sampling_params = q.with_sampling ? &sp : NULL;

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);

    /* 不再阻塞排队：NPU 一次只能跑一个请求，排队的请求只会让客户端等到超时。
     * 忙就立刻返回 429，带上 Retry-After，客户端/页面可以自己决定重试。 */
    if (pthread_mutex_trylock(&g_lock) != 0) {
        if (q.stream) send_all(fd, "data: {\"error\":\"busy\"}\n\n", 24);
        send_err(fd, 429, "server busy: another request is running on the NPU");
        return;
    }
    int ret = rkllm_run(g_handle, &in, &ip, &q);
    pthread_mutex_unlock(&g_lock);

    clock_gettime(CLOCK_MONOTONIC, &t1);
    __sync_add_and_fetch(&g_req_count, 1);
    double wall = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    /* 达到 max_tokens 而被截断时必须是 "length"：客户端和页面靠它区分
     * "模型说完了" 和 "被切断了"（页面之前就是被 168 token 的预算切掉一半）。 */
    const char *finish = (q.perf.generate_tokens + 1 >= q.max_tokens) ? "length" : "stop";


    if (ret != 0 || q.error) {
        if (!q.stream) send_err(fd, 500, "rkllm_run failed");
        else send_all(fd, "data: [DONE]\n\n", 14);
        fprintf(stderr, "[rkllm-server] run ret=%d error=%d wall=%.2fs\n", ret, q.error, wall);
    } else if (q.stream) {
        /* 流式：result_cb 在没有 </think> 壳且正文 <256 字节时会一直攒在
           q->acc 里等 /think。Qwen3-4B-Instruct-2507 这类不输出思考壳的模型，
           短回答永远不会触发发送，结束时必须把剩余的正文补发出去，否则 SSE
           只有空的 finish chunk，页面会显示"出错：null"。 */
        if (!q.prologue_done && q.acc.p && q.acc.len) {
            const char *out = q.acc.p;
            char *c = strstr(out, THINK_CLOSE);
            if (c) {
                out = c + strlen(THINK_CLOSE);
            } else if ((c = strstr(out, THINK_OPEN))) {
                out = c + strlen(THINK_OPEN);
            }
            while (*out == '\n' || *out == ' ' || *out == '\t') out++;
            if (*out) sse_text(&q, out);
        }
        buf_t b = {0};
        bprintf(&b, "data: {\"id\":\"%s\",\"object\":\"chat.completion.chunk\","
                    "\"created\":%ld,\"model\":\"%s\",\"choices\":[{\"index\":0,\"delta\":{},"
                    "\"finish_reason\":\"%s\"}],\"usage\":{\"prompt_tokens\":%d,"
                    "\"completion_tokens\":%d,\"total_tokens\":%d}}\n\n",
                q.id, (long)time(NULL), g_model_name, finish,
                q.perf.prefill_tokens, q.perf.generate_tokens,
                q.perf.prefill_tokens + q.perf.generate_tokens);
        send_all(fd, b.p, b.len);
        send_all(fd, "data: [DONE]\n\n", 14);
        free(b.p);
    } else {
        buf_t b = {0};
        bprintf(&b, "{\"id\":\"%s\",\"object\":\"chat.completion\",\"created\":%ld,"
                    "\"model\":\"%s\",\"choices\":[{\"index\":0,\"message\":{\"role\":\"assistant\","
                    "\"content\":\"", q.id, (long)time(NULL), g_model_name);
        {
            /* 非流式同样剥掉空的  壳 */
            const char *out = q.acc.p ? q.acc.p : "";
            char *e = strstr(out, THINK_CLOSE);

            if (e) {
                e += strlen(THINK_CLOSE);
                while (*e == '\n' || *e == ' ' || *e == '\t') e++;
                out = e;
            } else if ((e = strstr(out, THINK_OPEN))) {
                e += strlen(THINK_OPEN);
                while (*e == '\n' || *e == ' ' || *e == '\t') e++;
                out = e;
            }
            jesc(&b, out);
        }
        bprintf(&b, "\"},\"finish_reason\":\"%s\"}],\"usage\":{\"prompt_tokens\":%d,"
                    "\"completion_tokens\":%d,\"total_tokens\":%d}}\n",
                finish, q.perf.prefill_tokens, q.perf.generate_tokens,
                q.perf.prefill_tokens + q.perf.generate_tokens);
        send_json(fd, 200, &b);
        free(b.p);
    }

    fprintf(stderr,
        "[rkllm-server] prefill %.1f ms / %d tok (%.1f tok/s)  generate %.1f ms / %d tok "
        "(%.2f tok/s)  wall %.2f s  mem %.0f MB\n",
        q.perf.prefill_time_ms, q.perf.prefill_tokens,
        q.perf.prefill_time_ms > 0 ? q.perf.prefill_tokens * 1000.0 / q.perf.prefill_time_ms : 0,
        q.perf.generate_time_ms, q.perf.generate_tokens,
        q.perf.generate_time_ms > 0 ? q.perf.generate_tokens * 1000.0 / q.perf.generate_time_ms : 0,
        wall, q.perf.memory_usage_mb);

    free(q.prompt);
    free(q.acc.p);
    jfree(root);
}

/* ------------------------------------------------------------------ */
/* 连接处理                                                             */
/* ------------------------------------------------------------------ */
static void *conn_thread(void *arg) {
    int fd = (int)(intptr_t)arg;
    char *buf = malloc(MAX_HDR + 1);
    size_t used = 0;

    while (used < MAX_HDR) {
        ssize_t r = recv(fd, buf + used, MAX_HDR - used, 0);
        if (r <= 0) { free(buf); close(fd); return NULL; }
        used += (size_t)r;
        buf[used] = 0;
        if (strstr(buf, "\r\n\r\n")) break;
    }
    char *hdr_end = strstr(buf, "\r\n\r\n");
    if (!hdr_end) { free(buf); close(fd); return NULL; }

    char method[8] = {0}, path[512] = {0};
    if (sscanf(buf, "%7s %511s", method, path) != 2) { free(buf); close(fd); return NULL; }

    /* 请求行末尾 "\r\n" 之后才是 header 区；缓冲区保持原样，最后一行 header
     * 也要靠它自己的 "\r\n" 才能被 header_val 找到。 */
    char *line_end = strstr(buf, "\r\n");
    const char *hdrs = line_end + 2;
    /* 截断在 header 结束处（保留最后一行的 \r\n），避免 header 扫描越界进 body */
    hdr_end[2] = 0;

    size_t clen = 0;
    char tmp[32];
    if (header_val(hdrs, "Content-Length", tmp, sizeof(tmp))) clen = (size_t)strtoul(tmp, NULL, 10);
    if (clen > MAX_BODY) { send_err(fd, 400, "body too large"); free(buf); close(fd); return NULL; }

    char *body = calloc(clen + 1, 1);
    size_t got = used - (size_t)(hdr_end + 4 - buf);
    if (got > clen) got = clen;
    if (got) memcpy(body, hdr_end + 4, got);
    while (got < clen) {
        ssize_t r = recv(fd, body + got, clen - got, 0);
        if (r <= 0) break;
        got += (size_t)r;
    }

    /* CORS 预检 */
    if (!strcmp(method, "OPTIONS")) {
        send_headers(fd, 204, "text/plain", 0);
        free(body); free(buf); close(fd); return NULL;
    }

    /* 口令（/health 放行，前端先靠它判断服务在不在） */
    if (g_key[0] && strcmp(path, "/health")) {
        char auth[300];
        if (!header_val(hdrs, "Authorization", auth, sizeof(auth)) ||
            strncmp(auth, "Bearer ", 7) || strcmp(auth + 7, g_key)) {
            send_err(fd, 401, "invalid api key");
            free(body); free(buf); close(fd); return NULL;
        }
    }

    if (!strcmp(method, "GET") && !strcmp(path, "/health")) {
        buf_t b = {0};
        {
            /* 让页面/客户端一眼看到服务状态，不用再猜 */
            int busy = (pthread_mutex_trylock(&g_lock) != 0);
            if (!busy)
                pthread_mutex_unlock(&g_lock);
            bprintf(&b, "{\"status\":\"ok\",\"model\":\"%s\",\"ctx\":%d,"
                        "\"max_tokens\":%d,\"busy\":%s,\"requests\":%d}",
                    g_model_name, g_ctx, g_max_new, busy ? "true" : "false",
                    g_req_count);
        }
        send_json(fd, 200, &b);
        free(b.p);
    } else if (!strcmp(method, "GET") && (!strcmp(path, "/v1/models") || !strcmp(path, "/models"))) {
        buf_t b = {0};
        bprintf(&b, "{\"object\":\"list\",\"data\":[{\"id\":\"%s\",\"object\":\"model\","
                    "\"created\":0,\"owned_by\":\"rkllm\"}]}", g_model_name);
        send_json(fd, 200, &b);
        free(b.p);
    } else if (!strcmp(method, "POST") && !strcmp(path, "/v1/chat/completions")) {
        handle_chat(fd, hdrs, body, got);
    } else {
        send_err(fd, 404, "not found");
    }

    free(body);
    free(buf);
    close(fd);
    return NULL;
}

/* ------------------------------------------------------------------ */
int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: rkllm-run rkllm-server <model.rkllm> <port> [key_file]\n");
        return 2;
    }
    const char *model = argv[1];
    int port = atoi(argv[2]);
    if (argc >= 5) g_ctx = atoi(argv[4]);
    if (argc >= 6) g_max_new = atoi(argv[5]);
    if (argc >= 7) g_thinking = atoi(argv[6]);

    signal(SIGPIPE, SIG_IGN);

    if (argc >= 4) {
        FILE *f = fopen(argv[3], "r");
        if (f) {
            if (fgets(g_key, sizeof(g_key), f)) {
                size_t l = strlen(g_key);
                while (l && (g_key[l - 1] == '\n' || g_key[l - 1] == '\r')) g_key[--l] = 0;
            }
            fclose(f);
        }
    }

    if (getenv("RKLLM_CTX")) g_ctx = atoi(getenv("RKLLM_CTX"));
    if (getenv("RKLLM_MAX_TOKENS")) g_max_new = atoi(getenv("RKLLM_MAX_TOKENS"));

    const char *base = strrchr(model, '/');
    snprintf(g_model_name, sizeof(g_model_name), "%s", base ? base + 1 : model);
    char *dot = strrchr(g_model_name, '.');
    if (dot) *dot = 0;

    RKLLMParam param = rkllm_createDefaultParam();
    param.model_path = model;
    param.max_context_len = g_ctx;
    param.max_new_tokens = g_max_new;
    param.top_k = 1;
    param.top_p = 0.9f;
    param.temperature = 0.7f;
    param.repeat_penalty = 1.1f;
    param.skip_special_token = true;
    param.extend_param.base_domain_id = 0;

    RKLLMCallback cb;
    memset(&cb, 0, sizeof(cb));
    cb.result_callback = result_cb;

    fprintf(stderr, "[rkllm-server] loading %s (ctx=%d, max_new=%d)...\n", model, g_ctx, g_max_new);
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    int ret = rkllm_init(&g_handle, &param, &cb);
    clock_gettime(CLOCK_MONOTONIC, &b);
    double init_s = (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) / 1e9;
    if (ret != 0 || !g_handle) {
        fprintf(stderr, "[rkllm-server] rkllm_init failed: %d\n", ret);
        return 1;
    }
    fprintf(stderr, "[rkllm-server] loaded in %.1f s, listening on :%d%s\n",
            init_s, port, g_key[0] ? " (api key required)" : "");

    int ls = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_addr.s_addr = htonl(INADDR_ANY);
    sa.sin_port = htons((uint16_t)port);
    if (bind(ls, (struct sockaddr *)&sa, sizeof(sa)) < 0) {
        fprintf(stderr, "[rkllm-server] bind :%d failed: %s\n", port, strerror(errno));
        return 1;
    }
    listen(ls, 16);

    for (;;) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        pthread_t th;
        if (pthread_create(&th, NULL, conn_thread, (void *)(intptr_t)fd) == 0)
            pthread_detach(th);
        else
            close(fd);
    }
    return 0;
}
