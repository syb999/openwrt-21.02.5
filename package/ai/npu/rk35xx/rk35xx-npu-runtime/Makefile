include $(TOPDIR)/rules.mk

PKG_NAME:=rk35xx-npu-runtime
PKG_VERSION:=2.3.2
PKG_RELEASE:=1

PKG_LICENSE:=Apache-2.0 LGPL-2.1-or-later GPL-2.0-or-later GPL-3.0-with-GCC-exception
PKG_MAINTAINER:=RK3576 project

include $(INCLUDE_DIR)/package.mk

RSTRIP:=:

define Package/rk35xx-npu-runtime
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=Rockchip RKNPU2 runtime (librknnrt.so + bundled glibc loader)
  URL:=https://github.com/airockchip/rknn-toolkit2
  DEPENDS:=@TARGET_rockchip @aarch64
endef

define Package/rk35xx-npu-runtime/description
  Runtime bits needed to run a glibc-built RKNN (NPU) program on a musl
  OpenWrt system: Rockchip's closed-source librknnrt.so and a minimal glibc
  bundle used as an explicit loader.  Also ships the rknn-run wrapper and the
  rknn-demo smoke-test binary.

  These used to sit in target/linux/rockchip/armv8/base-files, which meant
  every armv8 board - including the ones with no NPU at all (rk3328/rk3528) -
  carried ~12 MB of dead weight, and any package that also wanted to ship a
  glibc bundle collided with it (opkg check_data_file_clashes).  Keeping it in
  a package makes the dependency explicit and lets non-NPU boards skip it.

  Installs:
    /opt/glibc/        glibc loader + shared libraries (10 files)
    /usr/lib/librknnrt.so
    /opt/rknpu/librknnrt.so  (symlink -> /usr/lib, for the rk3566 AI packages)
    /usr/bin/rknn-run  wrapper: rknn-run <glibc npu app> [args...]
    /usr/bin/rknn-demo smoke-test binary (prints rknn_init ret / outputs)
    /usr/share/rknn/   npuiotest.rk3576.rknn (test model)
endef

define Build/Prepare
endef

define Build/Compile
endef

define Package/rk35xx-npu-runtime/install
	$(INSTALL_DIR) $(1)/opt/glibc
	$(CP) ./files/opt/glibc/. $(1)/opt/glibc/

	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) ./files/usr/lib/librknnrt.so $(1)/usr/lib/

	# 兼容软链：rk3566 那批 AI 包（sr / realesrgan / tts / desub）的脚本
	# 写的是 LD_LIBRARY_PATH=/opt/glibc:/opt/rknpu，历史上这份库确实由
	# rk356x-npu-ocr 装到 /opt/rknpu/librknnrt.so。规范位置是 /usr/lib，
	# 这里留一个软链，老脚本不用改。
	$(INSTALL_DIR) $(1)/opt/rknpu
	$(LN) /usr/lib/librknnrt.so $(1)/opt/rknpu/librknnrt.so

	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/usr/bin/rknn-run $(1)/usr/bin/rknn-run
	$(INSTALL_BIN) ./files/usr/bin/rknn-demo $(1)/usr/bin/rknn-demo

	$(INSTALL_DIR) $(1)/usr/share/rknn
	$(CP) ./files/usr/share/rknn/. $(1)/usr/share/rknn/
endef

$(eval $(call BuildPackage,rk35xx-npu-runtime))
