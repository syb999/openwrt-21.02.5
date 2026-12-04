#!/bin/sh
# 由 image 构建调用：内核 Image + DTB + rootfs.squashfs → sysupgrade.tar.gz
#   mk-sysupgrade.sh <Image> <dtb> <rootfs.squashfs> <输出 tar.gz> <工作目录>
#
# 除了打包，这里还负责补齐两样"构建流程不会自动做、但缺了就出事"的东西：
#   1) lib/modules/<ver>/modules.dep —— 缺了 kmodloader 无法解析依赖，
#      启动时报 "missing dependency scsi_mod" 之类，USB 存储/文件系统模块全起不来
#   2) lib/upgrade/platform.sh —— 必须是树里那份修好的（用 wc 取长度、overlay 按
#      4KB 对齐重置）。TARGET_DIR 里经常是旧的，直接打进去会让下一次升级失败。
set -e

IMG=$1; DTB=$2; SQ=$3; OUT=$4; WD=$5
[ -n "$WD" ] || { echo "用法: $0 <Image> <dtb> <squashfs> <out.tar.gz> <workdir>" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
TOPDIR_REAL=${TOPDIR:-$(cd "$HERE/../../../../.." && pwd)}
PLATFORM_SH="$TOPDIR_REAL/target/linux/rockchip/armv8/base-files/lib/upgrade/platform.sh"

mkdir -p "$WD/out" "$WD/boot"
cp -f "$IMG" "$WD/out/Image"
cp -f "$DTB" "$WD/out/rk3576-test1-v10-bringup.dtb"

# ── 1) rootfs 补 modules.dep + platform.sh，再重打 squashfs ──────────────
SD=$(mktemp -d "$WD/sq.XXXXXX")
unsquashfs -f -q -no-exit-code -d "$SD" "$SQ" >/dev/null 2>&1 || true

_modver=$(ls "$SD/lib/modules" 2>/dev/null | head -1)
if [ -n "$_modver" ]; then
	# depmod 用宿主的（板上没有 depmod）；-b 指定根目录，写进 lib/modules/<ver>/
	depmod -b "$SD" "$_modver" >/dev/null 2>&1 || depmod -a -b "$SD" "$_modver" >/dev/null 2>&1 || true
fi
if [ -f "$PLATFORM_SH" ]; then
	mkdir -p "$SD/lib/upgrade"
	cp -f "$PLATFORM_SH" "$SD/lib/upgrade/platform.sh"
	chmod 755 "$SD/lib/upgrade/platform.sh"
fi
rm -f "$WD/rootfs.squashfs"
mksquashfs "$SD" "$WD/rootfs.squashfs" -all-root -comp xz -b 262144 -noappend >/dev/null 2>&1
rm -rf "$SD"

# ── 2) boot.img（Android 格式）+ AVB 签名 ────────────────────────────────
export RK_OUT="$WD/out"
export ROOTFS_TYPE=squashfs   # 必须！build_bootimg 默认 ext4，写错 cmdline 会挂不了根
export RK_AVBTOOL="$HERE/avbtool.py"
export RK_AVB_KEY="$HERE/avb-test-key.pem"
python3 "$HERE/build_bootimg_emmc.py" >/dev/null
python3 "$HERE/sign_boot.py" "$WD/out/boot-emmc.img" recovery 0x2d800 "$WD/boot" 100663296 >/dev/null

# sign_boot.py 把"补好 SHA1 + AVB footer"的镜像写到 work+".img"（= $WD/boot.img），
# 输入的 out/boot-emmc.img 是不签名的原件 —— 拿错的后果就是 U-Boot 报
# "Hash from header: 0x000..0" + "invalid vbmeta header"，直接不进系统。
# 裁剪长度 = 原件长度 + 64KiB（resource/DTB 段在 kernel_size 之外，必须保留）
_orig=$(wc -c < "$WD/out/boot-emmc.img")
TRIM=$(( _orig + 65536 ))
head -c "$TRIM" "$WD/boot.img" > "$WD/boot-trim.img"
cp -f "$WD/boot-trim.img"     "$WD/boot.img"
cp -f "$WD/boot/end.bin"      "$WD/boot-footer.bin"
cp -f "$WD/boot/vb.bin"       "$WD/vbmeta.img"

# ── 3) 打包 ──────────────────────────────────────────────────────────────
cp -f "$PLATFORM_SH" "$WD/platform.sh"
( cd "$WD" && tar -czf "$OUT" boot.img boot-footer.bin vbmeta.img rootfs.squashfs platform.sh )
echo "sysupgrade.tar.gz: boot.img $(wc -c < "$WD/boot.img") + footer $(wc -c < "$WD/boot-footer.bin") + vbmeta $(wc -c < "$WD/vbmeta.img") + squashfs $(wc -c < "$WD/rootfs.squashfs")"
