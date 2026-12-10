# SPDX-License-Identifier: GPL-2.0-or-later
#
# Thunder OneCloud: uImage + boot.scr + dtb live on the FAT partition p1, the
# rootfs on p2.  The sysupgrade image is the full-disk image (MBR + p1 + p2,
# the same artefact as emmc.img), so upgrading is the upstream partition-image
# flow used by rockchip/x86: every partition of the image is written into the
# matching partition of the boot medium with dd.  The on-disk partition table
# and the bootloader area (first 4 MiB) are never written, and the rootfs may
# live on a larger partition than the image's -- the first boot grows the
# filesystem (/root/resize.sh).
#
# Only dd/cat/grep/awk/hexdump are used here: platform_do_upgrade runs inside
# the minimal stage2 ramfs (lib/upgrade/stage2 switch_to_ramfs), which has no
# tar, gzip, head, tr or stat.

REQUIRE_IMAGE_METADATA=0

onecloud_bootdev() {
	export_bootdevice >/dev/null 2>&1 || return 1
	export_partdevice diskdev 0 || return 1
}

onecloud_image_partmap() { # <image> <outfile>
	get_image "$1" | dd of=/tmp/image.bs bs=512 count=1 2>/dev/null

	[ "$(dd if=/tmp/image.bs bs=2 count=1 skip=255 2>/dev/null)" = $'\x55\xAA' ] || {
		echo "Invalid image (no MBR)"
		return 1
	}

	get_partitions /tmp/image.bs "$2"
}

platform_check_image() {
	local img="$1" part start size dev devsz n=0

	onecloud_bootdev || {
		echo "Unable to determine the upgrade device"
		return 1
	}

	onecloud_image_partmap "$img" image || return 1
	[ -s /tmp/partmap.image ] || {
		echo "Image has no partition table"
		return 1
	}

	while read part start size; do
		n=$((n + 1))
		export_partdevice dev "$part" || {
			echo "Image partition $part does not exist on /dev/$diskdev"
			return 1
		}
		devsz="$(cat /sys/class/block/$dev/size 2>/dev/null)"
		if [ -z "$devsz" ] || [ "$size" -gt "$devsz" ]; then
			echo "partition $part: image ($size sectors) longer than disk ($devsz), refusing"
			return 1
		fi
	done < /tmp/partmap.image

	[ "$n" -eq 2 ] || {
		echo "Image must carry 2 partitions (boot, rootfs), found $n"
		return 1
	}

	set -- $(awk 'NR==1 { print $2; exit }' /tmp/partmap.image)
	[ -n "$1" ] || {
		echo "Invalid partition table in image"
		return 1
	}
	get_image "$img" | dd bs=512 skip="$1" count=1 2>/dev/null |
		dd bs=1 skip=54 count=3 2>/dev/null | grep -qF FAT || {
		echo "Image partition 1 is not a FAT boot partition"
		return 1
	}

	return 0
}

platform_do_upgrade() {
	local img="$1" part start size dev devsz

	onecloud_image_partmap "$img" image || {
		echo "Unable to read the partition table of $img"
		return 1
	}

	while read part start size; do
		export_partdevice dev "$part" || {
			echo "Partition $part not found, refusing to upgrade"
			return 1
		}
		devsz="$(cat /sys/class/block/$dev/size 2>/dev/null)"
		if [ -z "$devsz" ] || [ "$size" -gt "$devsz" ]; then
			echo "partition $part: image ($size sectors) longer than disk ($devsz), refusing"
			return 1
		fi
		echo "Writing image to /dev/$dev (sector $start, $size sectors) ..."
		get_image "$img" |
			dd of="/dev/$dev" ibs=512 obs=1M skip="$start" count="$size" conv=fsync || {
			echo "Failed to write /dev/$dev"
			return 1
		}
	done < /tmp/partmap.image

	sync
	echo "Rootfs written; config is not preserved (first boot uses the image defaults)"
	return 0
}
