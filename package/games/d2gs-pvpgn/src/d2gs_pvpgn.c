/*
 * d2gs-pvpgn: native D2GS host for PvPGN (bnetd/d2cs/d2dbs) on Linux.
 *
 * Pure C host on top of the Redivivus game-server C API.  It speaks the classic
 * PvPGN d2cs (0x20/0x21/0x22/0x23) and d2dbs (0x30/0x31/0x32/0x33) protocols
 * directly; no Redis, Postgres, Wine, Box64 or Docker are involved.
 *
 * Protocol note: PvPGN's bn_short/bn_int helpers are little-endian on the wire
 * (bn_type.cpp: low byte first).
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include <ucontext.h>

#include "redivivus/server.h"

#define D2CS_INIT_CLASS_D2GS 0x64
#define D2DBS_INIT_CLASS_D2GS_D2DBS 0x65

#define D2CS_D2GS_AUTHREQ 0x10
#define D2GS_D2CS_AUTHREPLY 0x11
#define D2GS_D2CS_SETGSINFO 0x12
#define D2CS_D2GS_ECHOREQ 0x13
#define D2GS_D2CS_ECHOREPLY 0x13
#define D2CS_D2GS_CONTROL 0x14
#define D2CS_D2GS_SETINITINFO 0x15
#define D2CS_D2GS_SETCONFFILE 0x16
#define D2CS_D2GS_CREATEGAMEREQ 0x20
#define D2GS_D2CS_CREATEGAMEREPLY 0x20
#define D2CS_D2GS_JOINGAMEREQ 0x21
#define D2GS_D2CS_JOINGAMEREPLY 0x21
#define D2GS_D2CS_UPDATEGAMEINFO 0x22
#define D2GS_D2CS_CLOSEGAME 0x23
#define D2CS_D2GS_OPERATE 0x29

#define D2GS_D2DBS_SAVE_DATA_REQUEST 0x30
#define D2DBS_D2GS_SAVE_DATA_REPLY 0x30
#define D2GS_D2DBS_GET_DATA_REQUEST 0x31
#define D2DBS_D2GS_GET_DATA_REPLY 0x31
#define D2GS_D2DBS_UPDATE_LADDER 0x32
#define D2GS_D2DBS_CHAR_LOCK 0x33
#define D2DBS_D2GS_ECHOREQUEST 0x34
#define D2GS_D2DBS_ECHOREPLY 0x34

#define D2GS_DATA_CHARSAVE 0x01
#define D2GS_DATA_PORTRAIT 0x02

#define MAX_GAMES RD_ENGINE_MAX_GAMES
#define MAX_JOGS 512
#define MAX_JOBS 512

typedef struct {
    uint8_t *p;
    size_t len, cap;
    int err;
} Buf;

static void die(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "d2gs-pvpgn: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
}

static void blog(const char *fmt, ...) {
    char ts[32], body[768], line[1024];
    time_t t = time(NULL);
    struct tm tmv;
    localtime_r(&t, &tmv);
    strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &tmv);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(body, sizeof(body), fmt, ap);
    va_end(ap);
    int n = snprintf(line, sizeof(line), "%s d2gs-pvpgn: %s\n", ts, body);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(line)) n = (int)sizeof(line) - 1;
    flockfile(stdout);
    fwrite(line, 1, (size_t)n, stdout);
    fflush(stdout);
    funlockfile(stdout);
}

static int b_reserve(Buf *b, size_t n) {
    if (b->err) return -1;
    if (n > SIZE_MAX - b->len) { b->err = 1; return -1; }
    if (b->len + n <= b->cap) return 0;
    size_t cap = b->cap ? b->cap : 256;
    while (cap < b->len + n) {
        if (cap > SIZE_MAX / 2) { cap = b->len + n; break; }
        cap *= 2;
    }
    uint8_t *p = realloc(b->p, cap);
    if (!p) { b->err = 1; return -1; }
    b->p = p;
    b->cap = cap;
    return 0;
}
static void b_free(Buf *b) { free(b->p); b->p = NULL; b->len = b->cap = 0; b->err = 0; }
static void b_put16(Buf *b, uint16_t v) {
    if (!b_reserve(b, 2)) { b->p[b->len++] = v & 0xff; b->p[b->len++] = (v >> 8) & 0xff; }
}
static void b_put32(Buf *b, uint32_t v) {
    if (!b_reserve(b, 4)) {
        b->p[b->len++] = v & 0xff;
        b->p[b->len++] = (v >> 8) & 0xff;
        b->p[b->len++] = (v >> 16) & 0xff;
        b->p[b->len++] = (v >> 24) & 0xff;
    }
}
static void b_putcstr(Buf *b, const char *s) {
    if (!s) s = "";
    size_t n = strlen(s) + 1;
    if (!b_reserve(b, n)) { if (n > 1) memcpy(b->p + b->len, s, n - 1); b->p[b->len + n - 1] = 0; b->len += n; }
}
static void b_putbytes(Buf *b, const void *d, size_t n) {
    if (!n) return;
    if (!b_reserve(b, n)) { memcpy(b->p + b->len, d, n); b->len += n; }
}

static uint16_t rd16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = v & 0xff; p[1] = (v >> 8) & 0xff; p[2] = (v >> 16) & 0xff; p[3] = (v >> 24) & 0xff;
}

static int read_exact(int fd, void *buf, size_t n) {
    uint8_t *p = buf;
    size_t got = 0;
    while (got < n) {
        ssize_t r = recv(fd, p + got, n - got, 0);
        if (r == 0) return -1;
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        got += (size_t)r;
    }
    return 0;
}

static int send_all(int fd, const void *buf, size_t n) {
    const uint8_t *p = buf;
    size_t sent = 0;
    while (sent < n) {
        ssize_t r = send(fd, p + sent, n - sent, MSG_NOSIGNAL);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) return -1;
        sent += (size_t)r;
    }
    return 0;
}

static int tcp_connect_ex(const char *host, uint16_t port, int connect_ms,
                          int send_timeout_s, int recv_timeout_s) {
    char pbuf[16];
    snprintf(pbuf, sizeof(pbuf), "%u", (unsigned)port);
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_family = AF_UNSPEC;
    int e = getaddrinfo(host, pbuf, &hints, &res);
    if (e != 0) {
        blog("getaddrinfo(%s:%u): %s", host, port, gai_strerror(e));
        return -1;
    }
    int fd = -1;
    for (struct addrinfo *ai = res; ai; ai = ai->ai_next) {
        fd = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (fd < 0) continue;
        int flags = fcntl(fd, F_GETFL, 0);
        if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
        int rc = connect(fd, ai->ai_addr, ai->ai_addrlen);
        if (rc < 0 && errno == EINPROGRESS) {
            struct pollfd pfd = {.fd = fd, .events = POLLOUT, .revents = 0};
            int pr;
            do {
                pr = poll(&pfd, 1, connect_ms);
            } while (pr < 0 && errno == EINTR);
            if (pr > 0) {
                int soerr = 0;
                socklen_t sl = sizeof(soerr);
                if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &sl) == 0 && soerr == 0)
                    rc = 0;
                else {
                    errno = soerr ? soerr : EIO;
                    rc = -1;
                }
            } else {
                if (pr == 0) errno = ETIMEDOUT;
                rc = -1;
            }
        }
        if (rc == 0) {
            if (flags >= 0) fcntl(fd, F_SETFL, flags);
            break;
        }
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof(one));
#ifdef TCP_KEEPIDLE
    int idle = 30, intvl = 10, cnt = 3;
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof(intvl));
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt));
#endif
    if (send_timeout_s > 0) {
        struct timeval tv = {.tv_sec = send_timeout_s, .tv_usec = 0};
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    }
    if (recv_timeout_s > 0) {
        struct timeval tv = {.tv_sec = recv_timeout_s, .tv_usec = 0};
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    }
    return fd;
}

static int tcp_connect(const char *host, uint16_t port) {
    return tcp_connect_ex(host, port, 5000, 5, 0);
}

static void sleep_ms(unsigned int ms) {
    struct timespec ts = {
        .tv_sec = (time_t)(ms / 1000u),
        .tv_nsec = (long)(ms % 1000u) * 1000000L,
    };
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
        /* resume remaining time after a signal */
    }
}

/* ---------------- configuration ---------------- */

static struct {
    const char *mpq_dir;
    const char *d2cs_host;
    uint16_t d2cs_port;
    const char *d2dbs_host;
    uint16_t d2dbs_port;
    const char *realm;
    uint16_t listen_port;
    uint32_t max_games;
    int pandemonium_event;
    const char *event_prefix;
    int log_level;
    const char *conf_out;
} cfg = {
    .mpq_dir = "/opt/pvpgn/d2data",
    .d2cs_host = "10.80.1.125",
    .d2cs_port = 6113,
    .d2dbs_host = "10.80.1.125",
    .d2dbs_port = 6114,
    .realm = "D2CS",
    .listen_port = 4000,
    .max_games = 64,
    .pandemonium_event = 1,
    .event_prefix = "EVENT",
    .log_level = 2,
    .conf_out = NULL,
};

