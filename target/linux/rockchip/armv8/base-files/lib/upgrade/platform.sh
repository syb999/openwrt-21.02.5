#!/bin/sh
#
# rockchip 平台的 sysupgrade 实现，按板名分派：
#   rockchip,rk3576-test1-v10  → 本板自定义 tar 流程（p8 内核 / p6 vbmeta / p15 rootfs，
#                                 不改分区表，写完重置 squashfs 之后的 overlay 头）
#   其它 rockchip 板子          → 上游通用整盘 img.gz 流程
# 这些 base-files 是 armv8 subtarget 共享的，rk3528/rk3566 也在里面，所以必须分派。
# rk3576-test1-v10 专用 sysupgrade 逻辑（不改原厂 GPT）
#   p8  recovery 96MiB  <- kernel (Android boot 格式 + AVB + SHA1 id)
#   p6  vbmeta   1MiB   <- 匹配的 vbmeta
#   p15 userdata 112GiB <- rootfs（squashfs 或 ext4，两种升级包都支持）
#
# 升级包是 tar.gz，必须包含 boot.img + (rootfs.squashfs | rootfs.ext4.gz)

# 分区名不能写死 mmcblk1：启用 TF 控制器(sdmmc)后 eMMC 的编号会变
# （mmc0=TF, mmc1=SDIO, mmc2=eMMC），要按"哪个 mmcblk 带 p15"动态找 eMMC。
_emmc_dev() {
	local d n
	for d in /sys/class/block/mmcblk*; do
		n=${d##*/}
		case "$n" in *p[0-9]*) continue ;; esac
		[ -e "$d/${n}p15" ] && { echo "$n"; return 0; }
	done
	return 1
}

EMMC="$(_emmc_dev)"
[ -n "$EMMC" ] || EMMC=mmcblk1

PART_KERNEL=/dev/${EMMC}p8
PART_VBMETA=/dev/${EMMC}p6
PART_ROOTFS=/dev/${EMMC}p15

# 注意：镜像里 CONFIG_PACKAGE_gzip=y 时 /bin/zcat 是 -> /usr/libexec/zcat-gnu
# （脚本内部 exec gzip -cd），stage2 默认只把 zcat 拷进 ramfs、不拷 gzip；
# 结果 ramfs 里 get_image 调 zcat 因找不到 gzip 输出为空，dd 收到 0 字节却返回 0，
# do_stage2 仍然打印 Upgrade completed 并重启 —— 旧固件没被写入。
# 把 gzip 一起带进 ramfs 才能让 get_image 正常解压 .img.gz。
RAMFS_COPY_BIN='gzip'

rk3576_platform_check_image() {
	local f="$1" m
	m="$(tar tzf "$f" 2>/dev/null)" || { echo "不是有效的升级包 (tar.gz)"; return 1; }
	echo "$m" | grep -qx boot.img || { echo "升级包缺少 boot.img"; return 1; }
	# p8 分区末尾的 AVB footer 必须一起更新，否则 U-Boot 校验不过直接不启动
	echo "$m" | grep -qx boot-footer.bin || { echo "升级包缺少 boot-footer.bin（AVB footer）"; return 1; }
	if ! echo "$m" | grep -qxE "rootfs\.(squashfs|ext4\.gz)"; then
		echo "升级包缺少 rootfs.squashfs 或 rootfs.ext4.gz"
		return 1
	fi
	return 0
}

