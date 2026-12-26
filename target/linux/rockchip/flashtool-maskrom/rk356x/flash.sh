#!/bin/bash
#
# RK356x（panther-x2 / jp_tv 等）maskrom 刷机
#
#   ./flash.sh <image.img|image.img.gz>
#   ./flash.sh --list
#
# 思路与 rk3576/flash.sh 相同：db 偶发超时是常态，整轮重试即可。
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
TOOL=${TOOL:-$HERE/rkdeveloptool}
LOADER=${LOADER:-$HERE/rk356x_loader_v1.26.114.bin}
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-$HERE/../lib}"
ROUNDS=${ROUNDS:-15}

log() { printf '%s\n' "$*"; }
die() { printf '!! %s\n' "$*" >&2; exit 1; }

[ -x "$TOOL" ]   || die "找不到 $TOOL"
[ -f "$LOADER" ] || die "找不到 loader $LOADER"

if [ "${1:-}" = "--list" ]; then
	log "工具:   $TOOL"; "$TOOL" -V 2>&1 | head -1
	log "loader: $LOADER"
	if lsusb 2>/dev/null | grep -q 2207; then log "设备:   处于 Maskrom"; else log "设备:   未见 Maskrom（按住 RECOVERY 再上电，或短接 eMMC CLK）"; fi
	exit 0
fi
[ $# -ge 1 ] || { sed -n '2,8p' "$0"; exit 1; }

IMG=$1
[ -f "$IMG" ] || die "镜像不存在: $IMG"
case "$IMG" in
*.gz)
		log "  解压到 /tmp …"
		# OpenWrt 的 sysupgrade.img.gz 末尾带 append-metadata（JSON+签名），
		# gzip 会报 "decompression OK, trailing garbage ignored" 并返回 2；
		# 这不是解压失败，不能直接 || die。
		err=$(mktemp /tmp/flash-gzip.XXXXXX)
		gzip -dc "$IMG" > /tmp/rk356x-flash.img 2>"$err"
		rc=$?
		if [ "$rc" -ne 0 ]; then
			if [ "$rc" -eq 2 ] && grep -q "trailing garbage ignored" "$err" && [ -s /tmp/rk356x-flash.img ]; then
				log "  忽略镜像末尾的 OpenWrt 元数据（trailing garbage）"
			else
				cat "$err" >&2; rm -f "$err" /tmp/rk356x-flash.img; die "解压失败（gzip rc=$rc）"
			fi
		fi
		rm -f "$err"
		IMG=/tmp/rk356x-flash.img
		;;
*.xz)  log "  解压到 /tmp …"; xz -dc  "$IMG" > /tmp/rk356x-flash.img || die "解压失败"; IMG=/tmp/rk356x-flash.img ;;
esac
log "  镜像: $IMG（$(($(stat -c%s "$IMG")/1048576))MiB）"

for rnd in $(seq 1 "$ROUNDS"); do
	log ""; log "===== 第 $rnd / $ROUNDS 轮 ====="
	ok=0
	for i in $(seq 1 120); do lsusb 2>/dev/null | grep -q 2207 && { ok=1; break; }; sleep 1; done
	[ $ok = 1 ] || die "等不到 Maskrom 设备"

	ok=0
	for a in $(seq 1 300); do
		"$TOOL" db "$LOADER" 2>&1 | grep -q succeeded && { ok=1; log "  db loader OK（第 $a 次）"; break; }
		sleep 0.2
	done
	[ $ok = 1 ] || continue

	"$TOOL" rci >/dev/null 2>&1
	sleep 2
	log "  整盘写入 LBA 0（大镜像需要几分钟，别拔线）"
	if "$TOOL" wl 0 "$IMG"; then
		log "== 写入完成，复位 =="
		"$TOOL" rd
		exit 0
	fi
	log "  写入失败，整轮重来"
done
die "重试 $ROUNDS 轮仍未成功：检查 USB 线/口、板子供电、loader 与芯片是否匹配"