/* ---------------- shared state ---------------- */

static rd_server *g_server = NULL;
static volatile sig_atomic_t g_stop = 0;
static void install_crash_handlers(void);
static int g_crash_installed;
static pthread_mutex_t g_games_mu = PTHREAD_MUTEX_INITIALIZER;
static struct {
    uint32_t game_id;
    char name[RD_GAME_NAME_MAX];
    int used;
    int active;
    int had_player;
    int closing;
    time_t empty_since;
} g_games[MAX_GAMES];

static pthread_mutex_t g_joins_mu = PTHREAD_MUTEX_INITIALIZER;
static struct {
    uint32_t game_id;
    char char_name[RD_CHAR_NAME_MAX];
    char account[RD_ACCOUNT_NAME_MAX];
    time_t at;
    int used;
} g_joins[MAX_JOGS];

static void copy_cstr(char *dst, size_t cap, const char *src, size_t maxlen) {
    if (!dst || cap == 0) return;
    if (!src) { dst[0] = 0; return; }
    size_t n = strnlen(src, maxlen);
    if (n >= cap) n = cap - 1;
    if (n) memcpy(dst, src, n);
    dst[n] = 0;
}

static int game_exists_locked(uint32_t id) {
    for (int i = 0; i < MAX_GAMES; i++)
        if (g_games[i].used && g_games[i].game_id == id) return 1;
    return 0;
}
static void games_add(uint32_t id, const char *name) {
    pthread_mutex_lock(&g_games_mu);
    int placed = 0;
    for (int i = 0; i < MAX_GAMES; i++) {
        if (!g_games[i].used) {
            g_games[i].used = 1;
            g_games[i].game_id = id;
            g_games[i].active = 0;
            g_games[i].had_player = 0;
            g_games[i].closing = 0;
            g_games[i].empty_since = 0;
            snprintf(g_games[i].name, sizeof(g_games[i].name), "%s", name ? name : "");
            placed = 1;
            break;
        }
    }
    pthread_mutex_unlock(&g_games_mu);
    if (!placed) blog("games_add: table full, game id=%u not tracked", id);
}
static void games_remove(uint32_t id) {
    pthread_mutex_lock(&g_games_mu);
    for (int i = 0; i < MAX_GAMES; i++)
        if (g_games[i].used && g_games[i].game_id == id) g_games[i].used = 0;
    pthread_mutex_unlock(&g_games_mu);
}
static void games_player_enter(uint32_t id) {
    pthread_mutex_lock(&g_games_mu);
    for (int i = 0; i < MAX_GAMES; i++) {
        if (g_games[i].used && g_games[i].game_id == id) {
            g_games[i].active++;
            g_games[i].had_player = 1;
            g_games[i].empty_since = 0;
            break;
        }
    }
    pthread_mutex_unlock(&g_games_mu);
}
static void games_player_leave(uint32_t id) {
    pthread_mutex_lock(&g_games_mu);
    for (int i = 0; i < MAX_GAMES; i++) {
        if (g_games[i].used && g_games[i].game_id == id) {
            if (g_games[i].active > 0) g_games[i].active--;
            if (g_games[i].active == 0) g_games[i].empty_since = time(NULL);
            break;
        }
    }
    pthread_mutex_unlock(&g_games_mu);
}

/* ---------------- d2cs link ---------------- */

static pthread_mutex_t g_cs_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_cs_fd = -1;
static uint32_t g_cs_seq = 1;
static int g_cs_authed = 0;

static int d2cs_send(uint16_t type, uint32_t seq, const void *body, size_t blen) {
    Buf b = {0};
    b_put16(&b, (uint16_t)(8 + blen));
    b_put16(&b, type);
    b_put32(&b, seq);
    if (blen) b_putbytes(&b, body, blen);
    if (b.err) { b_free(&b); return -1; }
    pthread_mutex_lock(&g_cs_mu);
    int fd = g_cs_fd;
    int rc = (fd >= 0) ? send_all(fd, b.p, b.len) : -1;
    pthread_mutex_unlock(&g_cs_mu);
    b_free(&b);
    return rc;
}
static void d2cs_send_empty(uint16_t type, uint32_t seq) { if (d2cs_send(type, seq, NULL, 0)) blog("d2cs send 0x%02x failed", type); }

/* create a game: the d2cs thread posts this onto the server thread and waits. */
typedef struct {
    char name[RD_GAME_NAME_MAX];
    char pass[RD_GAME_PASSWORD_MAX];
    char desc[RD_GAME_DESC_MAX];
    uint32_t difficulty, expansion, hardcore, ladder;
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int done;
    int abandoned;
    int refs;
    rd_result rc;
    rd_game_id gid;
} CreateReq;

static void createreq_release(CreateReq *r) {
    if (!r) return;
    if (__sync_sub_and_fetch(&r->refs, 1) == 0) {
        pthread_cond_destroy(&r->cv);
        pthread_mutex_destroy(&r->mu);
        free(r);
    }
}

static int is_event_room(const char *name) {
    if (!name || !cfg.event_prefix || !*cfg.event_prefix) return 0;
    size_t n = strlen(cfg.event_prefix);
    return strncasecmp(name, cfg.event_prefix, n) == 0;
}

static void RD_CALL create_on_server(void *user) {
    CreateReq *r = user;
    rd_game_params p;
    memset(&p, 0, sizeof(p));
    p.name = r->name;
    p.password = r->pass;
    p.description = r->desc;
    p.difficulty = r->difficulty;
    p.expansion = r->expansion;
    p.hardcore = r->hardcore;
    p.ladder = r->ladder;
    p.max_players = 8;
    p.seed = 0;
    p.enhanced_room = is_event_room(r->name) ? 1 : 0;
    pthread_mutex_lock(&r->mu);
    int abandoned = r->abandoned;
    pthread_mutex_unlock(&r->mu);
    if (abandoned) {
        blog("rd_game_create(\"%s\") skipped: requester already timed out", r->name);
        createreq_release(r);
        return;
    }
    rd_game_id gid = 0;
    rd_result rc = rd_game_create_ex(g_server, &p, (uint32_t)sizeof(p), &gid);
    pthread_mutex_lock(&r->mu);
    if (r->abandoned) {
        /* The waiting d2cs thread already replied failure; destroy the newly
         * created game immediately instead of leaving an orphan room. */
        rc = RD_ERR_STATE;
        r->rc = rc;
        r->gid = gid;
        r->done = 1;
        pthread_cond_signal(&r->cv);
        pthread_mutex_unlock(&r->mu);
        if (gid) {
            rd_result crc = rd_game_close(g_server, gid);
            blog("rd_game_create(\"%s\") late result closed id=%u -> %s", r->name, (unsigned)gid, rd_result_string(crc));
        }
    } else {
        if (rc == RD_OK) games_add(gid, r->name);
        r->rc = rc;
        r->gid = gid;
        r->done = 1;
        pthread_cond_signal(&r->cv);
        pthread_mutex_unlock(&r->mu);
        blog("rd_game_create(\"%s\") enhanced=%u -> %s id=%u", r->name, p.enhanced_room, rd_result_string(rc), (unsigned)gid);
    }
    createreq_release(r);
}

