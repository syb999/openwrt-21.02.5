include $(TOPDIR)/rules.mk

PKG_NAME:=rk35xx-npu-ocr
PKG_VERSION:=2026-09-27
PKG_RELEASE:=1

PKG_LICENSE:=Apache-2.0 LGPL-2.1-or-later GPL-2.0-or-later GPL-3.0-with-GCC-exception
PKG_MAINTAINER:=RK3566 Panther X2 project

include $(INCLUDE_DIR)/package.mk

PPOCR_DEVS_rk3576 := rockchip_rk3576_test1
PPOCR_DEVS_rk356x := panther_x2 jp_tv

PPOCR_MODELS :=
ifneq ($(strip $(foreach d,$(PPOCR_DEVS_rk3576),$(if $(CONFIG_TARGET_rockchip_armv8_DEVICE_$(d)),$(d)))),)
  PPOCR_MODELS += rk3576
endif
ifneq ($(strip $(foreach d,$(PPOCR_DEVS_rk356x),$(if $(CONFIG_TARGET_rockchip_armv8_DEVICE_$(d)),$(d)))),)
  PPOCR_MODELS += rk356x
endif
ifeq ($(strip $(PPOCR_MODELS)),)
  PPOCR_MODELS := rk3576 rk356x
endif

# Keep the prebuilt payloads byte-for-byte identical to the verified working
# set: the default rstrip also strips shared objects and would rewrite the
# bundled glibc (libc.so.6, ld.so) and librknnrt.so, which is unsafe for glibc
# and needlessly changes vendored blobs.
RSTRIP:=:

define Package/rk35xx-npu-ocr
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Rockchip RK35xx (RK3566/RK3568/RK3576) NPU PP-OCR engine (bundled glibc runtime)
  URL:=https://github.com/airockchip/rknn_model_zoo
  DEPENDS:=@TARGET_rockchip +rk35xx-npu-runtime
endef

define Package/rk35xx-npu-ocr/description
  NPU (RKNPU1/RKNPU2 ABI) text-recognition engine for RK3566/RK3568 boards
  running a musl OpenWrt userland.  Ships the PP-OCRv4 detection/recognition
  models, the RKNN runtime (librknnrt.so) and the glibc runtime it needs, so a
  glibc engine can run on musl.  Supported SoCs: RK3566/RK3568 (RKNPU1)
  and RK3576 (RKNPU2).  The models are SoC-bound (a model built for one NPU
  generation fails rknn_init on the other), so the correct model set is
  selected at image-build time from the device symbol; see PPOCR_MODELS.
  Installs:
    /opt/ppocr/   engine, models, dictionary, test image
    (glibc bundle and librknnrt.so come from base-files: /opt/glibc, /usr/lib)
    /usr/bin/ppocr  wrapper (launches the engine through the glibc loader)
    /usr/bin/rk35xx-npu-ocr  alias for the wrapper
endef

# No source tarball: every payload is shipped prebuilt under ./files.
define Build/Prepare
endef

define Build/Compile
endef

define Package/rk35xx-npu-ocr/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/usr/bin/ppocr $(1)/usr/bin/ppocr
	$(LN) ppocr $(1)/usr/bin/rk35xx-npu-ocr

	# Engine tree: copy the whole directory instead of a per-file manifest, so
	# the evolving multi-mode CLI / tiling engine that also lives under
	# /opt/ppocr can simply be dropped into ./files/opt/ppocr and it gets
	# installed as-is.
	$(INSTALL_DIR) $(1)/opt/ppocr
	$(CP) ./files/opt/ppocr/. $(1)/opt/ppocr/

	$(INSTALL_DIR) $(1)/opt/ppocr/models
	$(foreach m,$(PPOCR_MODELS),$(CP) ./files/opt/ppocr/models/$(m)/. $(1)/opt/ppocr/models/;)
	rm -rf $(1)/opt/ppocr/models/rk356x $(1)/opt/ppocr/models/rk3576

	@[ -f $(1)/opt/ppocr/models/ppocrv4_det.rknn ] || \
		{ echo "ERROR: ppocrv4_det.rknn missing after model selection (PPOCR_MODELS='$(PPOCR_MODELS)')"; exit 1; }
	@[ -f $(1)/opt/ppocr/models/ppocrv4_rec.rknn ] || \
		{ echo "ERROR: ppocrv4_rec.rknn missing after model selection"; exit 1; }

	$(INSTALL_DIR) $(1)/usr/share/doc/rk35xx-npu-ocr
	$(INSTALL_DATA) ./files/usr/share/doc/rk35xx-npu-ocr/README $(1)/usr/share/doc/rk35xx-npu-ocr/README
endef

define Package/rk35xx-npu-ocr/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	# The prebuilt ELF objects must keep their execute bit after unpacking.
	chmod 0755 /opt/glibc/ld-linux-aarch64.so.1 2>/dev/null
	chmod 0755 /opt/ppocr/ppocr_demo 2>/dev/null
	chmod 0755 /usr/bin/ppocr 2>/dev/null
	echo "rk35xx-npu-ocr: installed. Run 'ppocr /opt/ppocr/test.jpg' to test."
}
exit 0
endef

$(eval $(call BuildPackage,rk35xx-npu-ocr))
