#!/bin/bash
#
# RK3576 maskrom 刷机 —— 逻辑与原 release/factory/flash-boot.sh 完全一致
# （25 轮重试 / db 最多 300 次 / 每段最多 20 次 / grep "100%" 判定）
# 只是把写死的绝对路径改成参数，并支持自动从 release/factory 生成段清单。
#
#   ./flash.sh <release/factory 目录>       自动分段写（推荐，和以前一样）
#   ./flash.sh <image.img|.img.gz>          整盘写 LBA 0
#   ./flash.sh --chunks <chunks.list>       用现成清单（每行: lba file）
#   ./flash.sh --tar <sysupgrade.tar.gz>    直接从升级包做 maskrom 首刷（一个包两用）
#   ./flash.sh --list                       只看工具/loader/设备状态
#
# 分段清单的生成规则（与 make_boot_pkg.sh 一致）：
#   bootchunks/o0*  → 0x2d800 + i*4096   （recovery p8，U-Boot 实际启动的）
#   同一批         → 0xd800  + i*4096   （boot p7，备用）
#   bootchunks/end.bin → 0x5d7f8         （AVB footer，分区最后 4KB）
#   bootchunks/vb.bin  → 0xd000          （vbmeta）
#   chunks/sw*      → 0x812400 + i*4096  （squashfs 分块）
#   chunks/wipe.bin → 0x812400 + ceil(squashfs/512)  （清掉 squashfs 之后的旧数据）
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
TOOL=${TOOL:-$HERE/rkdeveloptool}
LOADER=${LOADER:-$(ls "$HERE"/rk3576_spl_loader_*.bin 2>/dev/null | head -1)}
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-$HERE/../lib}"
ROUNDS=${ROUNDS:-25}

log() { printf '%s\n' "$*"; }
die() { printf '!! %s\n' "$*" >&2; exit 1; }

[ -x "$TOOL" ]   || die "找不到 $TOOL"
[ -f "$LOADER" ] || die "找不到 loader $LOADER"

# 本板 LBA（扇区，512B）—— 与 release/factory 的段清单一致
KERNEL_LBA=0x2d800      # p8 recovery，64MiB 起
P8_SECTORS=0x30000      # p8 = 96MiB
VB_LBA=0xd000           # p6 vbmeta
ROOTFS_LBA=0x812400     # p15 userdata（4GiB）
CH=0x1000               # 每段 2MiB = 4096 扇区

# 从一个 sysupgrade.tar.gz 直接生成段清单（boot.img→p8、footer→p8 尾、vbmeta→p6、
# squashfs→p15、wipe→squashfs 之后）。这样"LuCI 用的那个 tar"也能做 maskrom 首刷。
gen_list_from_tar() {   # $1 = sysupgrade.tar.gz, $2 = 输出清单
	local T=$1 out=$2 W _sq _n i
	[ -f "$T" ] || die "找不到 $T"
	W=$(mktemp -d /tmp/rksu.XXXXXX)
	tar xzf "$T" -C "$W" boot.img boot-footer.bin vbmeta.img rootfs.squashfs || die "解包失败（不是本板的 sysupgrade 包？）"
	_sq=$(wc -c < "$W/rootfs.squashfs")
	# p8 容量检查：96MiB
	[ "$(wc -c < "$W/boot.img")" -le $((P8_SECTORS * 512)) ] || die "boot.img 超过 p8(96MiB)"
	rm -f "$W"/t0* "$W"/s0*
	split -b 2M -d -a 2 "$W/boot.img"          "$W/t"
	split -b 2M -d -a 2 "$W/rootfs.squashfs"   "$W/s"
	# 造一个 16MiB 的 wipe 块（清掉 squashfs 之后的旧数据/旧 overlay）
	dd if=/dev/zero of="$W/wipe.bin" bs=1M count=16 status=none
	: > "$out"
	i=0; for f in "$W"/t[0-9][0-9]; do printf '0x%x %s\n' $((KERNEL_LBA + i * CH)) "$f" >> "$out"; i=$((i+1)); done
	printf '0x%x %s\n' $((KERNEL_LBA + P8_SECTORS - 8)) "$W/boot-footer.bin" >> "$out"
	printf '0x%x %s\n' $((VB_LBA)) "$W/vbmeta.img" >> "$out"
	i=0; for f in "$W"/s[0-9][0-9]; do printf '0x%x %s\n' $((ROOTFS_LBA + i * CH)) "$f" >> "$out"; i=$((i+1)); done
	printf '0x%x %s\n' $((ROOTFS_LBA + (_sq + 511) / 512)) "$W/wipe.bin" >> "$out"
	log "  已从 $T 生成段清单：$out（$(grep -c . "$out") 段，squashfs ${_sq} 字节）"
}