static void d2cs_handle_creategame(uint32_t seq, const uint8_t *body, size_t blen) {
    uint32_t result = 1, gameid = 0;
    CreateReq *r = calloc(1, sizeof(*r));
    if (!r) {
        blog("CREATE failed: out of memory");
    } else if (pthread_mutex_init(&r->mu, NULL) != 0) {
        free(r);
        r = NULL;
    } else if (pthread_cond_init(&r->cv, NULL) != 0) {
        pthread_mutex_destroy(&r->mu);
        free(r);
        r = NULL;
    }
    if (r) r->refs = 1; /* caller reference */
    if (r && blen >= 4 && g_server) {
        r->ladder = body[0] ? 1 : 0;
        r->expansion = body[1] ? 1 : 0;
        r->difficulty = body[2] <= 2 ? body[2] : 0;
        r->hardcore = body[3] ? 1 : 0;
        size_t off = 4;
        const char *vals[6] = {NULL, NULL, NULL, NULL, NULL, NULL};
        size_t flen[6] = {0, 0, 0, 0, 0, 0};
        for (int i = 0; i < 6; i++) {
            if (off >= blen) break;
            vals[i] = (const char *)(body + off);
            flen[i] = strnlen(vals[i], blen - off);
            off += flen[i] + 1;
        }
        if (vals[0]) copy_cstr(r->name, sizeof(r->name), vals[0], flen[0]);
        if (vals[1]) copy_cstr(r->pass, sizeof(r->pass), vals[1], flen[1]);
        if (vals[2]) copy_cstr(r->desc, sizeof(r->desc), vals[2], flen[2]);
        blog("CREATEGAME \"%s\" pass=%s desc=\"%s\" acct=\"%.*s\" char=\"%.*s\" ip=\"%.*s\" flags lad=%u exp=%u diff=%u hc=%u",
             r->name, r->pass[0] ? "<set>" : "", r->desc,
             (int)flen[3], vals[3] ? vals[3] : "",
             (int)flen[4], vals[4] ? vals[4] : "",
             (int)flen[5], vals[5] ? vals[5] : "",
             r->ladder, r->expansion, r->difficulty, r->hardcore);
        if (r->name[0]) {
            r->refs = 2; /* caller + server callback */
            if (rd_server_post(g_server, create_on_server, r) != RD_OK) {
                blog("rd_server_post failed for create");
                __sync_sub_and_fetch(&r->refs, 1); /* callback will not run */
            } else {
                struct timespec ts;
                clock_gettime(CLOCK_REALTIME, &ts);
                ts.tv_sec += 8;
                pthread_mutex_lock(&r->mu);
                while (!r->done) {
                    if (pthread_cond_timedwait(&r->cv, &r->mu, &ts) == ETIMEDOUT) break;
                }
                if (r->done && r->rc == RD_OK) {
                    result = 0;
                    gameid = r->gid;
                } else if (!r->done) {
                    r->abandoned = 1;
                    blog("CREATE timed out waiting for server thread; request abandoned");
                }
                pthread_mutex_unlock(&r->mu);
            }
        }
    }
    if (r) createreq_release(r); /* release caller reference */
    Buf b = {0};
    b_put32(&b, result);
    b_put32(&b, gameid);
    if (d2cs_send(D2GS_D2CS_CREATEGAMEREPLY, seq, b.p, b.len))
        blog("d2cs CREATEGAME reply failed");
    b_free(&b);
}

static void d2cs_handle_joingame(uint32_t seq, const uint8_t *body, size_t blen) {
    uint32_t gameid = blen >= 4 ? rd32(body) : 0;
    uint32_t token = blen >= 8 ? rd32(body + 4) : 0;
    size_t off = 8;
    char charn[RD_CHAR_NAME_MAX], acct[RD_ACCOUNT_NAME_MAX], ip[64];
    charn[0] = acct[0] = ip[0] = 0;
    if (off < blen) {
        size_t l = strnlen((const char *)(body + off), blen - off);
        copy_cstr(charn, sizeof(charn), (const char *)(body + off), l);
        off += l + 1;
    }
    if (off < blen) {
        size_t l = strnlen((const char *)(body + off), blen - off);
        copy_cstr(acct, sizeof(acct), (const char *)(body + off), l);
        off += l + 1;
    }
    if (off < blen) {
        size_t l = strnlen((const char *)(body + off), blen - off);
        copy_cstr(ip, sizeof(ip), (const char *)(body + off), l);
        off += l + 1;
    }
    pthread_mutex_lock(&g_games_mu);
    int exists = game_exists_locked(gameid);
    pthread_mutex_unlock(&g_games_mu);
    uint32_t result = 1;
    if (exists && charn[0] && acct[0]) {
        pthread_mutex_lock(&g_joins_mu);
        time_t now = time(NULL);
        int slot = -1;
        for (int i = 0; i < MAX_JOGS; i++) {
            if (g_joins[i].used && now - g_joins[i].at > 30) g_joins[i].used = 0;
            if (!g_joins[i].used && slot < 0) slot = i;
        }
        if (slot >= 0) {
            g_joins[slot].used = 1;
            g_joins[slot].game_id = gameid;
            snprintf(g_joins[slot].char_name, sizeof(g_joins[slot].char_name), "%s", charn);
            snprintf(g_joins[slot].account, sizeof(g_joins[slot].account), "%s", acct);
            g_joins[slot].at = now;
            result = 0;
        }
        pthread_mutex_unlock(&g_joins_mu);
    }
    blog("JOINGAME gameid=%u token=0x%x char=\"%s\" acct=\"%s\" ip=\"%s\" -> %s",
         gameid, token, charn, acct, ip, result == 0 ? "ok" : "refused");
    Buf b = {0};
    b_put32(&b, result);
    b_put32(&b, gameid);
    if (d2cs_send(D2GS_D2CS_JOINGAMEREPLY, seq, b.p, b.len))
        blog("d2cs JOINGAME reply failed");
    b_free(&b);
}

static void d2cs_send_authreply(uint32_t seq) {
    Buf b = {0};
    b_put32(&b, 0x010A0306);
    b_put32(&b, 0); /* checksum: d2gs_checksum=0 in d2cs.conf */
    b_put32(&b, 0);
    b_put32(&b, 0);
    uint8_t zeros[128] = {0};
    b_putbytes(&b, zeros, sizeof(zeros));
    if (d2cs_send(D2GS_D2CS_AUTHREPLY, seq, b.p, b.len))
        blog("d2cs AUTHREPLY failed");
    b_free(&b);
}

static void *d2cs_thread(void *arg) {
    (void)arg;
    unsigned int backoff_ms = 1000;
    int quiet = 0;
    while (!g_stop) {
        int fd = tcp_connect(cfg.d2cs_host, cfg.d2cs_port);
        if (fd < 0 || send_all(fd, (uint8_t[]){D2CS_INIT_CLASS_D2GS}, 1)) {
            if (fd >= 0) close(fd);
            if (!quiet) {
                blog("cannot connect to d2cs %s:%u, retrying quietly",
                     cfg.d2cs_host, cfg.d2cs_port);
                quiet = 1;
            }
            if (!g_stop) sleep_ms(backoff_ms);
            if (backoff_ms < 30000u) backoff_ms *= 2u;
            if (backoff_ms > 30000u) backoff_ms = 30000u;
            continue;
        }
        time_t conn_at = time(NULL);
        pthread_mutex_lock(&g_cs_mu);
        g_cs_fd = fd;
        g_cs_authed = 0;
        pthread_mutex_unlock(&g_cs_mu);
        if (!quiet)
            blog("connected to d2cs %s:%u", cfg.d2cs_host, cfg.d2cs_port);
        while (!g_stop) {
            uint8_t hdr[8];
            if (read_exact(fd, hdr, sizeof(hdr))) break;
            uint16_t size = rd16(hdr);
            uint16_t type = rd16(hdr + 2);
            uint32_t seq = rd32(hdr + 4);
            if (size < 8) {
                blog("d2cs bad packet size %u", size);
                break;
            }
            uint8_t buf[65536];
            if (size > 8 && read_exact(fd, buf, size - 8)) break;
            size_t blen = size - 8;
            switch (type) {
            case D2CS_D2GS_AUTHREQ: {
                uint32_t session = blen >= 4 ? rd32(buf) : 0;
                size_t rlen = 0;
                if (blen >= 12) {
                    const char *rp = (const char *)(buf + 8);
                    rlen = strnlen(rp, blen - 8);
                }
                blog("AUTHREQ session=%u realm=\"%.*s\"", session, (int)rlen, blen >= 12 ? (const char *)(buf + 8) : "");
                d2cs_send_authreply(seq);
                break;
            }
            case D2GS_D2CS_AUTHREPLY: {
                uint32_t reply = blen >= 4 ? rd32(buf) : 1;
                blog("AUTHREPLY reply=%u", reply);
                if (reply == 0) {
                    g_cs_authed = 1;
                    Buf b = {0};
                    b_put32(&b, cfg.max_games);
                    b_put32(&b, 0);
                    d2cs_send(D2GS_D2CS_SETGSINFO, seq, b.p, b.len);
                    b_free(&b);
                }
                break;
            }
            case D2GS_D2CS_SETGSINFO:
                break;
            case D2CS_D2GS_ECHOREQ:
                d2cs_send_empty(D2GS_D2CS_ECHOREPLY, seq);
                break;
            case D2CS_D2GS_SETINITINFO:
            case D2CS_D2GS_SETCONFFILE: {
                if (type == D2CS_D2GS_SETCONFFILE && cfg.conf_out && blen >= 8) {
                    uint32_t fsize = rd32(buf);
                    if (fsize <= blen - 8) {
                        FILE *f = fopen(cfg.conf_out, "wb");
                        if (f) { fwrite(buf + 8, 1, fsize, f); fclose(f); }
                    }
                }
                break;
            }
            case D2CS_D2GS_CREATEGAMEREQ:
                d2cs_handle_creategame(seq, buf, blen);
                break;
            case D2CS_D2GS_JOINGAMEREQ:
                d2cs_handle_joingame(seq, buf, blen);
                break;
            case D2CS_D2GS_OPERATE:
            case 0x22:
            case D2CS_D2GS_CONTROL:
                break;
            default:
                blog("d2cs unknown packet type 0x%02x size=%u", type, size);
                break;
            }
        }
        pthread_mutex_lock(&g_cs_mu);
        if (g_cs_fd == fd) g_cs_fd = -1;
        pthread_mutex_unlock(&g_cs_mu);
        close(fd);
        if (time(NULL) - conn_at >= 5) {
            blog("d2cs disconnected");
            quiet = 0;
            backoff_ms = 1000;
        } else if (!quiet) {
            blog("d2cs closed connection immediately, retrying quietly");
            quiet = 1;
        }
        if (!g_stop) sleep_ms(backoff_ms);
        if (backoff_ms < 30000u) backoff_ms *= 2u;
        if (backoff_ms > 30000u) backoff_ms = 30000u;
    }
    return NULL;
}

