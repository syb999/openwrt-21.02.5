include $(TOPDIR)/rules.mk

PKG_NAME:=rkllm-runtime
PKG_VERSION:=1.3.2
PKG_RELEASE:=3

PKG_LICENSE:=Apache-2.0
PKG_MAINTAINER:=RK3576 project

include $(INCLUDE_DIR)/package.mk

RSTRIP:=:

define Package/rkllm-runtime
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=Rockchip RKLLM runtime (librkllmrt.so) - NPU large-language-model inference
  URL:=https://github.com/airockchip/rknn-llm
  DEPENDS:=@TARGET_rockchip @aarch64 +rk35xx-npu-runtime
endef

define Package/rkllm-runtime/description
  Rockchip RKLLM runtime for running .rkllm language models on the RK NPU
  (RK3588 / RK3576 / RK3562).  librkllmrt.so is a closed-source glibc build,
  so on this musl rootfs it has to be started through the glibc loader that
  rk35xx-npu-runtime already provides:

      rkllm-run rkllm-demo /path/model.rkllm "你好"

  Installs:
    /opt/rkllm/lib/librkllmrt.so     runtime library (glibc)
    /opt/rkllm/include/rkllm.h       SDK header
    /opt/rkllm/bin/rkllm-demo        smoke-test client (glibc, C)
    /usr/bin/rkllm-run               glibc-loader wrapper

  Your own RKLLM program must be built for glibc (aarch64-linux-gnu-gcc) and
  started through rkllm-run; the OpenWrt musl toolchain cannot link this .so.
  src/ in the package holds the source of rkllm-demo for reference.
endef

define Build/Prepare
endef

define Build/Compile
endef

define Package/rkllm-runtime/install
	$(INSTALL_DIR) $(1)/opt/rkllm/lib
	$(CP) ./files/opt/rkllm/lib/librkllmrt.so $(1)/opt/rkllm/lib/
	$(CP) ./files/opt/rkllm/lib/libgomp.so.1 $(1)/opt/rkllm/lib/

	$(INSTALL_DIR) $(1)/opt/rkllm/include
	$(CP) ./files/opt/rkllm/include/rkllm.h $(1)/opt/rkllm/include/

	$(INSTALL_DIR) $(1)/opt/rkllm/bin
	$(INSTALL_BIN) ./files/opt/rkllm/bin/rkllm-demo $(1)/opt/rkllm/bin/rkllm-demo
	$(INSTALL_BIN) ./files/opt/rkllm/bin/rkllm-server $(1)/opt/rkllm/bin/rkllm-server

	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/usr/bin/rkllm-run $(1)/usr/bin/rkllm-run
	$(INSTALL_BIN) ./files/usr/bin/rkllm-server $(1)/usr/bin/rkllm-server

	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/etc/init.d/rkllm $(1)/etc/init.d/rkllm
	$(INSTALL_DIR) $(1)/etc/config
	$(INSTALL_CONF) ./files/etc/config/rkllm $(1)/etc/config/rkllm
endef

define Package/rkllm-runtime/conffiles
/etc/config/rkllm
endef

$(eval $(call BuildPackage,rkllm-runtime))
