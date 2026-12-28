# SPDX-License-Identifier: GPL-2.0-only
#
# Rockchip target kernel modules.
#
# The vendor video codec (MPP) stack is built as the single loadable module
# rk_vcodec.ko, but the encoders differ per SoC generation. RK3566/RK3568 use
# the rkv-encoder-v1 block (mpp_rkvenc.o, CONFIG_ROCKCHIP_MPP_RKVENC) while
# RK3576 uses rkv-encoder-v2 (mpp_rkvenc2.o, CONFIG_ROCKCHIP_MPP_RKVENC2).
# Expose two kmod packages so each device profile pulls in only its own
# encoder driver set, instead of forcing one SoC's choice on every board via
# the shared armv8 kernel config fragment.
#
# The remaining MPP block options (VDPU2/VEPU2/JPGDEC/JPGENC/VDPP) stay off in
# armv8/config-5.4; RKVDEC2 is shared by both SoCs.

define KernelPackage/rk-vcodec-rk3566
  SUBMENU:=Other modules
  TITLE:=Rockchip RK3566/RK3568 MPP video codec service
  DEPENDS:=@TARGET_rockchip
  KCONFIG:=CONFIG_ROCKCHIP_MPP_SERVICE=m \
	CONFIG_ROCKCHIP_MPP_RKVDEC2=m \
	CONFIG_ROCKCHIP_MPP_RKVENC=m \
	CONFIG_ROCKCHIP_MPP_RKVENC2=n \
	CONFIG_ROCKCHIP_MPP_VDPU2=m \
	CONFIG_ROCKCHIP_MPP_VEPU2=m \
	CONFIG_ROCKCHIP_MPP_JPGDEC=m \
	CONFIG_ROCKCHIP_MPP_JPGENC=n \
	CONFIG_ROCKCHIP_MPP_VDPP=n
  FILES:=$(LINUX_DIR)/drivers/video/rockchip/mpp/rk_vcodec.ko
  AUTOLOAD:=$(call AutoLoad,90,rk_vcodec)
endef

define KernelPackage/rk-vcodec-rk3566/description
 Rockchip MPP video codec service for RK3566/RK3568: rkvdec2 decoder,
 rkv-encoder-v1 (mpp_rkvenc) hardware H.264/H.265 encoder, plus the
 VDPU2/VEPU2/JPEG decoder blocks that MPP userspace expects on these SoCs.
endef

define KernelPackage/rk-vcodec-rk3576
  SUBMENU:=Other modules
  TITLE:=Rockchip RK3576 MPP video codec service
  DEPENDS:=@TARGET_rockchip
  KCONFIG:=CONFIG_ROCKCHIP_MPP_SERVICE=m \
	CONFIG_ROCKCHIP_MPP_RKVDEC2=m \
	CONFIG_ROCKCHIP_MPP_RKVENC=n \
	CONFIG_ROCKCHIP_MPP_RKVENC2=m \
	CONFIG_ROCKCHIP_MPP_VDPU2=n \
	CONFIG_ROCKCHIP_MPP_VEPU2=n \
	CONFIG_ROCKCHIP_MPP_JPGDEC=m \
	CONFIG_ROCKCHIP_MPP_JPGENC=m \
	CONFIG_ROCKCHIP_MPP_VDPP=n
  FILES:=$(LINUX_DIR)/drivers/video/rockchip/mpp/rk_vcodec.ko
  AUTOLOAD:=$(call AutoLoad,90,rk_vcodec)
endef

define KernelPackage/rk-vcodec-rk3576/description
 Rockchip MPP video codec service for RK3576: rkvdec2 decoder,
 rkv-encoder-v2 (mpp_rkvenc2) hardware H.264/H.265 encoder, plus JPEG
 decoder/encoder blocks expected by MPP userspace.
endef

$(eval $(call KernelPackage,rk-vcodec-rk3566))
$(eval $(call KernelPackage,rk-vcodec-rk3576))

#
# SPDIF (optical) output - JP TV Box 3566.
#
# The SoC SPDIF transmitter (spdif@fe460000) plus the generic
# simple-audio-card machine driver and the "linux,spdif-dit" dummy codec give
# one ALSA card named "SPDIF" whose only PCM is the optical output.  All three
# are modules so that the other rockchip boards neither build nor load them;
# the driver patch that teaches rockchip_spdif.ko about "rockchip,rk3568-spdif"
# is patches-5.4/336.
#
define KernelPackage/rk-spdif
  SUBMENU:=$(SOUND_MENU)
  TITLE:=Rockchip SPDIF transmitter (rk3568)
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core +kmod-sound-soc-spdif
  KCONFIG:= \
	CONFIG_SND_SOC_ROCKCHIP \
	CONFIG_SND_SOC_ROCKCHIP_SPDIF
  FILES:=$(LINUX_DIR)/sound/soc/rockchip/snd-soc-rockchip-spdif.ko
  AUTOLOAD:=$(call AutoLoad,60,snd-soc-rockchip-spdif)
endef

define KernelPackage/rk-spdif/description
 Rockchip SPDIF transmitter as an ASoC CPU DAI (used by the JP TV Box 3566
 optical output together with kmod-sound-simple-card).
