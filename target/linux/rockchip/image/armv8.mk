# SPDX-License-Identifier: GPL-2.0-only
#
# Copyright (C) 2020 Tobias Maedel

# RK3576：把 boot.img(SHA1+AVB) / p8 末尾 AVB footer / vbmeta / squashfs 打成一个
# tar.gz —— 这正是本板 sysupgrade(platform-rk3576.sh) 认的格式，LuCI 可直接上传。
# 生成链路与项目脚本一致：build_bootimg_emmc.py → sign_boot.py(avbtool) → tar
define Build/rk3576-sysupgrade-tar
	$(TOPDIR)/target/linux/rockchip/image/rk3576/mk-sysupgrade.sh \
		$(LINUX_DIR)/arch/arm64/boot/Image \
		$(LINUX_DIR)/arch/arm64/boot/dts/$(DEVICE_DTS).dtb \
		$(IMAGE_ROOTFS) $(@) $(@D)
endef

define Device/friendlyarm_nanopi-r2s
  DEVICE_VENDOR := FriendlyARM
  DEVICE_MODEL := NanoPi R2S
  SOC := rk3328
  UBOOT_DEVICE_NAME := nanopi-r2s-rk3328
  IMAGE/sysupgrade.img.gz := boot-common | boot-script nanopi-r2s | pine64-img | gzip | append-metadata
  DEVICE_PACKAGES := kmod-usb-net-rtl8152
endef
TARGET_DEVICES += friendlyarm_nanopi-r2s

define Device/pine64_rockpro64
  DEVICE_VENDOR := Pine64
  DEVICE_MODEL := RockPro64
  SOC := rk3399
  UBOOT_DEVICE_NAME := rockpro64-rk3399
  IMAGE/sysupgrade.img.gz := boot-common | boot-script | pine64-img | gzip | append-metadata
endef
TARGET_DEVICES += pine64_rockpro64

define Device/radxa_rock-pi-4
  DEVICE_VENDOR := Radxa
  DEVICE_MODEL := ROCK Pi 4
  SOC := rk3399
  SUPPORTED_DEVICES := radxa,rockpi4
  UBOOT_DEVICE_NAME := rock-pi-4-rk3399
  IMAGE/sysupgrade.img.gz := boot-common | boot-script | pine64-img | gzip | append-metadata
endef
TARGET_DEVICES += radxa_rock-pi-4

# RK3566 (Panther X2): boot chain is TPL/ATF from rkbin + U-Boot 2026.07, see
# package/boot/uboot-rockchip-rk356x and package/boot/rockchip-rkbin.
# U-Boot comes from the upstream "generic-rk3568" target: its DT explicitly
# covers RK3566/RK3568 with eMMC, SD-card and serial2 at 1500000n8, which is
# what this board uses for its console.
define Device/panther_x2
  DEVICE_VENDOR := Panther
  DEVICE_MODEL := X2
  DEVICE_DTS := rockchip/rk3566-panther-x2
  SUPPORTED_DEVICES := panther,x2
  SOC := rk3566
  UBOOT_DEVICE_NAME := generic-rk3568
  IMAGE/sysupgrade.img.gz := boot-common | boot-script | pine64-img | gzip | append-metadata
  DEVICE_PACKAGES := e2fsprogs mkf2fs fdisk cfdisk partx-utils block-mount \
    parted resize2fs losetup f2fsck \
    dosfstools kmod-fs-vfat kmod-fs-msdos kmod-fs-ext4 \
    kmod-nls-cp437 kmod-nls-utf8 \
    ntfs-3g kmod-fuse \
    kmod-usb-storage kmod-usb-storage-uas kmod-usb-storage-extras \
    kmod-usb-net-rtl8152 \
    kmod-brcmfmac cypress-firmware-43430-sdio wpad-basic-openssl iw kmod-bluetooth \
    kmod-rk-vcodec-rk3566 \
    luci-app-vputrans luci-app-rk35xx-ocr rk35xx-npu-runtime luci-app-rk35xx-yolov5n panel-ap-setup sht2x -urngd
endef
TARGET_DEVICES += panther_x2

# RK3566 (JP TV Box 3566): same boot chain as the Panther X2 (TPL/ATF from
# rkbin + U-Boot generic-rk3568, serial2 at 1500000n8).  The board has no SD
# slot at all: the eMMC is mmc0 (/dev/mmcblk0) and is the only boot medium.
# The wifi/bluetooth combo is a BCM43438-class module on SDIO/UART, i.e. the
# same firmware blobs the Panther X2 vendors.
define Device/jp_tv
  DEVICE_VENDOR := JP
  DEVICE_MODEL := TV Box 3566
  DEVICE_DTS := rockchip/rk3566-jp-tvbox
  SUPPORTED_DEVICES := jp-tvbox,rk3566
  SOC := rk3566
  UBOOT_DEVICE_NAME := generic-rk3568
  IMAGE/sysupgrade.img.gz := boot-common | boot-script | pine64-img | gzip | append-metadata
  DEVICE_PACKAGES := e2fsprogs mkf2fs fdisk cfdisk partx-utils block-mount \
    parted resize2fs losetup f2fsck \
    dosfstools kmod-fs-vfat kmod-fs-msdos kmod-fs-ext4 \
    kmod-nls-cp437 kmod-nls-utf8 \
    ntfs-3g kmod-fuse \
    kmod-usb-storage kmod-usb-storage-uas kmod-usb-storage-extras \
    kmod-brcmfmac brcmfmac-nvram-jp-tv \
    wpad-basic-openssl iw kmod-bluetooth \
    kmod-rk-vcodec-rk3566 kmod-rk-spdif kmod-rk-simple-card kmod-rk-i2s \
    kmod-ata-ahci-dwc kmod-openvfd openvfd -urngd \
    luci-app-vputrans rk35xx-npu-ocr luci-app-rk35xx-ocr rk35xx-npu-runtime luci-app-rk35xx-yolov5n