gen_list() {   # $1 = release/factory 目录, $2 = 输出清单
	local D=$1 out=$2 i f sq
	[ -d "$D/bootchunks" ] && [ -d "$D/chunks" ] || die "$D 不是 release/factory 结构（缺 bootchunks/ 或 chunks/）"
	: > "$out"
	i=0
	for f in "$D"/bootchunks/o0*; do printf '0x%x %s\n' $((0x2d800 + i * 4096)) "$f" >> "$out"; i=$((i + 1)); done
	i=0
	for f in "$D"/bootchunks/o0*; do printf '0x%x %s\n' $((0xd800 + i * 4096)) "$f" >> "$out"; i=$((i + 1)); done
	printf '0x%x %s\n' 0x5d7f8 "$D/bootchunks/end.bin" >> "$out"
	printf '0x%x %s\n' 0xd000  "$D/bootchunks/vb.bin"  >> "$out"
	i=0
	for f in "$D"/chunks/sw*; do printf '0x%x %s\n' $((0x812400 + i * 4096)) "$f" >> "$out"; i=$((i + 1)); done
	sq=$(wc -c < "$D/rootfs.squashfs")
	printf '0x%x %s\n' $((0x812400 + (sq + 511) / 512)) "$D/chunks/wipe.bin" >> "$out"
	log "  段清单已生成：$out（$(grep -c . "$out") 段）"
}

MODE=""
ARG=""
case "${1:-}" in
--list)
	log "工具:   $TOOL"; "$TOOL" -V 2>&1 | head -1
	log "loader: $LOADER"
	if lsusb 2>/dev/null | grep -q 2207; then log "设备:   处于 Maskrom"; else log "设备:   未见 Maskrom（断电 → 短接 BOOT/按住 RECOVERY → 插 USB → 上电）"; fi
	exit 0 ;;
--chunks) MODE=list; ARG=${2:-}; [ -f "$ARG" ] || die "清单不存在: $ARG" ;;
--tar)    MODE=fromtar; ARG=${2:-}; [ -f "$ARG" ] || die "找不到 $ARG" ;;
"")       if [ -f "$HERE/chunks.list" ]; then MODE=list; ARG=$HERE/chunks.list; else sed -n '2,20p' "$0"; exit 1; fi ;;
*)        ARG=$1 ;;
esac

if [ "$MODE" = fromtar ]; then
	LIST=/tmp/rk3576-chunks.list
	gen_list_from_tar "$ARG" "$LIST"
	MODE=list; ARG=$LIST
fi

if [ -z "$MODE" ]; then
	if [ -d "$ARG" ]; then
		if [ -f "$ARG/chunks.list" ]; then
			MODE=list; ARG=$ARG/chunks.list
			log "  使用目录内清单：$ARG（$(grep -c . "$ARG") 段）"
		else
			MODE=dir
			LIST=/tmp/rk3576-chunks.list
			gen_list "$ARG" "$LIST"
			ARG=$LIST
		fi
	elif [ -f "$ARG" ]; then
		case "$ARG" in
		*.gz|*.xz)
			need=$(gzip -l "$ARG" 2>/dev/null | awk 'NR==2{print $2}')
			avail=$(df -PB1 /tmp | awk 'NR==2{print $4}')
			[ -n "$need" ] && [ "$avail" -lt "$need" ] && log "  ⚠ /tmp 剩余 $((avail / 1048576))MiB < 需要 $((need / 1048576))MiB"
			log "  解压到 /tmp …"
			case "$ARG" in
			*.gz) gunzip -c "$ARG" > /tmp/rk3576-flash.img || die "解压失败" ;;
			*.xz) xz -dc "$ARG" > /tmp/rk3576-flash.img || die "解压失败" ;;
			esac
			ARG=/tmp/rk3576-flash.img ;;
		esac
		MODE=img
	else
		die "参数既不是目录也不是文件: $ARG"
	fi
fi

[ "$MODE" = img ] && log "  镜像: $ARG（$(($(wc -c < "$ARG") / 1048576))MiB）"

for rnd in $(seq 1 "$ROUNDS"); do
	log ""
	log "===== 第 $rnd / $ROUNDS 轮 ====="
	ok=0
	for i in $(seq 1 120); do lsusb 2>/dev/null | grep -q 2207 && { ok=1; break; }; sleep 1; done
	if [ $ok != 1 ]; then log "  等不到 Maskrom 设备（检查 USB 线/口、短接点、供电）"; continue; fi
	log "  发现 Maskrom 设备"

	ok=0
	for a in $(seq 1 300); do
		if "$TOOL" db "$LOADER" 2>&1 | grep -q succeeded; then ok=1; log "  db OK（第 $a 次）"; break; fi
		sleep 0.2
	done
	[ $ok = 1 ] || { log "  本轮 db 失败，重来"; continue; }
	sleep 2

	if [ "$MODE" = img ]; then
		log "  整盘写入 LBA 0（大镜像需要几分钟，别拔线）"
		"$TOOL" wl 0 "$ARG" || { log "  写入失败，整轮重来"; continue; }
	else
		all=1
		while read -r lba f; do
			case "$lba" in ''|\#*) continue ;; esac
			w=0
			for a in $(seq 1 20); do
				if "$TOOL" wl "$lba" "$f" 2>&1 | grep -q "100%"; then w=1; break; fi
				sleep 0.8
			done
			printf '  %-11s -> %-30s : %s\n' "$lba" "$(basename "$f")" "$([ $w = 1 ] && echo OK || echo FAIL)"
			[ $w = 1 ] || { all=0; break; }
		done < "$ARG"
		[ $all = 1 ] || { log "  有段写入失败，整轮重来"; continue; }
	fi

	log "== 全部写入 OK，复位 =="
	"$TOOL" rd
	exit 0
done

die "重试 $ROUNDS 轮仍未成功：优先怀疑 USB 线/口、板子供电、loader 与芯片不匹配"
