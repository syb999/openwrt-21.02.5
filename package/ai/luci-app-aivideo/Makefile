include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-aivideo
PKG_VERSION:=0.11.2
PKG_RELEASE:=1
PKG_LICENSE:=MIT
PKG_MAINTAINER:=local

# Keep this file ASCII-only: some toolchains/locales choke on UTF-8 here.
# Chinese UI strings live in Lua (controller/view) and in the page/CGI.
LUCI_TITLE:=LuCI AI video generation (rkllm storyboard + Jimeng text/image to video)
LUCI_DESCRIPTION:=Local LLM expands one idea into a shot list, then the router itself calls Jimeng to render video. Playback and download stay on the device. No credential is shipped in this package.
LUCI_DEPENDS:=+luci-base +jq-full +curl +python3-light
LUCI_PKGARCH:=aarch64_cortex-a53

include $(TOPDIR)/feeds/luci/luci.mk

define Package/luci-app-aivideo/postinst
rm -f /tmp/luci-indexcache* 2>/dev/null
rm -rf /tmp/luci-modulecache 2>/dev/null
mkdir -p /www/aivideo_out /www/aivideo_refs 2>/dev/null
chmod 755 /www/aivideo_out /www/aivideo_refs 2>/dev/null
mkdir -p /etc/aivideo 2>/dev/null
chmod 700 /etc/aivideo 2>/dev/null
[ -x /etc/init.d/aivideo ] && { /etc/init.d/aivideo enable; /etc/init.d/aivideo restart; } 2>/dev/null
exit 0
endef

define Package/luci-app-aivideo/conffiles
/etc/config/aivideo
endef

# NOTE on timeout(1):
#   coreutils-timeout lives inside the coreutils package and Depends: coreutils,
#   so a hard "+coreutils-timeout" would drag the whole coreutils (busybox
#   replacements) onto the router. The CGI instead probes for timeout at runtime
#   and falls back to plain calls. To get hard timeouts, enable in menuconfig:
#   Utilities -> coreutils -> coreutils-timeout (parent first), then reinstall
#   this app (no rebuild needed).

# call BuildPackage - OpenWrt buildroot signature
