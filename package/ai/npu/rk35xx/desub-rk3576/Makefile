include $(TOPDIR)/rules.mk

PKG_NAME:=desub-rk3576
PKG_VERSION:=1.0.1
PKG_RELEASE:=1
PKG_LICENSE:=MIT

include $(INCLUDE_DIR)/package.mk

define Package/desub-rk3576
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=NPU subtitle removal for RK3576 (MI-GAN on RKNPU)
  DEPENDS:=@TARGET_rockchip +python3-light +python3-numpy +ffmpeg +ffmpeg-rkrga +rk35xx-npu-runtime
endef

define Package/desub-rk3576/description
 Burned-in subtitle removal running MI-GAN on the RK3576 NPU.
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
endef

define Build/Compile
endef

define Package/desub-rk3576/install
	$(INSTALL_DIR) $(1)/opt/desub-rk3576
	$(INSTALL_BIN) ./files/desub-rk3576.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/one.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/flicker.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/scan.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/bench.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/cmp_models.py $(1)/opt/desub-rk3576/
	$(INSTALL_BIN) ./files/migan_rknn $(1)/opt/desub-rk3576/
	$(INSTALL_DATA) ./files/migan_noclip.rknn $(1)/opt/desub-rk3576/
	$(INSTALL_DATA) ./files/README.md $(1)/opt/desub-rk3576/
endef

$(eval $(call BuildPackage,desub-rk3576))
