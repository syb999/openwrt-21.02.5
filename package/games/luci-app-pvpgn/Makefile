include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-pvpgn
PKG_VERSION:=1.0.33
PKG_RELEASE:=1
PKG_LICENSE:=GPL-2.0-or-later
PKG_MAINTAINER:=local

LUCI_TITLE:=LuCI app for PvPGN server
LUCI_DESCRIPTION:=PvPGN server settings, Battle.net account manager and \
 Diablo II closed-realm character manager
LUCI_DEPENDS:=+luci-base +luci-compat +pvpgn +d2gs-pvpgn +python3-light

include $(TOPDIR)/feeds/luci/luci.mk

define Package/luci-app-pvpgn/postinst
rm -f /tmp/luci-indexcache* 2>/dev/null
rm -rf /tmp/luci-modulecache 2>/dev/null
exit 0
endef

# call BuildPackage - OpenWrt buildroot signature