/* ---------------- d2dbs link ---------------- */

typedef struct {
    int kind; /* 0 load, 1 save, 2 unlock, 3 ladder */
    rd_request_id req_id;
    char account[RD_ACCOUNT_NAME_MAX];
    char char_name[RD_CHAR_NAME_MAX];
    uint32_t level, exp_low, exp_high, class_id, status;
    size_t len;
    uint8_t data[RD_CHARACTER_SAVE_MAX];
} Job;

enum { JOB_LOAD, JOB_SAVE, JOB_UNLOCK, JOB_LADDER };

static pthread_mutex_t g_jobs_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_jobs_cv = PTHREAD_COND_INITIALIZER;
static Job g_jobs[MAX_JOBS];
static int g_job_head = 0, g_job_tail = 0, g_job_count = 0;
static int g_wake_pipe[2] = {-1, -1};

static int enqueue_job(const Job *j) {
    pthread_mutex_lock(&g_jobs_mu);
    if (g_job_count >= MAX_JOBS) {
        /* Never let non-critical ladder updates crowd out saves/loads/unlocks. */
        if (j->kind == JOB_LADDER) {
            pthread_mutex_unlock(&g_jobs_mu);
            return -1;
        }
        int dropped = -1;
        for (int k = 0; k < g_job_count; k++) {
            int idx = (g_job_head + k) % MAX_JOBS;
            if (g_jobs[idx].kind == JOB_LADDER) {
                for (int m = k; m < g_job_count - 1; m++) {
                    int dst = (g_job_head + m) % MAX_JOBS;
                    int nxt = (g_job_head + m + 1) % MAX_JOBS;
                    g_jobs[dst] = g_jobs[nxt];
                }
                g_job_tail = (g_job_tail + MAX_JOBS - 1) % MAX_JOBS;
                g_job_count--;
                dropped = 1;
                break;
            }
        }
        if (g_job_count >= MAX_JOBS) {
            pthread_mutex_unlock(&g_jobs_mu);
            return -1;
        }
        (void)dropped;
    }
    g_jobs[g_job_tail] = *j;
    g_job_tail = (g_job_tail + 1) % MAX_JOBS;
    g_job_count++;
    pthread_cond_signal(&g_jobs_cv);
    pthread_mutex_unlock(&g_jobs_mu);
    if (g_wake_pipe[1] >= 0) {
        char c = 1;
        ssize_t ignored = write(g_wake_pipe[1], &c, 1);
        (void)ignored;
    }
    return 0;
}

static uint32_t g_dbs_seq = 1;
static int d2dbs_send_pkt(int fd, uint16_t type, uint32_t seq, const Buf *body) {
    Buf b = {0};
    b_put16(&b, (uint16_t)(8 + body->len));
    b_put16(&b, type);
    b_put32(&b, seq);
    b_putbytes(&b, body->p, body->len);
    int rc = b.err ? -1 : send_all(fd, b.p, b.len);
    b_free(&b);
    return rc;
}

static int d2dbs_send_echo_reply(int fd, uint32_t seq) {
    Buf b = {0};
    return d2dbs_send_pkt(fd, D2GS_D2DBS_ECHOREPLY, seq, &b);
}

/* read one d2dbs packet; handles d2dbs ECHOREQUEST transparently */
static int d2dbs_read_pkt(int fd, uint16_t *type, uint32_t *seq, uint8_t *buf, size_t cap, size_t *blen) {
    for (;;) {
        uint8_t hdr[8];
        if (read_exact(fd, hdr, sizeof(hdr))) return -1;
        uint16_t size = rd16(hdr);
        uint16_t typ = rd16(hdr + 2);
        uint32_t sq = rd32(hdr + 4);
        if (size < 8) return -1;
        if (typ == D2DBS_D2GS_ECHOREQUEST) {
            /* Never put a 64 KiB packet body on this thread's stack: musl
             * pthread stacks are only ~128 KiB and the frame would hit the
             * guard page.  The body is uninteresting, so drain it in chunks. */
            size_t left = (size_t)(size - 8);
            while (left > 0) {
                uint8_t waste[256];
                size_t chunk = left < sizeof(waste) ? left : sizeof(waste);
                if (read_exact(fd, waste, chunk)) return -1;
                left -= chunk;
            }
            if (d2dbs_send_echo_reply(fd, sq)) return -1;
            continue;
        }
        if ((size_t)(size - 8) > cap) return -1;
        if (size > 8 && read_exact(fd, buf, size - 8)) return -1;
        *type = typ;
        *seq = sq;
        *blen = size - 8;
        return 0;
    }
}

/* Drain one idle packet (PvPGN d2dbs sends ECHOREQUEST); -1 on EOF/error. */
static int d2dbs_idle_read(int fd) {
    uint8_t hdr[8];
    if (read_exact(fd, hdr, sizeof(hdr))) return -1;
    uint16_t size = rd16(hdr);
    uint16_t typ = rd16(hdr + 2);
    uint32_t sq = rd32(hdr + 4);
    if (size < 8) return -1;
    size_t left = (size_t)(size - 8);
    while (left > 0) {
        uint8_t waste[256];
        size_t chunk = left < sizeof(waste) ? left : sizeof(waste);
        if (read_exact(fd, waste, chunk)) return -1;
        left -= chunk;
    }
    if (typ == D2DBS_D2GS_ECHOREQUEST) {
        if (d2dbs_send_echo_reply(fd, sq)) return -1;
    }
    return 0;
}

static int d2dbs_sync_charinfo(int fd, const char *account, const char *char_name,
                               const uint8_t *savedata, size_t savelen);

static int d2dbs_do_load(int fd, const Job *j) {
    Buf b = {0};
    b_put16(&b, D2GS_DATA_CHARSAVE);
    b_putcstr(&b, j->account);
    b_putcstr(&b, j->char_name);
    b_putcstr(&b, cfg.realm);
    uint32_t seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    blog("GET_DATA sending %s/%s seq=%u", j->account, j->char_name, seq);
    if (d2dbs_send_pkt(fd, D2GS_D2DBS_GET_DATA_REQUEST, seq, &b)) {
        b_free(&b);
        return -1;
    }
    b_free(&b);
    uint8_t *pkt = malloc(65536);
    if (!pkt) { rd_character_refuse(g_server, j->req_id); return 0; }
    uint16_t type = 0;
    uint32_t rseq = 0;
    size_t blen = 0;
    if (d2dbs_read_pkt(fd, &type, &rseq, pkt, 65535, &blen)) {
        blog("d2dbs GET_DATA read failed for %s/%s", j->account, j->char_name);
        free(pkt);
        return -1;
    }
    blog("GET_DATA reply type=0x%02x len=%zu", type, blen);
    if (type != D2DBS_D2GS_GET_DATA_REPLY || blen < 16) {
        blog("d2dbs GET_DATA reply bad type=0x%02x len=%zu", type, blen);
        free(pkt);
        rd_character_refuse(g_server, j->req_id);
        return 0;
    }
    uint32_t result = rd32(pkt);
    uint16_t datatype = rd16(pkt + 12);
    uint16_t datalen = rd16(pkt + 14);
    size_t off = 16, cl = 0;
    const char *charn = "";
    if (off < blen) {
        charn = (const char *)(pkt + off);
        cl = strnlen(charn, blen - off);
        off = (cl < blen - off) ? off + cl + 1 : blen;
    }
    size_t in_data = blen > off ? blen - off : 0;
    blog("GET_DATA parsed result=%u datatype=%u datalen=%u char=\"%.*s\" in=%zu off=%zu",
         result, datatype, datalen, (int)cl, charn, in_data, off);
    uint8_t *save = NULL;
    uint8_t *raw = NULL;
    if (result == 0 && datatype == D2GS_DATA_CHARSAVE && datalen > 0 && datalen <= RD_CHARACTER_SAVE_MAX) {
        save = malloc(datalen);
        if (save) {
            size_t take = in_data < datalen ? in_data : datalen;
            if (take) memcpy(save, pkt + off, take);
            if (take < datalen) {
                raw = malloc(datalen - take);
                if (!raw || read_exact(fd, raw, datalen - take)) {
                    blog("d2dbs GET_DATA raw continuation failed");
                    free(raw);
                    free(save);
                    free(pkt);
                    return -1;
                }
                memcpy(save + take, raw, datalen - take);
                free(raw);
            }
        }
    }
    if (save) {
        blog("delivering %s/%s %u bytes req=%llu", j->account, j->char_name, (unsigned)datalen,
             (unsigned long long)j->req_id);
        rd_result rc = rd_character_deliver(g_server, j->req_id, save, datalen);
        blog("LOAD %s/%s %u bytes -> %s", j->account, j->char_name, (unsigned)datalen, rd_result_string(rc));
        if (rc == RD_OK) {
            if (d2dbs_sync_charinfo(fd, j->account, j->char_name, save, datalen))
                blog("CHARINFO sync after load failed for %s/%s", j->account, j->char_name);
        }
        free(save);
    } else {
        blog("LOAD %s/%s refused result=%u datatype=%u datalen=%u in=%zu", j->account, j->char_name,
             result, datatype, datalen, in_data);
        rd_character_refuse(g_server, j->req_id);
    }
    free(pkt);
    return 0;
}

