/*
 * pwg2pbm - CUPS/PWG raster -> PBM(P4)，逐页流式，直接喂 foo2zjs
 *
 * 为什么：手机(安卓 IPP)发来的是大尺寸彩色光栅（实测 600dpi 4962x7014 24bpp，
 * 一页 104MB）。现路径 rastertopdf -> pdftops/gs 把它变成 PDF 再光栅化成 1-bit
 * @1200x600，一页要 6~14 秒。本程序直接解码 + 抖色 + 最近邻放大，一页 0.5 秒级。
 *
 * 解码用 libcups 的 cupsRaster* API（和 rastertopdf 同一套），压缩方式
 * (PackBits/JBIG/...) 由库负责，不自己解容器。
 *
 * 用法: pwg2pbm < job.pwg > job.pbm
 *   环境 PWG_W / PWG_H  目标(打印机)像素宽高，如 9920x7016；不设则按源尺寸
 *   退出码 0=成功  2=读失败  3=不支持的格式（调用方回落 gs 路径）
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <cups/raster.h>

static const unsigned char bayer[8][8] = {
	{  0, 32,  8, 40,  2, 34, 10, 42},
	{ 48, 16, 56, 24, 50, 18, 58, 26},
	{ 12, 44,  4, 36, 14, 46,  6, 38},
	{ 60, 28, 52, 20, 62, 30, 54, 22},
	{  3, 35, 11, 43,  1, 33,  9, 41},
	{ 51, 19, 59, 27, 49, 17, 57, 25},
	{ 15, 47,  7, 39, 13, 45,  5, 37},
	{ 63, 31, 55, 23, 61, 29, 53, 21}
};

/* 一行原��像素 -> 墨量数组 ink[] (0=白 .. 255=黑) */
static void to_ink(const unsigned char *src, unsigned int *ink, unsigned int w,
		   unsigned int bpp, unsigned int cspace)
{
	unsigned int x;

	if (bpp == 1) {
		for (x = 0; x < w; x++) {
			unsigned int bit = (src[x >> 3] >> (7 - (x & 7))) & 1;
			if (cspace == CUPS_CSPACE_K)
				ink[x] = bit ? 255 : 0;
			else
				ink[x] = bit ? 0 : 255;
		}
	} else if (bpp == 24 || bpp == 32) {
		unsigned int step = bpp / 8;
		int is_cmyk = (bpp == 32 &&
			       (cspace == CUPS_CSPACE_CMYK || cspace == CUPS_CSPACE_KCMY ||
				cspace == CUPS_CSPACE_YMCK || cspace == CUPS_CSPACE_CMYK));
		for (x = 0; x < w; x++) {
			const unsigned char *p = src + (size_t)x * step;
			if (is_cmyk) {
				unsigned int cmy = (p[0] * 30u + p[1] * 59u + p[2] * 11u) / 100u;
				unsigned int v = cmy + p[3];
				ink[x] = v > 255 ? 255 : v;
			} else {
				unsigned int lum = (p[0] * 30u + p[1] * 59u + p[2] * 11u) / 100u;
				ink[x] = 255 - lum;
			}
		}
	} else if (bpp == 8) {
		for (x = 0; x < w; x++) {
			unsigned int v = src[x];
			ink[x] = (cspace == CUPS_CSPACE_K) ? v : 255 - v;
		}
	} else if (bpp == 16) {
		for (x = 0; x < w; x++) {
			unsigned int v = src[2 * x];	/* 高字节足够 */
			ink[x] = (cspace == CUPS_CSPACE_K) ? v : 255 - v;
		}
	} else {
		for (x = 0; x < w; x++)
			ink[x] = 0;
	}
}

