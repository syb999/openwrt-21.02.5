/* desub_fill.c — 硬字幕去除：亮白字形检测 + 运动补偿 + 干净帧重建
 *
 * 关键点：
 *   1) 字幕 mask 不能按灰度"高对比边缘"找 —— 动画的线稿/机体高光全是高对比，
 *      会被整片误判成字幕，填完就是大面积闪烁/错乱。
 *      这里改为：亮 + 低色度（白字）→ 连通域 → 只保留"小、细、四周有深色描边"
 *      的字形连通块；白色机体/高光/衣服大面积块会被过滤掉。
 *   2) 只有当前帧确实检测到字形才改画面；没有字幕的帧原样输出，并作为干净底板。
 *   3) 用干净底板做全局位移匹配填字；失败再回退历史帧同位置，最后才上下插值。
 *
 * 用法：-w -h -y -b [-white 185] [-dil 3] [-k 24] [-sx 24] [-sy 12] [-stats]
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <unistd.h>

#define MAXK 24

static int W = 0, H = 0, Y0 = 0, BH = 0;
static int WHITE = 185, DIL = 3, SX = 24, SY = 12;

typedef struct { int x0, x1, y0, y1, area; } CStat;

#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define MIN(a, b) ((a) < (b) ? (a) : (b))

/* 在字幕带内生成"字幕字形" mask。
 * 返回保留的字形像素数（膨胀前）。0 表示这一帧没有检测到字幕。 */