/* After saving the .d2s, update PvPGN's charinfo (the portrait/level record the
 * realm shows in the channel and character list).  Real D2GS sends the whole
 * 0xC0-byte t_d2charinfo_file as SAVE_DATA datatype PORTRAIT; we read the
 * current file through d2dbs, patch the level from the new charsave, and write
 * it back.  The file layout offsets below are from PvPGN's d2dbs/handle_d2gs.cpp. */
static int d2dbs_sync_charinfo(int fd, const char *account, const char *char_name,
                               const uint8_t *savedata, size_t savelen) {
    if (savelen < 0xA0) {
        blog("CHARINFO skip: charsave too short %zu", savelen);
        return 0;
    }
    uint8_t level = savedata[0x2B];
    Buf b = {0};
    b_put16(&b, D2GS_DATA_PORTRAIT);
    b_putcstr(&b, account);
    b_putcstr(&b, char_name);
    b_putcstr(&b, cfg.realm);
    uint32_t seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    if (d2dbs_send_pkt(fd, D2GS_D2DBS_GET_DATA_REQUEST, seq, &b)) {
        b_free(&b);
        return -1;
    }
    b_free(&b);
    uint8_t *pkt = malloc(65536);
    if (!pkt) return 0;
    uint16_t type = 0;
    uint32_t rseq = 0;
    size_t blen = 0;
    if (d2dbs_read_pkt(fd, &type, &rseq, pkt, 65535, &blen)) {
        free(pkt);
        return -1;
    }
    if (type != D2DBS_D2GS_GET_DATA_REPLY || blen < 16) {
        blog("CHARINFO get bad reply type=0x%02x len=%zu", type, blen);
        free(pkt);
        return 0;
    }
    uint32_t result = rd32(pkt);
    uint16_t datatype = rd16(pkt + 12);
    uint16_t datalen = rd16(pkt + 14);
    size_t off = 16;
    if (off < blen) {
        const char *charn = (const char *)(pkt + off);
        size_t cl = strnlen(charn, blen - off);
        off = (cl < blen - off) ? off + cl + 1 : blen;
    }
    size_t in_data = blen > off ? blen - off : 0;
    if (result != 0 || datatype != D2GS_DATA_PORTRAIT || datalen != 0xC0) {
        blog("CHARINFO get %s/%s result=%u datatype=%u datalen=%u in=%zu",
             account, char_name, result, datatype, datalen, in_data);
        free(pkt);
        return 0;
    }
    uint8_t info[0xC0];
    size_t take = in_data < datalen ? in_data : datalen;
    if (take) memcpy(info, pkt + off, take);
    free(pkt);
    if (take < datalen && read_exact(fd, info + take, datalen - take)) return -1;
    uint8_t old_level = info[0x89];
    info[0x89] = level;               /* portrait.level */
    wr32(info + 0xB8, level);         /* summary.charlevel */
    wr32(info + 0x0C, (uint32_t)time(NULL)); /* header.last_time */
    Buf s = {0};
    b_put16(&s, D2GS_DATA_PORTRAIT);
    b_put16(&s, 0xC0);
    b_putcstr(&s, account);
    b_putcstr(&s, char_name);
    b_putcstr(&s, cfg.realm);
    b_putbytes(&s, info, 0xC0);
    seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    if (d2dbs_send_pkt(fd, D2GS_D2DBS_SAVE_DATA_REQUEST, seq, &s)) {
        b_free(&s);
        return -1;
    }
    b_free(&s);
    uint8_t *rp = malloc(4096);
    if (!rp) return 0;
    type = 0; rseq = 0; blen = 0;
    if (d2dbs_read_pkt(fd, &type, &rseq, rp, 4095, &blen)) {
        free(rp);
        return -1;
    }
    if (type == D2DBS_D2GS_SAVE_DATA_REPLY && blen >= 4) {
        uint32_t sres = rd32(rp);
        blog("CHARINFO %s/%s level %u -> %u saved result=%u", account, char_name,
             (unsigned)old_level, (unsigned)level, sres);
    } else {
        blog("CHARINFO save bad reply type=0x%02x len=%zu", type, blen);
    }
    free(rp);
    return 0;
}

static int d2dbs_do_save(int fd, const Job *j) {
    Buf b = {0};
    b_put16(&b, D2GS_DATA_CHARSAVE);
    b_put16(&b, (uint16_t)j->len);
    b_putcstr(&b, j->account);
    b_putcstr(&b, j->char_name);
    b_putcstr(&b, cfg.realm);
    b_putbytes(&b, j->data, j->len);
    uint32_t seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    int rc = d2dbs_send_pkt(fd, D2GS_D2DBS_SAVE_DATA_REQUEST, seq, &b);
    b_free(&b);
    if (rc) {
        blog("SAVE %s/%s send failed", j->account, j->char_name);
        return -1;
    }
    uint8_t pkt[4096];
    uint16_t type = 0;
    uint32_t rseq = 0;
    size_t blen = 0;
    if (d2dbs_read_pkt(fd, &type, &rseq, pkt, sizeof(pkt), &blen)) {
        blog("SAVE %s/%s read failed", j->account, j->char_name);
        return -1;
    }
    if (type != D2DBS_D2GS_SAVE_DATA_REPLY || blen < 6) {
        blog("SAVE %s/%s bad reply type=0x%02x len=%zu", j->account, j->char_name, type, blen);
        return 0;
    }
    uint32_t result = rd32(pkt);
    blog("SAVE %s/%s %u bytes result=%u", j->account, j->char_name, (unsigned)j->len, result);
    if (result == 0) {
        if (d2dbs_sync_charinfo(fd, j->account, j->char_name, j->data, j->len)) return -1;
    }
    return 0;
}

static int d2dbs_do_unlock(int fd, const Job *j) {
    Buf b = {0};
    b_put32(&b, 0);
    b_putcstr(&b, j->account);
    b_putcstr(&b, j->char_name);
    b_putcstr(&b, cfg.realm);
    uint32_t seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    int rc = d2dbs_send_pkt(fd, D2GS_D2DBS_CHAR_LOCK, seq, &b);
    b_free(&b);
    return rc ? -1 : 0;
}

static int d2dbs_do_ladder(int fd, const Job *j) {
    Buf b = {0};
    b_put32(&b, j->level);
    b_put32(&b, j->exp_low);
    b_put32(&b, j->exp_high);
    b_put16(&b, (uint16_t)j->class_id);
    b_put16(&b, (uint16_t)j->status);
    b_putcstr(&b, j->char_name);
    b_putcstr(&b, cfg.realm);
    uint32_t seq = __sync_fetch_and_add(&g_dbs_seq, 1);
    int rc = d2dbs_send_pkt(fd, D2GS_D2DBS_UPDATE_LADDER, seq, &b);
    b_free(&b);
    return rc ? -1 : 0;
}

static int d2dbs_connect(void) {
    int fd = tcp_connect_ex(cfg.d2dbs_host, cfg.d2dbs_port, 5000, 5, 10);
    if (fd < 0) return -1;
    if (send_all(fd, (uint8_t[]){D2DBS_INIT_CLASS_D2GS_D2DBS}, 1)) {
        close(fd);
        return -1;
    }
    return fd;
}