endef

$(eval $(call KernelPackage,rk-spdif))

define KernelPackage/rk-simple-card
  SUBMENU:=$(SOUND_MENU)
  TITLE:=Simple Audio Card
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core
  KCONFIG:= \
	CONFIG_SND_SIMPLE_CARD \
	CONFIG_SND_SIMPLE_CARD_UTILS
  FILES:= \
	$(LINUX_DIR)/sound/soc/generic/snd-soc-simple-card-utils.ko \
	$(LINUX_DIR)/sound/soc/generic/snd-soc-simple-card.ko
  AUTOLOAD:=$(call AutoLoad,62,snd-soc-simple-card-utils snd-soc-simple-card)
endef

define KernelPackage/rk-simple-card/description
 Generic simple-audio-card ASoC machine driver, driven by the "spdif-sound"
 node of the board device tree.
endef

$(eval $(call KernelPackage,rk-simple-card))

#
# SATA (AHCI) - JP TV Box 3566.
#
# The box has one SATA port on the SoC's second DWC AHCI controller
# (sata2 @ 0xfc800000 through combphy2).  There is no rockchip-specific AHCI
# driver to port: the stock 5.4 ahci_platform already matches
# "snps,dwc-ahci", so this is only a module package so that the driver is
# built and loaded for the board that has the port, and for no other.
# CONFIG_ATA=m follows from the package's KCONFIG and is what makes libata.ko
# exist; the sibling boards never select this package, so they get neither
# the module nor a kernel symbol.
#
define KernelPackage/rk-ahci
  SUBMENU:=Other modules
  TITLE:=Rockchip DWC AHCI SATA (rk3568 sata2)
  DEPENDS:=@TARGET_rockchip +kmod-ata-core
  KCONFIG:= \
	CONFIG_ATA \
	CONFIG_SATA_AHCI_PLATFORM
  FILES:= \
	$(LINUX_DIR)/drivers/ata/ahci_platform.ko \
	$(LINUX_DIR)/drivers/ata/libahci_platform.ko
  AUTOLOAD:=$(call AutoLoad,41,libahci libahci_platform ahci_platform)
endef

define KernelPackage/rk-ahci/description
 Platform AHCI (snps,dwc-ahci) support for the rk3568 SATA controller, used
 by the JP TV Box 3566 external SATA port.
endef

$(eval $(call KernelPackage,rk-ahci))

#
# I2S/TDM controller - JP TV Box 3566 (reserved I2S header, i2s1@fe410000).
#
# The controller driver (rockchip_i2s_tdm) is vendored by patch 339 because
# this 5.4 tree predates it.  Only the controller is packaged: there is no
# codec/machine driver until one is defined for the header, so no ALSA card
# appears yet - the DAI and the pin muxing are what this provides.
#
define KernelPackage/rk-i2s
  SUBMENU:=$(SOUND_MENU)
  TITLE:=Rockchip I2S/TDM controller (rk3568)
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core
  KCONFIG:=CONFIG_SND_SOC_ROCKCHIP_I2S_TDM
  FILES:=$(LINUX_DIR)/sound/soc/rockchip/snd-soc-rockchip-i2s-tdm.ko
  AUTOLOAD:=$(call AutoLoad,58,snd-soc-rockchip-i2s-tdm)
endef

define KernelPackage/rk-i2s/description
 Rockchip I2S/TDM CPU DAI driver (rk3568 i2s1), used by the JP TV Box 3566
 I2S header.
endef

$(eval $(call KernelPackage,rk-i2s))

#
# Front panel display (7-segment clock) - JP TV Box 3566.
#
# The stock firmware drives this small display with its own "digital_dis"
# driver over two GPIOs (gpio0 RK_PB3 clk / RK_PB4 dat).  The OpenVFD driver
# from github.com/arthur-liberman/linux_openvfd is vendored into the target's
# files/drivers/misc/openvfd and hooked in by patch 337; the userspace half is
# the "openvfd" package (upstream OpenVFDService, shows the clock).
#
define KernelPackage/openvfd
  SUBMENU:=Other modules
  TITLE:=OpenVFD front panel LED/segment display
  DEPENDS:=@TARGET_rockchip
  KCONFIG:=CONFIG_OPENVFD
  FILES:=$(LINUX_DIR)/drivers/misc/openvfd/openvfd.ko
  AUTOLOAD:=$(call AutoLoad,70,openvfd)
endef

define KernelPackage/openvfd/description
 Driver for the FD628/FD650-class 7-segment front panel display found on
 Android TV boxes; exposes /dev/openvfd to the openvfd daemon.
endef

$(eval $(call KernelPackage,openvfd))

define KernelPackage/ata-ahci-dwc
  SUBMENU:=Other modules
  TITLE:=Synopsys DWC AHCI SATA controller (RK3576)
  DEPENDS:=@TARGET_rockchip +kmod-scsi-core +kmod-ata-core
  KCONFIG:=CONFIG_AHCI_DWC