static long build_glyph_mask(const unsigned char *cur, unsigned char *mask,
                             unsigned char *bright, int *lab, int *stack, int *integ,
                             CStat **cs_out, int *cs_cap) {
    size_t ysz = (size_t)W * H, csz = (size_t)(W / 2) * (H / 2);
    size_t bsz = (size_t)W * BH;
    const unsigned char *Y = cur;
    const unsigned char *U = cur + ysz;
    const unsigned char *V = cur + ysz + csz;
    int hw = W / 2;

    memset(mask, 0, bsz);
    memset(lab, 0, bsz * sizeof(int));

    /* 0. 深色像素积分图：用来判断白点 5x5 邻域内是否有黑描边。
     * 字幕是"白字 + 黑描边"，白点附近必有深色像素；白色衣服/机体内部没有。
     * 这样即使字幕压在米白/白色背景上，也不会和背景连成一大块。 */
    int iw = W + 1;
    for (int x = 0; x <= W; x++) integ[x] = 0;
    for (int y = 0; y < BH; y++) {
        const unsigned char *yr = Y + (size_t)(Y0 + y) * W;
        int rs = 0;
        integ[(y + 1) * iw] = 0;
        for (int x = 0; x < W; x++) {
            if (yr[x] < 100) rs++;
            integ[(y + 1) * iw + x + 1] = integ[y * iw + x + 1] + rs;
        }
    }

    /* 1. 候选：亮 + 低色度（白/灰白）+ 5x5 邻域内至少 2 个深色描边像素。
     * 同时记录 bright = 所有亮白低色度像素（用于后面还原笔画内部）。 */
    memset(bright, 0, bsz);
    for (int y = 0; y < BH; y++) {
        int gy = Y0 + y;
        const unsigned char *yr = Y + (size_t)gy * W;
        const unsigned char *ur = U + (size_t)(gy / 2) * hw;
        const unsigned char *vr = V + (size_t)(gy / 2) * hw;
        int ya = y - 2 < 0 ? 0 : y - 2;
        int yb = y + 2 >= BH ? BH - 1 : y + 2;
        for (int x = 0; x < W; x++) {
            int v = yr[x];
            if (v < WHITE) continue;
            int u = ur[x / 2], vv = vr[x / 2];
            if (abs(u - 128) > 22 || abs(vv - 128) > 22) continue;
            bright[(size_t)y * W + x] = 1;
            int xa = x - 2 < 0 ? 0 : x - 2;
            int xb = x + 2 >= W ? W - 1 : x + 2;
            int dsum = integ[(yb + 1) * iw + xb + 1] - integ[ya * iw + xb + 1]
                     - integ[(yb + 1) * iw + xa] + integ[ya * iw + xa];
            if (dsum < 2) continue;
            mask[(size_t)y * W + x] = 1;
        }
    }

    /* 2. 8 连通域标记 */
    int nc = 0;
    if (!*cs_out) { *cs_cap = 256; *cs_out = (CStat *)malloc(sizeof(CStat) * (*cs_cap)); }
    for (int y = 0; y < BH; y++) {
        for (int x = 0; x < W; x++) {
            size_t p0 = (size_t)y * W + x;
            if (!mask[p0] || lab[p0]) continue;
            if (nc >= *cs_cap) {
                *cs_cap *= 2;
                *cs_out = (CStat *)realloc(*cs_out, sizeof(CStat) * (*cs_cap));
            }
            int id = ++nc;
            int top = 0;
            stack[top++] = (int)p0;
            lab[p0] = id;
            int x0 = x, x1 = x, y0 = y, y1 = y, area = 0;
            while (top > 0) {
                int q = stack[--top];
                int qy = q / W, qx = q - qy * W;
                area++;
                if (qx < x0) x0 = qx;
                if (qx > x1) x1 = qx;
                if (qy < y0) y0 = qy;
                if (qy > y1) y1 = qy;
                for (int dy = -1; dy <= 1; dy++) {
                    int ny = qy + dy;
                    if (ny < 0 || ny >= BH) continue;
                    for (int dx = -1; dx <= 1; dx++) {
                        if (!dx && !dy) continue;
                        int nx = qx + dx;
                        if (nx < 0 || nx >= W) continue;
                        size_t np = (size_t)ny * W + nx;
                        if (mask[np] && !lab[np]) {
                            lab[np] = id;
                            stack[top++] = (int)np;
                        }
                    }
                }
            }
            (*cs_out)[nc - 1] = (CStat){x0, x1, y0, y1, area};
        }
    }
    if (nc == 0) return 0;

    /* 3. 字形过滤：尺寸小、形状瘦、周边有深色描边；排除大面积白色物体 */
    unsigned char *keepid = (unsigned char *)calloc((size_t)nc + 1, 1);
    if (!keepid) return 0;
    int maxh = (int)(H * 0.075);
    if (maxh < 12) maxh = 12;
    int maxw = (int)(W * 0.15);
    if (maxw < 16) maxw = 16;
    int maxarea = (int)(W * H * 0.005);
    if (maxarea < 600) maxarea = 600;
    long kpix = 0;
    int nk = 0;
    for (int id = 1; id <= nc; id++) {
        CStat *c = &(*cs_out)[id - 1];
        int w = c->x1 - c->x0 + 1, h = c->y1 - c->y0 + 1;
        /* 碰到字幕带边界/画面边缘的块通常是背景线稿，不是完整字形 */
        if (c->x0 <= 0 || c->y0 <= 0 || c->x1 >= W - 1 || c->y1 >= BH - 1) continue;
        if (h < 8 || h > maxh || w < 2 || w > maxw) continue;
        if (c->area < 10 || c->area > maxarea) continue;
        double fill = (double)c->area / (double)(w * h);
        if (fill < 0.12 || fill > 0.92) continue;
        /* 深色描边：只统计"离该连通块 2 像素以内"的环（5x5 邻域触及
         * 该块），不能拿整个外接矩形当环——细长笔画的外接矩形四角
         * 全是背景，会把深色比例冲淡，导致真字幕被漏掉。 */
        int ex0 = MAX(0, c->x0 - 2), ex1 = MIN(W - 1, c->x1 + 2);
        int ey0 = MAX(0, c->y0 - 2), ey1 = MIN(BH - 1, c->y1 + 2);
        int ring = 0, dark = 0;
        for (int yy = ey0; yy <= ey1; yy++) {
            const unsigned char *yr = Y + (size_t)(Y0 + yy) * W;
            for (int xx = ex0; xx <= ex1; xx++) {
                if (lab[(size_t)yy * W + xx] == id) continue;
                int near = 0;
                for (int dy = -2; dy <= 2 && !near; dy++) {
                    int ny = yy + dy;
                    if (ny < 0 || ny >= BH) continue;
                    for (int dx = -2; dx <= 2; dx++) {
                        int nx = xx + dx;
                        if (nx < 0 || nx >= W) continue;
                        if (lab[(size_t)ny * W + nx] == id) { near = 1; break; }
                    }
                }
                if (!near) continue;
                ring++;
                if (yr[xx] < 100) dark++;
            }
        }
        if (ring <= 0 || dark * 2 < ring) continue;
        keepid[id] = 1;
        nk++;
        kpix += c->area;
    }

    /* 过滤后：没有成行字形的零散小块视为误检（白衣服高光等） */
    if (kpix < 200 || (nk < 2 && kpix < 300)) kpix = 0;
    if (kpix > 0) {
        /* 候选条件要求"5x5 内有黑描边"，只留下笔画边缘，粗笔画中心会漏掉；
         * 漏掉的像素会在后续帧被历史帧反复复制回来（字幕去不干净）。
         * 这里在每个字形块包围盒(+1像素)内，从边缘像素沿亮白像素做 4 连通
         * 增长，补回笔画内部；黑描边会挡住增长，不会漏进白色背景/衣服。 */
        memset(mask, 0, bsz);
        for (int id = 1; id <= nc; id++) {
            if (!keepid[id]) continue;
            CStat *c = &(*cs_out)[id - 1];
            int xa = MAX(0, c->x0 - 1), xb = MIN(W - 1, c->x1 + 1);
            int ya = MAX(0, c->y0 - 1), yb = MIN(BH - 1, c->y1 + 1);
            for (int yy = ya; yy <= yb; yy++)
                for (int xx = xa; xx <= xb; xx++)
                    mask[(size_t)yy * W + xx] = 2;   /* 2 = 允许增长范围 */
        }
        int top = 0;
        for (size_t p = 0; p < bsz; p++) {
            if (lab[p] && keepid[lab[p]]) { mask[p] = 1; stack[top++] = (int)p; }
        }
        while (top > 0) {
            int q = stack[--top];
            int qy = q / W, qx = q - qy * W;
            const int d4[4][2] = {{1,0},{-1,0},{0,1},{0,-1}};
            for (int k = 0; k < 4; k++) {
                int nx = qx + d4[k][0], ny = qy + d4[k][1];
                if (nx < 0 || nx >= W || ny < 0 || ny >= BH) continue;
                size_t np = (size_t)ny * W + nx;
                if (mask[np] == 2 && bright[np]) {
                    mask[np] = 1;
                    stack[top++] = (int)np;
                }
            }
        }
        for (size_t p = 0; p < bsz; p++) if (mask[p] == 2) mask[p] = 0;
    }
    free(keepid);
    return kpix;
}