# 切换 ramfs 前不能动 overlay：本板 / 仍是 overlayfs，upper 就是 p15 尾部的 f2fs。
# 此时 jffs2reset/umount 会让旧 rootfs 里的 /lib/upgrade/do_stage2 读不出来，stage2
# 直接失败并重启回旧 rootfs（表现为“刷了但 rootfs 没变”）。改成在 do_upgrade 里、
# 已经切换 ramfs 且旧 overlay 卸载之后再清旧 f2fs 头。
rk3576_clear_overlay() {
	local used off

	[ "$(dd if="$PART_ROOTFS" bs=1 count=4 2>/dev/null | hexdump -v -e '4/1 "%02x"')" = "68737173" ] || return 0
	# squashfs bytes_used 位于 superblock +40（小端 32 位），与 libfstools 一样按 64K 向上取整
	set -- $(dd if="$PART_ROOTFS" bs=1 skip=40 count=4 2>/dev/null | hexdump -v -e '4/1 "%02x "')
	[ -n "${4:-}" ] || return 0
	used=$((0x$4$3$2$1))
	off=$(( (used + 65535) / 65536 * 65536 ))
	echo "清除旧 overlay 头 -> $PART_ROOTFS @ $off"
	dd if=/dev/zero of="$PART_ROOTFS" bs=4096 seek=$((off / 4096)) count=1 conv=fsync
}

rk3576_platform_do_upgrade() {
	local f="$1" rf psz

	tar -xOzf "$f" boot.img > /tmp/su-boot.img || return 1
	[ -s /tmp/su-boot.img ] || { echo "boot.img 为空"; return 1; }
	echo "写入 kernel -> $PART_KERNEL"
	dd if=/tmp/su-boot.img of="$PART_KERNEL" bs=1M conv=fsync || return 1

	# AVB footer 在分区最后一个 4KB，U-Boot 只认这里；光写镜像头等于用旧 footer
	# 配新内核，哈希对不上就不启动。
	tar -xOzf "$f" boot-footer.bin > /tmp/su-footer.bin || return 1
	# stage2 的 ramfs 里没有 stat，也没有 tr（实测 "tr: not found"，dd/tar/wc 才有）
	# ⇒ 只用 wc + shell 分词，别管道给 tr/sed
	set -- $(wc -c < /tmp/su-footer.bin)
	[ "${1:-0}" = "4096" ] || { echo "footer 不是 4096 字节（实际 ${1:-0}）"; return 1; }
	psz=$(cat /sys/class/block/${EMMC}p8/size 2>/dev/null)
	[ -n "$psz" ] || psz=$(blockdev --getsz "$PART_KERNEL")
	echo "写入 AVB footer -> $PART_KERNEL (sector $((psz - 8)))"
	dd if=/tmp/su-footer.bin of="$PART_KERNEL" bs=512 seek=$((psz - 8)) conv=fsync || return 1

	if tar tzf "$f" 2>/dev/null | grep -qx vbmeta.img; then
		tar -xOzf "$f" vbmeta.img > /tmp/su-vbmeta.img
		echo "写入 vbmeta -> $PART_VBMETA"
		dd if=/tmp/su-vbmeta.img of="$PART_VBMETA" bs=4096 conv=fsync
	fi

	# 不保留配置时，旧 overlay 已随 ramfs 切换卸载，这里清零它的 f2fs 头；
	# 保留配置时不动，保留下一步根分区里原有 overlay（若偏移未变）。
	if [ -z "${UPGRADE_BACKUP:-}" ]; then
		rk3576_clear_overlay
	fi

	# ramfs 里没有 head，用 awk 取第一行
	rf="$(tar tzf "$f" | grep -xE "rootfs\.(squashfs|ext4\.gz)" | awk 'NR==1{print;exit}')"
	case "$rf" in
	rootfs.squashfs)
		echo "写入 rootfs(squashfs) -> $PART_ROOTFS"
		tar -xOzf "$f" rootfs.squashfs | dd of="$PART_ROOTFS" bs=1M conv=fsync || return 1
		;;
	rootfs.ext4.gz)
		echo "写入 rootfs(ext4) -> $PART_ROOTFS"
		tar -xOzf "$f" rootfs.ext4.gz | gunzip | dd of="$PART_ROOTFS" bs=1M conv=fsync || return 1
		;;
	*)
		echo "升级包里没有 rootfs"; return 1 ;;
	esac

	# 🔴 旧 f2fs overlay 还留在 p15 后面，会用旧文件遮蔽新 rootfs 的 /lib
	# （实测 /lib/upgrade/platform.sh 一直是被遮住的 1646B 旧版）。
	# 注意：f2fs 处于挂载状态时"dd 清零超级块"是无效的 —— f2fs 会在下次
	# sync/卸载时把 checkpoint 写回去，等于没清（还会冒损坏风险）。
	# 可靠做法：升级包里额外带一份 platform.sh，直接覆盖 overlay 上层这份。
	if tar tzf "$f" 2>/dev/null | grep -qx platform.sh; then
		tar -xOzf "$f" platform.sh > /tmp/su-platform.sh && \
			mkdir -p /lib/upgrade && \
			cp -f /tmp/su-platform.sh /lib/upgrade/platform.sh && \
			chmod 755 /lib/upgrade/platform.sh && \
			echo "已把包内的 platform.sh 同步到 overlay 上层（$(wc -c < /lib/upgrade/platform.sh) 字节）"
		rm -f /tmp/su-platform.sh
	fi

	# 关键：/rom 就是从 $PART_ROOTFS 挂的 squashfs，刚把它自己覆盖掉了。
	# 任何还要读 rootfs 的用户态动作（shutdown 脚本、日志、netifd…）都会拿到
	# 垃圾数据而卡死，所以同步完直接 reboot(2) 硬重启，不走 init 收尾。
	sync
	sync
	echo "rootfs 已写入，硬重启"
	reboot -f
	sync
	if [ -w /proc/sysrq-trigger ]; then
		echo 1 > /proc/sys/kernel/sysrq 2>/dev/null
		echo b > /proc/sysrq-trigger
	fi
	sleep 30
	echo "硬重启没生效"; return 1
}