static void *d2dbs_thread(void *arg) {
    (void)arg;
    int fd = -1;
    unsigned int backoff_ms = 500;
    int quiet = 0;
    time_t conn_at = 0;
    while (!g_stop) {
        if (fd < 0) {
            fd = d2dbs_connect();
            if (fd < 0) {
                if (!quiet) {
                    blog("cannot connect to d2dbs %s:%u, retrying quietly",
                         cfg.d2dbs_host, cfg.d2dbs_port);
                    quiet = 1;
                }
                if (!g_stop) sleep_ms(backoff_ms);
                if (backoff_ms < 30000u) backoff_ms *= 2u;
                if (backoff_ms > 30000u) backoff_ms = 30000u;
                continue;
            }
            conn_at = time(NULL);
            if (!quiet)
                blog("connected to d2dbs %s:%u", cfg.d2dbs_host, cfg.d2dbs_port);
        }
        /* Wait for a job or an idle ECHO request on the d2dbs socket. */
        struct pollfd pfds[2];
        pfds[0].fd = fd;
        pfds[0].events = POLLIN;
        pfds[0].revents = 0;
        pfds[1].fd = g_wake_pipe[0];
        pfds[1].events = POLLIN;
        pfds[1].revents = 0;
        int pr = poll(pfds, 2, 1000);
        if (pr < 0 && errno != EINTR) {
            int err = errno;
            close(fd); fd = -1;
            if (time(NULL) - conn_at >= 5) {
                blog("d2dbs poll error: %s", strerror(err));
                quiet = 0;
                backoff_ms = 500;
            } else if (!quiet) {
                blog("d2dbs poll error: %s, retrying quietly", strerror(err));
                quiet = 1;
            }
            if (!g_stop) sleep_ms(backoff_ms);
            if (backoff_ms < 30000u) backoff_ms *= 2u;
            if (backoff_ms > 30000u) backoff_ms = 30000u;
            continue;
        }
        if (pfds[1].revents & POLLIN) {
            char drain[64];
            while (read(g_wake_pipe[0], drain, sizeof(drain)) > 0) {}
        }
        if (pfds[0].revents & (POLLIN | POLLHUP | POLLERR)) {
            if (d2dbs_idle_read(fd)) {
                close(fd); fd = -1;
                if (time(NULL) - conn_at >= 5) {
                    blog("d2dbs disconnected");
                    quiet = 0;
                    backoff_ms = 500;
                } else if (!quiet) {
                    blog("d2dbs closed connection immediately, retrying quietly");
                    quiet = 1;
                }
                if (!g_stop) sleep_ms(backoff_ms);
                if (backoff_ms < 30000u) backoff_ms *= 2u;
                if (backoff_ms > 30000u) backoff_ms = 30000u;
                continue;
            }
        }
        Job j;
        int have = 0;
        pthread_mutex_lock(&g_jobs_mu);
        if (g_job_count > 0 && !g_stop) {
            j = g_jobs[g_job_head];
            g_job_head = (g_job_head + 1) % MAX_JOBS;
            g_job_count--;
            have = 1;
        }
        pthread_mutex_unlock(&g_jobs_mu);
        if (!have) continue;
        int attempts = 0, done = 0;
        while (!g_stop && !done && attempts < 8) {
            if (fd < 0) {
                fd = d2dbs_connect();
                if (fd < 0) {
                    attempts++;
                    struct timespec ts = {0, 300000000};
                    nanosleep(&ts, NULL);
                    continue;
                }
            }
            int rc;
            switch (j.kind) {
            case JOB_LOAD: rc = d2dbs_do_load(fd, &j); break;
            case JOB_SAVE: rc = d2dbs_do_save(fd, &j); break;
            case JOB_UNLOCK: rc = d2dbs_do_unlock(fd, &j); break;
            case JOB_LADDER: rc = d2dbs_do_ladder(fd, &j); break;
            default: rc = 0; break;
            }
            if (rc == 0) {
                done = 1;
            } else {
                blog("d2dbs job %d failed (attempt %d), reconnecting", j.kind, attempts + 1);
                close(fd); fd = -1;
                attempts++;
            }
        }
        if (!done) {
            if (j.kind == JOB_LOAD) {
                blog("LOAD %s/%s failed after retries, refusing", j.account, j.char_name);
                rd_character_refuse(g_server, j.req_id);
            } else if (j.kind == JOB_SAVE) {
                blog("SAVE %s/%s failed after retries, DROPPED", j.account, j.char_name);
            } else if (j.kind == JOB_UNLOCK) {
                blog("UNLOCK %s/%s failed after retries", j.account, j.char_name);
            }
        }
    }
    if (fd >= 0) close(fd);
    return NULL;
}

/* ---------------- Redivivus realm callbacks ---------------- */

static int32_t RD_CALL cb_validate_join(void *user, const rd_join_request *req, rd_join_grant *grant) {
    (void)user;
    if (!req || !grant) return 0;
    uint32_t gid = req->game_id;
    const char *charn = req->char_name ? req->char_name : "";
    pthread_mutex_lock(&g_games_mu);
    int exists = 0, closing = 0;
    for (int i = 0; i < MAX_GAMES; i++) {
        if (g_games[i].used && g_games[i].game_id == gid) {
            exists = 1;
            closing = g_games[i].closing;
            break;
        }
    }
    pthread_mutex_unlock(&g_games_mu);
    if (!exists || closing) {
        blog("validate_join refused: game %u %s (char %s)", gid,
             exists ? "is closing" : "does not exist", charn);
        return 0;
    }
    int ok = 0;
    pthread_mutex_lock(&g_joins_mu);
    time_t now = time(NULL);
    for (int i = 0; i < MAX_JOGS; i++) {
        if (!g_joins[i].used) continue;
        if (now - g_joins[i].at > 30) { g_joins[i].used = 0; continue; }
        if (g_joins[i].game_id == gid && strcasecmp(g_joins[i].char_name, charn) == 0) {
            snprintf(grant->account_name, sizeof(grant->account_name), "%s", g_joins[i].account);
            g_joins[i].used = 0;
            ok = 1;
            break;
        }
    }
    pthread_mutex_unlock(&g_joins_mu);
    blog("validate_join game=%u char=\"%s\" hash=0x%x -> %s", gid, charn, req->game_hash, ok ? "ok" : "refused");
    return ok;
}

static void RD_CALL cb_load_character(void *user, const rd_character_request *req) {
    (void)user;
    if (!req) return;
    Job j;
    memset(&j, 0, sizeof(j));
    j.kind = JOB_LOAD;
    j.req_id = req->request_id;
    snprintf(j.account, sizeof(j.account), "%s", req->account_name ? req->account_name : "");
    snprintf(j.char_name, sizeof(j.char_name), "%s", req->char_name ? req->char_name : "");
    blog("load_character %s/%s req=%llu", j.account, j.char_name, (unsigned long long)j.req_id);
    if (enqueue_job(&j)) rd_character_refuse(g_server, req->request_id);
}

static void RD_CALL cb_save_character(void *user, const rd_character_save *save) {
    (void)user;
    if (!save) return;
    if (save->size == 0 || save->size > RD_CHARACTER_SAVE_MAX) {
        blog("save_character bad size %u", save->size);
        return;
    }
    Job j;
    memset(&j, 0, sizeof(j));
    j.kind = JOB_SAVE;
    snprintf(j.account, sizeof(j.account), "%s", save->account_name ? save->account_name : "");
    snprintf(j.char_name, sizeof(j.char_name), "%s", save->char_name ? save->char_name : "");
    j.len = save->size;
    memcpy(j.data, save->data, save->size);
    if (enqueue_job(&j)) blog("save queue full, DROPPED %s/%s", j.account, j.char_name);
    else blog("save_character queued %s/%s %u bytes", j.account, j.char_name, save->size);
}

static void RD_CALL cb_character_unchanged(void *user, const char *char_name, const char *account_name) {
    (void)user; (void)char_name; (void)account_name;
}

static void RD_CALL cb_release_character(void *user, rd_game_id gid, const char *char_name, const char *account_name) {
    (void)user;
    blog("release_character game=%u %s/%s", (unsigned)gid, account_name ? account_name : "", char_name ? char_name : "");
    Job j;
    memset(&j, 0, sizeof(j));
    j.kind = JOB_UNLOCK;
    snprintf(j.account, sizeof(j.account), "%s", account_name ? account_name : "");
    snprintf(j.char_name, sizeof(j.char_name), "%s", char_name ? char_name : "");
    enqueue_job(&j);
}

static void d2cs_send_gameinfo(uint32_t flag, rd_game_id gid, uint32_t level, uint32_t class_id, const char *charn) {
    Buf b = {0};
    b_put32(&b, flag);
    b_put32(&b, gid);
    b_put32(&b, level);
    b_put32(&b, class_id);
    b_putcstr(&b, charn ? charn : "");
    uint32_t seq = __sync_fetch_and_add(&g_cs_seq, 1);
    d2cs_send(D2GS_D2CS_UPDATEGAMEINFO, seq, b.p, b.len);
    b_free(&b);
}

