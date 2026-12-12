#
# libdav1d - fast AV1 decoder (software)
#
# Needed because FFmpeg's native "av1" decoder is hwaccel-only: on SoCs with no
# AV1 block (rk3566/rk3568/rk3528/rk3562 ...) it fails with
#   "Your platform doesn't support hardware accelerated AV1 decoding"
# so a software AV1 decoder is the only way to transcode/play those files.
# Built as a static library too, because ffmpeg-rkrga links statically.
#
# This is free software, licensed under the BSD-2-Clause license.
#

include $(TOPDIR)/rules.mk

PKG_NAME:=dav1d
PKG_VERSION:=1.4.1
PKG_RELEASE:=1

PKG_SOURCE:=dav1d-$(PKG_VERSION).tar.xz
PKG_SOURCE_URL:=https://downloads.videolan.org/pub/videolan/dav1d/$(PKG_VERSION)
PKG_HASH:=8d407dd5fe7986413c937b14e67f36aebd06e1fa5cfec679d10e548476f2d5f8

PKG_MAINTAINER:=OpenWrt project
PKG_LICENSE:=BSD-2-Clause
PKG_LICENSE_FILES:=COPYING

PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/meson.mk

MESON_ARGS += \
	-Denable_tools=false \
	-Denable_tests=false \
	-Ddefault_library=both

define Package/libdav1d
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=Fast and small AV1 decoder library
  URL:=https://code.videolan.org/videolan/dav1d
endef

define Package/libdav1d/description
 dav1d is an AV1 cross-platform decoder, focused on speed and correctness.
 Required for software AV1 decoding on SoCs without an AV1 hardware block.
endef

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include
	$(CP) $(PKG_INSTALL_DIR)/usr/include/dav1d $(1)/usr/include/
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/libdav1d.so* $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/libdav1d.a $(1)/usr/lib/
	$(INSTALL_DIR) $(1)/usr/lib/pkgconfig
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/pkgconfig/dav1d.pc $(1)/usr/lib/pkgconfig/
endef

define Package/libdav1d/install
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/libdav1d.so.* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,libdav1d))