/* 用当前帧未遮挡像素做方向插值：字幕笔画很细，取上下/左右最近边界，
 * 选两端颜色差更小的方向做线性插值，避免把旧帧里不匹配的背景贴过来。 */
static void spatial_fill_pixel(const unsigned char *orig, const unsigned char *mask,
                               size_t ysz, size_t csz,
                               int gy, int x, int *outY, int *outU, int *outV) {
    int W2 = W / 2;
    struct { int ok, d, Y, U, V; } dir[4];
    const int dx4[4] = {-1, 1, 0, 0};
    const int dy4[4] = {0, 0, -1, 1};
    for (int k = 0; k < 4; k++) {
        dir[k].ok = 0; dir[k].d = 1 << 30;
        for (int d = 1; d <= 48; d++) {
            int sx = x + dx4[k] * d, sy = gy + dy4[k] * d;
            if (sx < 0 || sx >= W || sy < 0 || sy >= H) break;
            if (sy >= Y0 && sy < Y0 + BH && mask[(size_t)(sy - Y0) * W + sx]) continue;
            dir[k].ok = 1; dir[k].d = d;
            dir[k].Y = orig[(size_t)sy * W + sx];
            size_t cc = (size_t)(sy / 2) * W2 + (size_t)(sx / 2);
            dir[k].U = orig[ysz + cc];
            dir[k].V = orig[ysz + csz + cc];
            break;
        }
    }
    int best_a = -1, best_b = -1, best_diff = 1 << 30;
    const int pairs[2][2] = {{0, 1}, {2, 3}};
    for (int p = 0; p < 2; p++) {
        int a = pairs[p][0], b = pairs[p][1];
        if (!dir[a].ok || !dir[b].ok) continue;
        int diff = abs(dir[a].Y - dir[b].Y) + abs(dir[a].U - dir[b].U) + abs(dir[a].V - dir[b].V);
        if (diff < best_diff) { best_diff = diff; best_a = a; best_b = b; }
    }
    if (best_a >= 0) {
        double wa = (double)dir[best_b].d / (dir[best_a].d + dir[best_b].d);
        double wb = 1.0 - wa;
        *outY = (int)(wa * dir[best_a].Y + wb * dir[best_b].Y + 0.5);
        *outU = (int)(wa * dir[best_a].U + wb * dir[best_b].U + 0.5);
        *outV = (int)(wa * dir[best_a].V + wb * dir[best_b].V + 0.5);
        return;
    }
    int best = -1;
    for (int k = 0; k < 4; k++)
        if (dir[k].ok && (best < 0 || dir[k].d < dir[best].d)) best = k;
    if (best >= 0) {
        *outY = dir[best].Y; *outU = dir[best].U; *outV = dir[best].V;
    } else {
        *outY = orig[(size_t)gy * W + x];
        size_t cc = (size_t)(gy / 2) * W2 + (size_t)(x / 2);
        *outU = orig[ysz + cc]; *outV = orig[ysz + csz + cc];
    }
}