# ================= 上游通用实现（其它 rockchip 板子） =================
# 通用流程原先只靠 export_bootdevice 把 cmdline 的 PARTUUID 和当前 MBR 磁盘标识
# 比较来定位启动盘。75_grow_rootfs 用 parted 扩容后 MBR 磁盘标识可能被改写
# （老固件就是这样），导致 sysupgrade 报 "Unable to determine upgrade device" /
# LuCI 提示“文件不支持格式”，同时 platform_copy_config 也找不到 kernel 分区。
# 这里保留原逻辑，失败时回退到当前根文件系统挂载的块设备，反查其父磁盘。
_rockchip_bootdevice() {
	if export_bootdevice; then
		return 0
	fi

	local majmin link disk key val major minor
	majmin="$(awk '$5 == "/rom" { print $3; exit }' /proc/self/mountinfo 2>/dev/null)"
	[ -n "$majmin" ] || majmin="$(awk '$5 == "/overlay" { print $3; exit }' /proc/self/mountinfo 2>/dev/null)"
	[ -n "$majmin" ] || return 1
	link="$(readlink -f "/sys/dev/block/$majmin" 2>/dev/null)"
	[ -n "$link" ] || return 1
	if [ -r "$link/partition" ]; then
		disk="$(basename "$(dirname "$link")")"
	else
		disk="$(basename "$link")"
	fi
	[ -r "/sys/class/block/$disk/uevent" ] || return 1
	major=""
	minor=""
	while IFS='=' read -r key val; do
		case "$key" in
			MAJOR) major="$val" ;;
			MINOR) minor="$val" ;;
		esac
	done < "/sys/class/block/$disk/uevent"
	[ -n "$major" ] && [ -n "$minor" ] || return 1
	export BOOTDEV_MAJOR="$major"
	export BOOTDEV_MINOR="$minor"
	return 0
}

