include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-rkllm
PKG_VERSION:=3.1.104
PKG_RELEASE:=1
PKG_LICENSE:=MIT
PKG_MAINTAINER:=RK3576 project

LUCI_TITLE:=LuCI app for the RKLLM NPU service
LUCI_DESCRIPTION:=Settings page for rkllm-server (service state, NPU load, driver \
 version, model file, port, context) plus a login-free page at /rkllm.htm.
LUCI_DEPENDS:=+luci-base +rkllm-runtime +zlib +jq-full +curl +python3-light +tcpdump +iwinfo +iw \
	+realesrgan-rk3576 +desub-rk3576 +sr-rk3576 +ffmpeg-rkrga +rk35xx-npu-ocr +aria2 \
	+python3-docx +python3-pptx +python3-pypdf +python3-openpyxl +python3-pillow +tts-rk3566 \
	+ffmpeg +libffmpeg-full +lame-lib +libx264 +libopus +oniguruma \
	+python3-base +python3-urllib +python3-email +python3-logging \
	+libxml2 +libxslt +libexslt

LUCI_PKGARCH:=aarch64_cortex-a53

MAKE_FLAGS += \
	CC="$(TARGET_CC)" \
	CFLAGS="$(TARGET_CFLAGS) -I. -D_FORTIFY_SOURCE=0" \
	LDFLAGS=""

include $(TOPDIR)/feeds/luci/luci.mk

define Package/luci-app-rkllm/postinst
rm -f /tmp/luci-indexcache* 2>/dev/null
rm -rf /tmp/luci-modulecache 2>/dev/null
exit 0
endef

# call BuildPackage - OpenWrt buildroot signature
