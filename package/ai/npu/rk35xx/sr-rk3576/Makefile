include $(TOPDIR)/rules.mk

PKG_NAME:=sr-rk3576
PKG_VERSION:=1.0.0
PKG_RELEASE:=3
PKG_LICENSE:=MIT

include $(INCLUDE_DIR)/package.mk

define Package/sr-rk3576
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=NPU video upscaling for RK3576 (Real-ESRGAN animevideov3)
  DEPENDS:=@TARGET_rockchip +python3-light +python3-numpy +ffmpeg-rkrga +ffmpeg +rk35xx-npu-runtime
endef

define Package/sr-rk3576/description
 2x video upscaling with Real-ESRGAN animevideov3 on RK3576.
 Uses RK3576 RKNN models converted from the original ONNX.
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
endef

define Build/Compile
endef

define Package/sr-rk3576/install
	$(INSTALL_DIR) $(1)/opt/sr-rk3576
	$(INSTALL_BIN) ./files/sr-rk3576.py $(1)/opt/sr-rk3576/
	$(INSTALL_BIN) ./files/anime4k_rknn $(1)/opt/sr-rk3576/
	$(INSTALL_BIN) ./files/sr_infer $(1)/opt/sr-rk3576/
	$(INSTALL_DATA) ./files/av3_res.rknn $(1)/opt/sr-rk3576/
	$(INSTALL_DATA) ./files/av3_320x180.rknn $(1)/opt/sr-rk3576/
	$(INSTALL_DATA) ./files/README.md $(1)/opt/sr-rk3576/
endef

$(eval $(call BuildPackage,sr-rk3576))