static void RD_CALL cb_on_player_enter(void *user, const rd_player_info *p) {
    (void)user;
    if (!p) return;
    games_player_enter(p->game_id);
    blog("player enter game=%u %s/%s level=%u class=%u", p->game_id,
         p->account_name ? p->account_name : "", p->char_name ? p->char_name : "", p->char_level, p->char_class);
    d2cs_send_gameinfo(1, p->game_id, p->char_level, p->char_class, p->char_name);
}

static void RD_CALL cb_on_player_leave(void *user, const rd_player_info *p) {
    (void)user;
    if (!p) return;
    /* A refused join also reports a leave with level 0/class 0 for a player that never
     * entered; do not count it against the game's active players or the room is closed. */
    if (p->char_level > 0) {
        games_player_leave(p->game_id);
        blog("player leave game=%u %s/%s level=%u class=%u", p->game_id,
             p->account_name ? p->account_name : "", p->char_name ? p->char_name : "", p->char_level, p->char_class);
        d2cs_send_gameinfo(2, p->game_id, p->char_level, p->char_class, p->char_name);
    } else {
        blog("leave before entering game=%u %s/%s (refused join, room stays open)", p->game_id,
             p->account_name ? p->account_name : "", p->char_name ? p->char_name : "");
    }
    Job j;
    memset(&j, 0, sizeof(j));
    j.kind = JOB_UNLOCK;
    snprintf(j.account, sizeof(j.account), "%s", p->account_name ? p->account_name : "");
    snprintf(j.char_name, sizeof(j.char_name), "%s", p->char_name ? p->char_name : "");
    enqueue_job(&j);
}

static void RD_CALL cb_on_player_update(void *user, const rd_player_info *p) {
    (void)user;
    if (!p) return;
    d2cs_send_gameinfo(0, p->game_id, p->char_level, p->char_class, p->char_name);
}

static void RD_CALL cb_on_ladder_update(void *user, const rd_player_info *p) {
    (void)user;
    if (!p) return;
    Job j;
    memset(&j, 0, sizeof(j));
    j.kind = JOB_LADDER;
    j.level = p->char_level;
    j.exp_low = (uint32_t)(p->experience & 0xffffffffu);
    j.exp_high = (uint32_t)(p->experience >> 32);
    j.class_id = p->char_class;
    j.status = p->char_status;
    snprintf(j.char_name, sizeof(j.char_name), "%s", p->char_name ? p->char_name : "");
    enqueue_job(&j);
}

static void RD_CALL cb_on_game_close(void *user, const rd_game_closed *g) {
    (void)user;
    if (!g) return;
    blog("game closed id=%u players=%u seconds=%u", g->game_id, g->players_spawned, g->seconds);
    games_remove(g->game_id);
    Buf b = {0};
    b_put32(&b, g->game_id);
    uint32_t seq = __sync_fetch_and_add(&g_cs_seq, 1);
    d2cs_send(D2GS_D2CS_CLOSEGAME, seq, b.p, b.len);
    b_free(&b);
}

static int32_t RD_CALL cb_on_player_chat(void *user, const rd_player_info *p,
                                         const char *text, const char *whisper_to) {
    (void)user; (void)whisper_to;
    if (!p || !text) return 0;
    if (strncmp(p->account_name, "hl", 2) == 0 && strcmp(text, "!where") == 0) {
        char buf[160];
        snprintf(buf, sizeof(buf), "POS %d %d %d %u", p->x, p->y, (int)p->act, (unsigned)p->area);
        rd_player_message(g_server, p->char_name, NULL, buf);
        if (cfg.log_level >= 3) blog("chat !where %s -> %s", p->char_name, buf);
        return 1;
    }
    return 0;
}

static int32_t RD_CALL cb_on_tick(void *user) {
    (void)user;
    if (!g_crash_installed) {
        install_crash_handlers();
        g_crash_installed = 1;
    }
    if (g_server) {
        uint32_t close_ids[MAX_GAMES];
        int n = 0;
        time_t now = time(NULL);
        pthread_mutex_lock(&g_games_mu);
        for (int i = 0; i < MAX_GAMES; i++) {
            if (g_games[i].used && !g_games[i].closing && g_games[i].had_player &&
                g_games[i].active <= 0 && g_games[i].empty_since &&
                (now - g_games[i].empty_since) >= 2) {
                close_ids[n++] = g_games[i].game_id;
                g_games[i].closing = 1;
                g_games[i].empty_since = 0;
            }
        }
        pthread_mutex_unlock(&g_games_mu);
        for (int i = 0; i < n; i++) {
            blog("closing empty game %u after all players left", close_ids[i]);
            rd_result rc = rd_game_close(g_server, close_ids[i]);
            if (rc != RD_OK) {
                blog("rd_game_close(%u) -> %s", close_ids[i], rd_result_string(rc));
                games_remove(close_ids[i]);
            }
        }
        static time_t last_stats = 0;
        if (now - last_stats >= 10) {
            rd_server_stats st;
            memset(&st, 0, sizeof(st));
            st.struct_size = sizeof(st);
            if (rd_server_get_stats(g_server, &st) == RD_OK) {
                long rss_kb = 0;
                FILE *sf = fopen("/proc/self/statm", "r");
                if (sf) {
                    unsigned long sz = 0, res = 0;
                    if (fscanf(sf, "%lu %lu", &sz, &res) == 2) {
                        long ps = sysconf(_SC_PAGESIZE);
                        if (ps > 0) rss_kb = (long)(res * (unsigned long)ps / 1024UL);
                    }
                    fclose(sf);
                }
                blog("engine stats: pools=%u/%u passes=%llu busy=%llu last=%uus max=%uus rss=%ldkB",
                     st.pool_managers_in_use, st.pool_managers_total,
                     (unsigned long long)st.passes, (unsigned long long)st.busy_passes,
                     st.last_pass_us, st.max_pass_us, rss_kb);
            }
            last_stats = now;
        }
    }
    return g_stop ? 1 : 0;
}

static void RD_CALL cb_on_join_refused(void *user, const rd_join_refusal *r) {
    (void)user;
    if (!r) return;
    blog("join refused game=%u char=\"%s\" acct=\"%s\" reason=0x%x",
         r->game_id, r->char_name ? r->char_name : "", r->account_name ? r->account_name : "", r->reason);
}

static int32_t RD_CALL cb_release_stale_seat(void *user, const char *char_name) {
    (void)user;
    if (!char_name) return 0;
    int ok = 0;
    pthread_mutex_lock(&g_joins_mu);
    time_t now = time(NULL);
    for (int i = 0; i < MAX_JOGS; i++) {
        if (g_joins[i].used && now - g_joins[i].at <= 30 &&
            strcasecmp(g_joins[i].char_name, char_name) == 0) { ok = 1; break; }
    }
    pthread_mutex_unlock(&g_joins_mu);
    return ok;
}

static void RD_CALL cb_on_log(void *user, int32_t level, const char *msg) {
    (void)user;
    if (level <= cfg.log_level) blog("rd[%d]: %s", level, msg ? msg : "");
}

static void RD_CALL cb_on_halt(void *user, const char *where, int32_t line, const char *report) {
    (void)user;
    fprintf(stderr, "ENGINE HALT at %s:%d: %s\n", where ? where : "?", line, report ? report : "");
    fflush(stderr);
}

/* musl has no execinfo.h; the engine's crash reporter only wants a symbol list. */
int backtrace(void **buffer, int size) { (void)buffer; (void)size; return 0; }
char **backtrace_symbols(void *const *buffer, int size) { (void)buffer; (void)size; return NULL; }
void backtrace_symbols_fd(void *const *buffer, int size, int fd) { (void)buffer; (void)size; (void)fd; }