int main(int argc, char **argv) {
    int K = 12, SHOW = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-w") && i + 1 < argc) W = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-h") && i + 1 < argc) H = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-y") && i + 1 < argc) Y0 = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-b") && i + 1 < argc) BH = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-k") && i + 1 < argc) K = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-white") && i + 1 < argc) WHITE = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-dil") && i + 1 < argc) DIL = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-sx") && i + 1 < argc) SX = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-sy") && i + 1 < argc) SY = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-stats")) SHOW = 1;
    }
    if (W <= 0 || H <= 0) { fprintf(stderr, "need -w -h\n"); return 2; }
    if (BH <= 0) BH = H / 8;
    if (Y0 < 0) Y0 = 0;
    if (Y0 + BH > H) BH = H - Y0;
    if (K < 2) K = 2;
    if (K > MAXK) K = MAXK;
    if (WHITE < 100) WHITE = 100;
    if (WHITE > 250) WHITE = 250;
    if (DIL < 0) DIL = 0;
    if (DIL > 6) DIL = 6;
    if (SX < 0) SX = 0;
    if (SX > 96) SX = 96;
    if (SY < 0) SY = 0;
    if (SY > 48) SY = 48;

    size_t ysz = (size_t)W * H, csz = (size_t)(W / 2) * (H / 2), fsz = ysz + csz * 2;
    size_t bsz = (size_t)W * BH;

    unsigned char *cur = malloc(fsz);
    unsigned char *orig = malloc(fsz);
    unsigned char *plate = calloc(1, fsz);
    unsigned char *plate_m = calloc(1, bsz);
    unsigned char *mask = malloc(bsz);
    unsigned char *bright = malloc(bsz);
    unsigned char *tmpm = malloc(bsz);
    int *lab = malloc(bsz * sizeof(int));
    int *stack = malloc(bsz * sizeof(int));
    int *integ = malloc(((size_t)W + 1) * ((size_t)BH + 1) * sizeof(int));
    CStat *cs = NULL;
    int cs_cap = 0;
    unsigned char **hist = calloc(MAXK, sizeof(unsigned char *));
    unsigned char **hmask = calloc(MAXK, sizeof(unsigned char *));
    if (!cur || !orig || !plate || !plate_m || !mask || !bright || !tmpm || !lab || !stack || !integ || !hist || !hmask) return 2;
    for (int i = 0; i < MAXK; i++) { hist[i] = malloc(fsz); hmask[i] = malloc(bsz); }

    long long nframe = 0, plate_frame = -1, nplaced = 0, nfallback = 0, nsubframes = 0;
    int have_plate = 0, idx = 0, nbuf = 0;

    while (fread(cur, 1, fsz, stdin) == fsz) {
        /* ---- 1. 字形 mask（只选白字小连通块，膨胀吃掉黑描边） ---- */
        long kpix = build_glyph_mask(cur, mask, bright, lab, stack, integ, &cs, &cs_cap);
        long nm = 0;
        if (kpix > 0) {
            if (DIL > 0) {
                memcpy(tmpm, mask, bsz);
                for (int y = 0; y < BH; y++)
                    for (int x = 0; x < W; x++) {
                        if (!tmpm[(size_t)y * W + x]) continue;
                        for (int dy = -DIL; dy <= DIL; dy++)
                            for (int dx = -DIL; dx <= DIL; dx++) {
                                int yy = y + dy, xx = x + dx;
                                if (yy >= 0 && yy < BH && xx >= 0 && xx < W)
                                    mask[(size_t)yy * W + xx] = 1;
                            }
                    }
            }
            for (size_t p = 0; p < bsz; p++) nm += mask[p];
        }

        /* ---- 2. 干净帧：这一帧完全没检测到字幕 ---- */
        if (nm == 0) {
            memcpy(plate, cur, fsz);
            memcpy(plate_m, mask, bsz);
            have_plate = 1;
            plate_frame = nframe;
        } else {
            nsubframes++;
        }
        int plate_fresh = have_plate && (nframe - plate_frame) < 100;

        /* ---- 3. 全局位移搜索（在非字幕像素上算 SAD） ---- */
        int bdx = 0, bdy = 0;
        double best_sad = 1e18;
        if (plate_fresh && nm > 0) {
            for (int step = 4; step >= 1; step /= 2) {
                int cxs = bdx, cys = bdy;
                int lo = (step == 4) ? -SX : cxs - 4, hi = (step == 4) ? SX : cxs + 4;
                int lo2 = (step == 4) ? -SY : cys - 4, hi2 = (step == 4) ? SY : cys + 4;
                if (lo < -SX) lo = -SX;
                if (hi > SX) hi = SX;
                if (lo2 < -SY) lo2 = -SY;
                if (hi2 > SY) hi2 = SY;
                for (int dy = lo2; dy <= hi2; dy += step) {
                    for (int dx = lo; dx <= hi; dx += step) {
                        double sad = 0.0;
                        long n = 0;
                        for (int y = 0; y < BH; y += 3) {
                            int sy = Y0 + y + dy;
                            if (sy < 0 || sy >= H) { sad = 1e18; break; }
                            for (int x = 0; x < W; x += 2) {
                                size_t p = (size_t)y * W + x;
                                if (mask[p]) continue;
                                int sx = x + dx;
                                if (sx < 0 || sx >= W) { sad = 1e18; break; }
                                int a = cur[(size_t)(Y0 + y) * W + x];
                                int b = plate[(size_t)sy * W + sx];
                                int d = a - b;
                                sad += (double)(d * d);
                                n++;
                            }
                            if (sad > 1e17) break;
                        }
                        if (n < 200) continue;
                        sad /= (double)n;
                        if (sad < best_sad) { best_sad = sad; bdx = dx; bdy = dy; }
                    }
                }
            }
        }
        int use_plate = plate_fresh && best_sad < 600.0;

        /* ---- 4. 填字像素 ---- */
        if (nm > 0) {
            memcpy(orig, cur, fsz);
            for (int y = 0; y < BH; y++) {
                int gy = Y0 + y;
                size_t cy = (size_t)(gy / 2) * (W / 2);
                for (int x = 0; x < W; x++) {
                    size_t p = (size_t)y * W + x;
                    if (!mask[p]) continue;
                    size_t cu = ysz + cy + (size_t)(x / 2);
                    size_t cv = ysz + csz + cy + (size_t)(x / 2);
                    int done = 0;

                    if (use_plate) {
                        int sy = gy + bdy, sx = x + bdx;
                        if (sy >= 0 && sy < H && sx >= 0 && sx < W) {
                            size_t sp = (size_t)sy * W + sx;
                            int src_masked = 0;
                            if (sy >= Y0 && sy < Y0 + BH)
                                src_masked = plate_m[(size_t)(sy - Y0) * W + sx];
                            if (!src_masked) {
                                cur[(size_t)gy * W + x] = plate[sp];
                                size_t scu = ysz + (size_t)(sy / 2) * (W / 2) + (size_t)(sx / 2);
                                size_t scv = ysz + csz + (size_t)(sy / 2) * (W / 2) + (size_t)(sx / 2);
                                cur[cu] = plate[scu];
                                cur[cv] = plate[scv];
                                done = 1;
                                nplaced++;
                            }
                        }
                    }
                    if (!done) {
                        /* 旧帧/底板不匹配时用当前帧方向插值，避免贴入错位背景 */
                        int fy, fu, fv;
                        spatial_fill_pixel(orig, mask, ysz, csz, gy, x, &fy, &fu, &fv);
                        cur[(size_t)gy * W + x] = (unsigned char)fy;
                        cur[cu] = (unsigned char)fu;
                        cur[cv] = (unsigned char)fv;
                        nfallback++;
                    }
                }
            }
        }

        fwrite(cur, 1, fsz, stdout);
        memcpy(hist[idx], cur, fsz);
        memcpy(hmask[idx], mask, bsz);
        idx = (idx + 1) % MAXK;
        if (nbuf < K) nbuf++;
        nframe++;
        if (SHOW && nframe % 25 == 0)
            fprintf(stderr, "f%lld filtered=%.1f%% mask=%.2f%% plate=%s sad=%.0f shift=(%d,%d)\n",
                    nframe, 100.0 * kpix / (double)bsz, 100.0 * nm / (double)bsz,
                    use_plate ? "yes" : "no", best_sad, bdx, bdy);
    }
    if (SHOW) fprintf(stderr, "done: %lld frames, subtitle_frames=%lld, placed=%lld fallback=%lld\n",
                      nframe, nsubframes, nplaced, nfallback);
    return 0;
}