generic_platform_check_image() {
	local diskdev partdev diff

	_rockchip_bootdevice && export_partdevice diskdev 0 || {
		echo "Unable to determine upgrade device"
		return 1
	}

	get_partitions "/dev/$diskdev" bootdisk

	#extract the boot sector from the image
	get_image "$@" | dd of=/tmp/image.bs count=1 bs=512b 2>/dev/null

	get_partitions /tmp/image.bs image

	#compare tables
	diff="$(grep -F -x -v -f /tmp/partmap.bootdisk /tmp/partmap.image)"

	rm -f /tmp/image.bs /tmp/partmap.bootdisk /tmp/partmap.image

	if [ -n "$diff" ]; then
		echo "Partition layout has changed. Full image will be written."
		ask_bool 0 "Abort" && exit 1
		return 0
	fi
}

platform_copy_config() {
	local partdev

	_rockchip_bootdevice >/dev/null 2>&1 || true
	if export_partdevice partdev 1; then
		mount -o rw,noatime "/dev/$partdev" /mnt
		cp -af "$UPGRADE_BACKUP" "/mnt/$BACKUP_FILE"
		umount /mnt
	fi
}

generic_platform_do_upgrade() {
	local diskdev partdev diff

	_rockchip_bootdevice && export_partdevice diskdev 0 || {
		echo "Unable to determine upgrade device"
		return 1
	}

	sync

	if [ "$UPGRADE_OPT_SAVE_PARTITIONS" = "1" ]; then
		get_partitions "/dev/$diskdev" bootdisk

		#extract the boot sector from the image
		get_image "$@" | dd of=/tmp/image.bs count=1 bs=512b

		get_partitions /tmp/image.bs image

		#compare tables
		diff="$(grep -F -x -v -f /tmp/partmap.bootdisk /tmp/partmap.image)"
	else
		diff=1
	fi

	if [ -n "$diff" ]; then
		get_image "$@" | dd of="/dev/$diskdev" bs=4096 conv=fsync

		# Separate removal and addtion is necessary; otherwise, partition 1
		# will be missing if it overlaps with the old partition 2
		partx -d - "/dev/$diskdev"
		partx -a - "/dev/$diskdev"

		return 0
	fi

	#iterate over each partition from the image and write it to the boot disk
	while read part start size; do
		if export_partdevice partdev $part; then
			echo "Writing image to /dev/$partdev..."
			get_image "$@" | dd of="/dev/$partdev" ibs="512" obs=1M skip="$start" count="$size" conv=fsync
		else
			echo "Unable to find partition $part device, skipped."
		fi
	done < /tmp/partmap.image

	#copy partition uuid
	echo "Writing new UUID to /dev/$diskdev..."
	get_image "$@" | dd of="/dev/$diskdev" bs=1 skip=440 count=4 seek=440 conv=fsync
}

platform_pre_upgrade() {
	# 不要在这里 jffs2reset 或 umount /overlay！
	# stage2 紧接着要 switch_to_ramfs：从当前 overlayfs 根把 busybox/gzip 等
	# 拷进 ramfs，再 pivot_root。提前清 overlay（jffs2reset 会擦 upper）或
	# umount /overlay 都会破坏当前根，switch_to_ramfs 失败 → upgraded 直接
	# reboot：旧固件重新启动、配置被清掉，新固件完全没写（“设备只是被重置了”）。
	# 不保留配置时也不需要在这里清：整盘/分区镜像里的 rootfs 及其后的零填充
	# 会覆盖旧 overlay，启动后 fstools 自动重建；保留配置则由 backup 恢复。
	return 0
}

# ================= 分派 =================
platform_check_image() {
	case "$(board_name)" in
	rockchip,rk3576-test1-v10) rk3576_platform_check_image "$@" ;;
	*)                         generic_platform_check_image "$@" ;;
	esac
}

platform_do_upgrade() {
	case "$(board_name)" in
	rockchip,rk3576-test1-v10) rk3576_platform_do_upgrade "$@" ;;
	*)                         generic_platform_do_upgrade "$@" ;;
	esac
}