static char g_altstack[65536];
static size_t crash_put_hex(char *out, unsigned long v) {
    static const char hexd[] = "0123456789abcdef";
    char tmp[16];
    int n = 0;
    if (!v) { out[0] = '0'; return 1; }
    while (v && n < 16) { tmp[n++] = hexd[v & 15]; v >>= 4; }
    for (int i = 0; i < n; i++) out[i] = tmp[n - 1 - i];
    return (size_t)n;
}
static void crash_handler(int sig, siginfo_t *si, void *uctx) {
    char buf[320];
    size_t n = 0;
    const char *p = "\nHOST CRASH sig=";
    while (*p) buf[n++] = *p++;
    n += crash_put_hex(buf + n, (unsigned long)sig);
    ucontext_t *uc = (ucontext_t *)uctx;
    if (uc) {
        unsigned long pc = (unsigned long)uc->uc_mcontext.pc;
        unsigned long sp = (unsigned long)uc->uc_mcontext.sp;
        unsigned long lr = (unsigned long)uc->uc_mcontext.regs[30];
        p = " pc=0x"; while (*p) buf[n++] = *p++;
        n += crash_put_hex(buf + n, pc);
        p = " lr=0x"; while (*p) buf[n++] = *p++;
        n += crash_put_hex(buf + n, lr);
        p = " sp=0x"; while (*p) buf[n++] = *p++;
        n += crash_put_hex(buf + n, sp);
    }
    if (si) {
        p = " addr=0x"; while (*p) buf[n++] = *p++;
        n += crash_put_hex(buf + n, (unsigned long)si->si_addr);
    }
    buf[n++] = '\n';
    ssize_t ignored = write(2, buf, n);
    (void)ignored;
    _exit(128 + sig);
}
static void install_crash_handlers(void) {
    stack_t ss;
    memset(&ss, 0, sizeof(ss));
    ss.ss_sp = g_altstack;
    ss.ss_size = sizeof(g_altstack);
    sigaltstack(&ss, NULL);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = crash_handler;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
    sigaction(SIGABRT, &sa, NULL);
    sigaction(SIGILL, &sa, NULL);
    sigaction(SIGFPE, &sa, NULL);
}
static int g_crash_installed = 0;
static void atexit_log(void) { blog("HOST EXITING via exit()"); }

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
    if (g_server) rd_server_request_stop(g_server);
}

/* ---------------- main ---------------- */

static void usage(void) {
    fprintf(stderr,
            "usage: d2gs-pvpgn [options]\n"
            "  --mpq-dir DIR        directory with d2data.mpq d2exp.mpq patch_d2.mpq\n"
            "  --d2cs HOST:PORT     PvPGN d2cs address (default 10.80.1.125:6113)\n"
            "  --d2dbs HOST:PORT    PvPGN d2dbs address (default 10.80.1.125:6114)\n"
            "  --realm NAME         realm name for d2dbs (default D2CS)\n"
            "  --listen-port PORT   game server listen port (default 4000)\n"
            "  --max-games N        concurrent games (1..64, default 64)\n"
            "  --pandemonium-event N  1: enable Pandemonium Event / Uber Tristram (default 1), 0: off\n"
            "  --event-prefix STR  enhanced event room name prefix (default EVENT; empty disables)\n"
            "  --log-level N        0 error .. 3 debug (default 2)\n");
}

static void parse_hostport(const char *s, const char **host, uint16_t *port) {
    if (!s) return;
    char *copy = strdup(s);
    if (!copy) return;
    char *colon = strrchr(copy, ':');
    if (colon) {
        *colon = 0;
        char *end = NULL;
        long p = strtol(colon + 1, &end, 10);
        if (end && *end == 0 && p > 0 && p < 65536) *port = (uint16_t)p;
    }
    if (!copy[0]) { free(copy); return; }
    *host = copy; /* process-lifetime config string */
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--mpq-dir") && i + 1 < argc) cfg.mpq_dir = argv[++i];
        else if (!strcmp(argv[i], "--d2cs") && i + 1 < argc) parse_hostport(argv[++i], &cfg.d2cs_host, &cfg.d2cs_port);
        else if (!strcmp(argv[i], "--d2dbs") && i + 1 < argc) parse_hostport(argv[++i], &cfg.d2dbs_host, &cfg.d2dbs_port);
        else if (!strcmp(argv[i], "--realm") && i + 1 < argc) cfg.realm = argv[++i];
        else if (!strcmp(argv[i], "--listen-port") && i + 1 < argc) cfg.listen_port = (uint16_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--max-games") && i + 1 < argc) cfg.max_games = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--pandemonium-event") && i + 1 < argc) cfg.pandemonium_event = atoi(argv[++i]) ? 1 : 0;
        else if (!strcmp(argv[i], "--event-prefix") && i + 1 < argc) cfg.event_prefix = argv[++i];
        else if (!strcmp(argv[i], "--log-level") && i + 1 < argc) cfg.log_level = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--conf-out") && i + 1 < argc) cfg.conf_out = argv[++i];
        else if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) { usage(); return 0; }
        else { usage(); return 2; }
    }
    if (cfg.max_games < 1) cfg.max_games = 1;
    if (cfg.max_games > RD_ENGINE_MAX_GAMES) cfg.max_games = RD_ENGINE_MAX_GAMES;

    rd_server_config sc;
    rd_server_config_init(&sc);
    sc.data_dir = cfg.mpq_dir;
    sc.listen_port = cfg.listen_port;
    sc.max_games = cfg.max_games;
    sc.connections_per_ip = -1;
    sc.raw_stream = 0; /* stock client connects directly to us */
    sc.save_interval_frames = 8192;
    sc.empty_game_idle_ms = 30000;
    sc.pandemonium_event = cfg.pandemonium_event ? 1 : 0;
    sc.log = cb_on_log;
    sc.on_halt = cb_on_halt;

    rd_realm_callbacks cb;
    memset(&cb, 0, sizeof(cb));
    cb.validate_join = cb_validate_join;
    cb.load_character = cb_load_character;
    cb.save_character = cb_save_character;
    cb.character_unchanged = cb_character_unchanged;
    cb.release_character = cb_release_character;
    cb.on_player_enter = cb_on_player_enter;
    cb.on_player_leave = cb_on_player_leave;
    cb.on_player_update = cb_on_player_update;
    cb.on_ladder_update = cb_on_ladder_update;
    cb.on_game_close = cb_on_game_close;
    cb.on_tick = cb_on_tick;
    cb.on_player_chat = cb_on_player_chat;
    cb.on_join_refused = cb_on_join_refused;
    cb.release_stale_seat = cb_release_stale_seat;

    rd_result rc = rd_server_create(&sc, &cb, &g_server);
    if (rc != RD_OK) {
        die("rd_server_create: %s", rd_result_string(rc));
        return 1;
    }
    if (pipe(g_wake_pipe) == 0) {
        fcntl(g_wake_pipe[0], F_SETFL, fcntl(g_wake_pipe[0], F_GETFL) | O_NONBLOCK);
        fcntl(g_wake_pipe[1], F_SETFL, fcntl(g_wake_pipe[1], F_GETFL) | O_NONBLOCK);
    }
    signal(SIGPIPE, SIG_IGN);
    atexit(atexit_log);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    pthread_t cs_th, dbs_th;
    pthread_attr_t thattr;
    pthread_attr_init(&thattr);
    pthread_attr_setstacksize(&thattr, 1024 * 1024);
    int cs_ok = (pthread_create(&cs_th, &thattr, d2cs_thread, NULL) == 0);
    int dbs_ok = (pthread_create(&dbs_th, &thattr, d2dbs_thread, NULL) == 0);
    pthread_attr_destroy(&thattr);
    if (!cs_ok || !dbs_ok) {
        blog("failed to start %s thread", !cs_ok ? "d2cs" : "d2dbs");
        g_stop = 1;
        if (g_wake_pipe[1] >= 0) {
            char wake = 1;
            ssize_t wr = write(g_wake_pipe[1], &wake, 1);
            (void)wr;
        }
        if (cs_ok) pthread_join(cs_th, NULL);
        if (dbs_ok) pthread_join(dbs_th, NULL);
        if (g_wake_pipe[0] >= 0) close(g_wake_pipe[0]);
        if (g_wake_pipe[1] >= 0) close(g_wake_pipe[1]);
        rd_server_destroy(g_server);
        return 1;
    }

    blog("starting Redivivus server: mpq=%s port=%u max_games=%u pandemonium=%d event_prefix=%s d2cs=%s:%u d2dbs=%s:%u realm=%s",
         cfg.mpq_dir, cfg.listen_port, cfg.max_games, cfg.pandemonium_event, cfg.event_prefix ? cfg.event_prefix : "",
         cfg.d2cs_host, cfg.d2cs_port, cfg.d2dbs_host, cfg.d2dbs_port, cfg.realm);
    rc = rd_server_run(g_server);
    blog("rd_server_run returned: %s", rd_result_string(rc));
    g_stop = 1;
    pthread_cond_broadcast(&g_jobs_cv);
    /* Wake the worker threads so SIGTERM/SIGINT exits promptly instead of
     * hanging in blocking d2cs recv or the d2dbs poll. */
    pthread_mutex_lock(&g_cs_mu);
    if (g_cs_fd >= 0)
        shutdown(g_cs_fd, SHUT_RDWR);
    pthread_mutex_unlock(&g_cs_mu);
    if (g_wake_pipe[1] >= 0) {
        char wake = 1;
        ssize_t wr = write(g_wake_pipe[1], &wake, 1);
        (void)wr;
    }
    pthread_join(cs_th, NULL);
    pthread_join(dbs_th, NULL);
    if (g_wake_pipe[0] >= 0) close(g_wake_pipe[0]);
    if (g_wake_pipe[1] >= 0) close(g_wake_pipe[1]);
    rd_server_destroy(g_server);
    g_server = NULL;
    return rc == RD_OK ? 0 : 1;
}
