define Device/Default
  FILESYSTEMS := ext4
  IMAGES := emmc.img
  KERNEL_DEPENDS = $$(wildcard $(DTS_DIR)/$$(DEVICE_DTS).dts)
  KERNEL_LOADADDR := 0x01080000
  KERNEL_NAME := Image
  KERNEL := kernel-bin | uImage none
  PROFILES = Default $$(DEVICE_NAME)
endef

define Device/thunder-onecloud
  DEVICE_DTS := meson8b-onecloud
  DEVICE_TITLE := Thunder OneCloud
  KERNEL_LOADADDR := 0x00208000
  IMAGES += emmc.burn.img.gz sysupgrade.img.gz
  DEVICE_PACKAGES := kmod-fs-vfat kmod-nls-cp437 kmod-nls-utf8
  IMAGE/emmc.img := boot-script onecloud | emmc-common $$(DEVICE_NAME)
  IMAGE/emmc.burn.img.gz := boot-script onecloud | onecloud-burn $$(DEVICE_NAME) | gzip
  # 升级包 = 整盘镜像（MBR + p1 + p2），与 emmc.img 同一份产物；
  # 设备端按分区表把每个分区 dd 到对应分区，分区表和前 4 MiB 的 bootloader 区不动。
  IMAGE/sysupgrade.img.gz := boot-script onecloud | emmc-common $$(DEVICE_NAME) | gzip
endef
TARGET_DEVICES += thunder-onecloud