int main(void)
{
	cups_raster_t *ras;
	cups_page_header2_t h;
	unsigned char *line = NULL;
	unsigned int *ink = NULL;
	unsigned char *obuf = NULL;
	unsigned short *colmap = NULL;
	unsigned int colmap_max = 0, x;
	unsigned int dw = 0, dh = 0, bpl_max = 0, ink_max = 0, obuf_max = 0;
	const char *e;
	int pages = 0;

	if ((e = getenv("PWG_W")) != NULL) dw = (unsigned int)strtoul(e, NULL, 10);
	if ((e = getenv("PWG_H")) != NULL) dh = (unsigned int)strtoul(e, NULL, 10);

	ras = cupsRasterOpen(0, CUPS_RASTER_READ);
	if (!ras) {
		fprintf(stderr, "pwg2pbm: cupsRasterOpen failed\n");
		return 3;
	}

	while (cupsRasterReadHeader2(ras, &h)) {
		unsigned int ow = dw ? dw : h.cupsWidth;
		unsigned int oh = dh ? dh : h.cupsHeight;
		unsigned int oy;
		unsigned int bpp = h.cupsBitsPerPixel;
		unsigned int bpl = h.cupsBytesPerLine;

		if (getenv("PWG_DEBUG"))
			fprintf(stderr, "pwg2pbm: src=%ux%u bpp=%u bpl=%u cs=%u comp=%u -> %ux%u\n",
				h.cupsWidth, h.cupsHeight, bpp, bpl, h.cupsColorSpace,
				h.cupsCompression, ow, oh);

		if (!h.cupsWidth || !h.cupsHeight || !bpl) {
			cupsRasterClose(ras);
			return 3;
		}
		if (ow > 40000 || oh > 40000) {
			cupsRasterClose(ras);
			return 3;
		}
		/* 只处理单通道(1/8/16bpp) 与 RGB/RGBA(24/32bpp) */
		if (!(bpp == 1 || bpp == 8 || bpp == 16 || bpp == 24 || bpp == 32)) {
			cupsRasterClose(ras);
			return 3;
		}

		if (bpl > bpl_max) {
			bpl_max = bpl;
			line = realloc(line, bpl_max);
		}
		if (h.cupsWidth > ink_max) {
			ink_max = h.cupsWidth;
			ink = realloc(ink, ink_max * sizeof(unsigned int));
		}
		if ((ow + 7) / 8 > obuf_max) {
			obuf_max = (ow + 7) / 8;
			obuf = realloc(obuf, obuf_max);
		}
		if (!line || !ink || !obuf) {
			cupsRasterClose(ras);
			return 2;
		}

		printf("P4\n%u %u\n", ow, oh);

		{
		unsigned int srcrow = 0;	/* 已读入 ink[] 的源行数 */
		/* 列映射表：目标像素 -> 源列，避免内循环里做除法（A5 上没有硬件 64 位除） */
		if (!colmap || ow > colmap_max) {
			colmap_max = ow;
			colmap = realloc(colmap, colmap_max * sizeof(unsigned short));
		}
		if (!colmap) {
			cupsRasterClose(ras);
			return 2;
		}
		for (x = 0; x < ow; x++) {
			unsigned int sx = (unsigned int)((unsigned long long)x * h.cupsWidth / ow);
			if (sx >= h.cupsWidth) sx = h.cupsWidth - 1;
			colmap[x] = (unsigned short)sx;
		}

		for (oy = 0; oy < oh; oy++) {
			unsigned int want = (unsigned int)((unsigned long long)oy * h.cupsHeight / oh);

			if (want >= h.cupsHeight)
				want = h.cupsHeight - 1;
			/* 顺序读，推进到需要的源行；放大时同一行会被复用 */
			while (srcrow <= want) {
				if (!cupsRasterReadPixels(ras, line, bpl)) {
					memset(line, 0, bpl);	/* 读失败补白行，别把作业打死 */
					to_ink(line, ink, h.cupsWidth, bpp, h.cupsColorSpace);
					srcrow = want + 1;
					break;
				}
				to_ink(line, ink, h.cupsWidth, bpp, h.cupsColorSpace);
				srcrow++;
			}
			memset(obuf, 0, (ow + 7) / 8);
			{
				const unsigned char *brow = bayer[oy & 7];
				unsigned char *op = obuf;
				unsigned int acc = 0;
				for (x = 0; x < ow; x++) {
					unsigned int th = brow[x & 7] * 4;
					acc = (acc << 1) | (ink[colmap[x]] > th ? 1u : 0u);
					if ((x & 7) == 7) {
						*op++ = (unsigned char)acc;
						acc = 0;
					}
				}
				if (ow & 7)
					*op++ = (unsigned char)(acc << (8 - (ow & 7)));
			}
			if (fwrite(obuf, 1, (ow + 7) / 8, stdout) != (ow + 7) / 8) {
				cupsRasterClose(ras);
				return 2;
			}
		}
		/* 目标行数少于源行数时，把剩余源行读掉 */
		while (srcrow < h.cupsHeight) {
			if (!cupsRasterReadPixels(ras, line, bpl))
				break;
			srcrow++;
		}
		}
		pages++;
	}
	cupsRasterClose(ras);
	fflush(stdout);
	return pages ? 0 : 3;
}
