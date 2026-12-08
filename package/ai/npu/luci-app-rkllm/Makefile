include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-rkllm
PKG_VERSION:=1.1.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT
PKG_MAINTAINER:=RK3576 project

LUCI_TITLE:=LuCI app for the RKLLM NPU service
LUCI_DESCRIPTION:=Settings page for rkllm-server (service state, NPU load, driver \
 version, model file, port, context) plus a login-free page at /rkllm.htm.
LUCI_DEPENDS:=+luci-base +rkllm-runtime

LUCI_PKGARCH:=all

include $(TOPDIR)/feeds/luci/luci.mk

define Package/luci-app-rkllm/postinst
rm -f /tmp/luci-indexcache* 2>/dev/null
rm -rf /tmp/luci-modulecache 2>/dev/null
exit 0
endef

# call BuildPackage - OpenWrt buildroot signature
