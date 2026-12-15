include $(TOPDIR)/rules.mk

PKG_NAME:=realesrgan-rk3576
PKG_VERSION:=1.0.0
PKG_RELEASE:=2
PKG_ARCH:=aarch64_cortex-a53
PKG_LICENSE:=BSD-3-Clause

include $(INCLUDE_DIR)/package.mk

define Package/realesrgan-rk3576
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Real-ESRGAN image upscale/restore (RK3576 NPU)
  DEPENDS:=@TARGET_rockchip +rk35xx-npu-runtime
  PKGARCH:=$(PKG_ARCH)
endef

define Package/realesrgan-rk3576/description
  Real-ESRGAN general-x4v3 (RK3576 RKNN, fp16)
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
endef

define Build/Compile
endef

define Package/realesrgan-rk3576/install
	$(INSTALL_DIR) $(1)/opt/realesrgan-rk3576/models
	$(INSTALL_DIR) $(1)/opt/realesrgan-rk3576
	tar xzf ./files/sr_img.tgz -C $(1)/opt/realesrgan-rk3576/
	chmod 755 $(1)/opt/realesrgan-rk3576/sr_img
	$(INSTALL_DATA) ./files/models/*.rknn $(1)/opt/realesrgan-rk3576/models/
	$(INSTALL_BIN) ./files/demoire.py $(1)/opt/realesrgan-rk3576/demoire.py
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/imgup-rk3576 $(1)/usr/bin/imgup-rk3576
endef

define Package/realesrgan-rk3576/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] && exit 0
# 同 rk3566：固件镜像构建时 postinst 不执行，sr_img 必须在 install 阶段就装好
if [ -f /opt/realesrgan-rk3576/sr_img.tgz ]; then
	(cd /opt/realesrgan-rk3576 && tar xzf sr_img.tgz && rm -f sr_img.tgz)
fi
chmod +x /opt/realesrgan-rk3576/sr_img /usr/bin/imgup-rk3576 2>/dev/null
exit 0
endef

$(eval $(call BuildPackage,realesrgan-rk3576))
