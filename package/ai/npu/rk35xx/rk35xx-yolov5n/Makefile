include $(TOPDIR)/rules.mk

PKG_NAME:=rk35xx-yolov5n
PKG_VERSION:=2026-09-27
PKG_RELEASE:=1

PKG_LICENSE:=Apache-2.0
PKG_MAINTAINER:=RK3566 Panther X2 project

include $(INCLUDE_DIR)/package.mk

YOLO_DEVS_rk3576 := rockchip_rk3576_test1
YOLO_DEVS_rk356x := panther_x2 jp_tv

YOLO_MODELS :=
ifneq ($(strip $(foreach d,$(YOLO_DEVS_rk3576),$(if $(CONFIG_TARGET_rockchip_armv8_DEVICE_$(d)),$(d)))),)
  YOLO_MODELS += rk3576
endif
ifneq ($(strip $(foreach d,$(YOLO_DEVS_rk356x),$(if $(CONFIG_TARGET_rockchip_armv8_DEVICE_$(d)),$(d)))),)
  YOLO_MODELS += rk356x
endif
ifeq ($(strip $(YOLO_MODELS)),)
  YOLO_MODELS := rk3576 rk356x
endif

# Package-only build: every payload is a prebuilt aarch64 blob shipped under
# ./files.  Disable rstrip so the vendored ELF demo is installed byte-for-byte
# identical to the verified working copy (stripping is pointless here and would
# rewrite the blob).
RSTRIP:=:

define Package/rk35xx-yolov5n
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Rockchip RK356x (RK3566/RK3568) NPU YOLOv5n object-detection demo
  URL:=https://github.com/airockchip/rknn_model_zoo
  DEPENDS:=@TARGET_rockchip +rk35xx-npu-runtime
endef

define Package/rk35xx-yolov5n/description
  YOLOv5n (INT8) object-detection demo for RK3566/RK3568 (RKNPU1) and RK3576 (RKNPU2) boards
  running a musl OpenWrt userland.  Ships the prepared demo binary, the
  yolov5n_rk3566_i8.rknn model, the COCO label list and a sample image.
  It reuses the glibc runtime (/opt/glibc) and the RKNPU runtime
  (/opt/glibc + /usr/lib/librknnrt.so) provided by rk35xx-npu-runtime, so no duplicate 20 MB+ payloads
  are shipped.  The .rknn model is SoC-bound (RKNPU1 vs RKNPU2), so the
  right set is chosen at image-build time from the device symbol; see
  YOLO_MODELS.
  Installs:
    /opt/yolov5/    demo, model, labels, runner script
    /usr/bin/yolov5n  wrapper (launches the demo through the glibc loader)
endef

# ---------------------------------------------------------------------------
# Shipped models (files/opt/yolov5/model/)
#
#   yolov5n_rk3566_i8_cal200.rknn   DEFAULT.  INT8 quantised with an enlarged
#                                   ~180-image COCO calibration set.  On the
#                                   car-dense reference image it finds 21
#                                   objects vs 19 for the older model, with
#                                   consistently higher confidence, at the
#                                   same inference cost (~26 FPS).  The runner
#                                   script and /usr/bin/yolov5n point here.
#
#   yolov5n_rk3566_i8.rknn          KEPT FOR REFERENCE ONLY.  The original
#                                   model calibrated on the stock 20-image
#                                   subset.  It is still installed so the
#                                   previous behaviour can be reproduced by
#                                   pointing the runner at it explicitly, but
#                                   nothing selects it by default.
#
# Keep both: the extra 3 MB is cheap and having the old weights around makes
# A/B comparisons and regression checks repeatable without a re-conversion.
# ---------------------------------------------------------------------------

# No source tarball: every payload is shipped prebuilt under ./files.
define Build/Prepare
endef

define Build/Compile
endef

define Package/rk35xx-yolov5n/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/usr/bin/yolov5n $(1)/usr/bin/yolov5n

	# Engine tree: copy the whole directory as-is so anything dropped into
	# ./files/opt/yolov5 gets installed verbatim.
	$(INSTALL_DIR) $(1)/opt/yolov5
	$(CP) ./files/opt/yolov5/. $(1)/opt/yolov5/

	$(INSTALL_DIR) $(1)/opt/yolov5/model
	$(foreach m,$(YOLO_MODELS),$(CP) ./files/opt/yolov5/model/$(m)/. $(1)/opt/yolov5/model/;)
	rm -rf $(1)/opt/yolov5/model/rk356x $(1)/opt/yolov5/model/rk3576

	@[ -f $(1)/opt/yolov5/model/yolov5n_i8.rknn ] || \
		{ echo "ERROR: yolov5n_i8.rknn missing after model selection (YOLO_MODELS='$(YOLO_MODELS)')"; exit 1; }

	$(INSTALL_DIR) $(1)/usr/share/doc/rk35xx-yolov5n
	$(INSTALL_DATA) ./files/usr/share/doc/rk35xx-yolov5n/README $(1)/usr/share/doc/rk35xx-yolov5n/README
endef

define Package/rk35xx-yolov5n/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	# The prebuilt ELF objects must keep their execute bit after unpacking.
	chmod 0755 /opt/yolov5/rknn_yolov5_demo 2>/dev/null
	chmod 0755 /opt/yolov5/run_yolov5n.sh 2>/dev/null
	chmod 0755 /usr/bin/yolov5n 2>/dev/null
	echo "rk35xx-yolov5n: installed. Run 'yolov5n /opt/yolov5/model/bus.jpg' to test."
}
exit 0
endef

$(eval $(call BuildPackage,rk35xx-yolov5n))