ifneq ($(wildcard $(LINUX_DIR)/drivers/ata/ahci_dwc.ko),)
  FILES:= \
	$(LINUX_DIR)/drivers/ata/ahci_dwc.ko \
	$(LINUX_DIR)/drivers/ata/libahci_platform.ko
  AUTOLOAD:=$(call AutoLoad,41,libahci libahci_platform ahci_dwc)
endif
endef

define KernelPackage/ata-ahci-dwc/description
 Synopsys DWC AHCI SATA controller used by the RK3576 mSATA slot.
 libahci/libata come from kmod-ata-core, libahci_platform is shipped here
 because no other selected package provides it.
endef

define KernelPackage/ata-ahci-dwc/install
	$(INSTALL_DIR) $(1)/etc/modules.d $(1)/etc/modules-boot.d
	echo 'libata force=1.5G,noncq' > $(1)/etc/modules.d/40-libata
	echo 'libata force=1.5G,noncq' > $(1)/etc/modules-boot.d/40-libata
endef

$(eval $(call KernelPackage,ata-ahci-dwc))

define KernelPackage/sound-soc-es8328
  SUBMENU:=Other modules
  TITLE:=ES8328/ES8388/ES8323 audio codec
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core
  KCONFIG:=CONFIG_SND_SOC_ES8328 CONFIG_SND_SOC_ES8328_I2C
  FILES:= \
	$(LINUX_DIR)/sound/soc/codecs/snd-soc-es8328.ko \
	$(LINUX_DIR)/sound/soc/codecs/snd-soc-es8328-i2c.ko
  AUTOLOAD:=$(call AutoLoad,60,snd-soc-es8328 snd-soc-es8328-i2c)
endef

define KernelPackage/sound-soc-es8328/description
 ES8328/ES8388/ES8323 I2C audio codec driver (RK3576 onboard codec).
endef

$(eval $(call KernelPackage,sound-soc-es8328))

define KernelPackage/sound-soc-simple-card
  SUBMENU:=Other modules
  TITLE:=ASoC simple-audio-card machine driver
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core
  KCONFIG:=CONFIG_SND_SOC_SIMPLE_CARD_UTILS CONFIG_SND_SIMPLE_CARD
  FILES:= \
	$(LINUX_DIR)/sound/soc/generic/snd-soc-simple-card-utils.ko \
	$(LINUX_DIR)/sound/soc/generic/snd-soc-simple-card.ko
  AUTOLOAD:=$(call AutoLoad,65,snd-soc-simple-card-utils snd-soc-simple-card)
endef

define KernelPackage/sound-soc-simple-card/description
 Generic simple-audio-card machine driver used to bind SAI + codec.
endef

$(eval $(call KernelPackage,sound-soc-simple-card))

define KernelPackage/sound-soc-rockchip-sai
  SUBMENU:=Other modules
  TITLE:=Rockchip SAI controller (RK3576)
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core
  KCONFIG:=CONFIG_SND_SOC_ROCKCHIP CONFIG_SND_SOC_ROCKCHIP_SAI
  FILES:=$(LINUX_DIR)/sound/soc/rockchip/snd-soc-rockchip-sai.ko
  AUTOLOAD:=$(call AutoLoad,65,snd-soc-rockchip-sai)
endef

define KernelPackage/sound-soc-rockchip-sai/description
 Rockchip SAI controller driver, backported from the vendor 6.12 tree
 for RK3576 (the 5.4 tree has no SAI driver of its own).
endef

$(eval $(call KernelPackage,sound-soc-rockchip-sai))

define KernelPackage/sound-soc-rockchip-multicodecs
  SUBMENU:=Other modules
  TITLE:=Rockchip multicodecs sound card (RK3576)
  DEPENDS:=@TARGET_rockchip +kmod-sound-soc-core +kmod-sound-soc-rockchip-sai
  KCONFIG:=CONFIG_SND_SOC_ROCKCHIP_MULTICODECS
  FILES:=$(LINUX_DIR)/sound/soc/rockchip/snd-soc-rockchip-multicodecs.ko
  AUTOLOAD:=$(call AutoLoad,66,snd-soc-rockchip-multicodecs)
endef

define KernelPackage/sound-soc-rockchip-multicodecs/description
 Rockchip multicodecs card for RK3576 (ES8388)
endef

$(eval $(call KernelPackage,sound-soc-rockchip-multicodecs))

define KernelPackage/crypto-rockchip-v4
  SUBMENU:=Other modules
  TITLE:=Rockchip hardware crypto engine (v3/v4, RK3576)
  DEPENDS:=@TARGET_rockchip
  KCONFIG:=CONFIG_CRYPTO_DEV_ROCKCHIP_V3
  FILES:=$(LINUX_DIR)/drivers/crypto/rockchip/rkcrypto/rk_crypto_v4.ko
  AUTOLOAD:=$(call AutoLoad,09,rk_crypto_v4)
endef

define KernelPackage/crypto-rockchip-v4/description
 Rockchip crypto v3/v4 engine (rk3576): AES/SM4/DES skcipher, SHA/MD5/SM3,
 RSA/ECC/SM2
endef

$(eval $(call KernelPackage,crypto-rockchip-v4))