endef
TARGET_DEVICES += jp_tv

# RK3528 (HINLINK OPC-H28K): boot chain is TPL/ATF from rkbin + U-Boot 2026.07,
# see package/boot/uboot-rockchip-rk3528 and package/boot/rockchip-rkbin.
define Device/hinlink_opc-h28k
  DEVICE_VENDOR := HINLINK
  DEVICE_MODEL := OPC-H28K
  SOC := rk3528
  DEVICE_DTS := rockchip/rk3528-opc-h28k
  UBOOT_DEVICE_NAME := generic-rk3528
  IMAGE/sysupgrade.img.gz := boot-common | boot-script | pine64-img | gzip | append-metadata
  DEVICE_PACKAGES := kmod-r8168 e2fsprogs mkf2fs \
    fdisk cfdisk partx-utils block-mount parted resize2fs losetup f2fsck dosfstools \
    kmod-fs-vfat kmod-fs-msdos kmod-nls-cp437 kmod-nls-utf8 \
    ntfs-3g kmod-fuse \
    kmod-usb-storage kmod-usb-storage-uas kmod-usb-storage-extras -urngd
endef
TARGET_DEVICES += hinlink_opc-h28k

# RK3576 (Rockchip TEST1 V10 + RK628 HDMI-RX carrier).  The vendor U-Boot that
# ships on the eMMC is left in place for now, so the image only carries the
# kernel + rootfs; the bring-up devicetree enables UART0 and eMMC only.
define Device/rockchip_rk3576_test1
  DEVICE_VENDOR := Rockchip
  DEVICE_MODEL := RK3576 TEST1 V10
  SOC := rk3576
  DEVICE_DTS := rockchip/rk3576-test1-v10-bringup
  SUPPORTED_DEVICES := rockchip,rk3576-test1-v10
  # The vendor U-Boot on the eMMC is kept, so the image must NOT carry an
  # idbloader/u-boot.itb.  Clear the variable explicitly: DEVICE_VARS leak from
  # the previous device definition (hinlink_opc-h28k sets generic-rk3528), and
  # a non-empty value makes pine64-img dd rk3528 bootloader files that were
  # never built -> image build fails.
  UBOOT_DEVICE_NAME :=
  # 只产出一个包：LuCI / sysupgrade 直接可用的 tar.gz（约 14MB）
  #   boot.img + boot-footer.bin + vbmeta.img + rootfs.squashfs
  # 不再生成通用两分区 *sysupgrade.img.gz —— 那个对本板是废文件：
  # p15 在 4GiB，那个镜像里根本没有，刷上去只会写坏分区布局。
  IMAGES := sysupgrade.tar.gz
  IMAGE/sysupgrade.tar.gz := rk3576-sysupgrade-tar
  DEVICE_PACKAGES := e2fsprogs mkf2fs fdisk cfdisk partx-utils block-mount \
    parted resize2fs losetup f2fsck dosfstools \
    kmod-fs-vfat kmod-fs-msdos kmod-fs-ext4 kmod-nls-cp437 kmod-nls-utf8 \
    ntfs-3g kmod-fuse \
    kmod-usb-storage kmod-usb-storage-uas kmod-usb-storage-extras \
    kmod-usb-net-rtl8152 kmod-usb-net-cdc-ether kmod-usb-net-asix \
    kmod-usb-net-asix-ax88179 \
    kmod-brcmfmac kmod-mac80211 kmod-cfg80211 wpad-basic-openssl iw kmod-bluetooth \
    kmod-rk-vcodec-rk3576 librga rockchip-mpp \
    kmod-sound-soc-core kmod-sound-soc-es8328 kmod-sound-soc-simple-card \
    kmod-sound-soc-rockchip-sai kmod-sound-soc-rockchip-multicodecs \
    kmod-cryptodev kmod-dm lvm2 kmod-crypto-rockchip-v4 \
    kmod-ata-ahci-dwc \
    kmod-usb-net-qmi-wwan kmod-usb-net-cdc-mbim kmod-usb-serial-option \
    kmod-usb-serial kmod-usb-serial-wwan kmod-usb-net-cdc-ncm kmod-usb-wdm \
    usb-modeswitch uqmi \
    usbutils mount-utils badblocks \
    alsa-utils -urngd \
    rk35xx-npu-ocr luci-app-rk35xx-ocr rk35xx-npu-runtime \
    rkllm-runtime luci-app-rkllm \
    rk35xx-yolov5n luci-app-rk35xx-yolov5n \
    luci-app-vputrans
endef
TARGET_DEVICES += rockchip_rk3576_test1
