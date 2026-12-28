include $(TOPDIR)/rules.mk

PKG_NAME:=pvpgn
PKG_VERSION:=1.99.8.0.1
PKG_RELEASE:=61
PKG_LICENSE:=GPL-2.0-or-later
PKG_MAINTAINER:=local

PKG_SOURCE_PROTO:=git
PKG_SOURCE_URL:=https://github.com/pvpgn/pvpgn-server.git
PKG_SOURCE_VERSION:=2d6ff18d61bf60f716255bd1d075f3be22dee7bf
PKG_SOURCE_DATE:=2026-12-07
PKG_MIRROR_HASH:=skip

PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

define Package/pvpgn
  SECTION:=games
  CATEGORY:=Games
  TITLE:=PvPGN Battle.net / Westwood Online server
  DEPENDS:=+libcurl +zlib +libstdcpp +libiconv-full +python3-light +avi2smk +ffmpeg
  URL:=https://github.com/pvpgn/pvpgn-server
endef

define Package/pvpgn/description
  PvPGN-PRO is a free open source cross-platform server for Battle.net
  (Warcraft II/III, StarCraft, Diablo, Diablo II) and Westwood Online
  game clients. Includes bnetd, d2cs, d2dbs and the bnpass password tool.
endef

define Package/pvpgn/conffiles
/etc/config/pvpgn
/etc/pvpgn/bnetd.conf
/etc/pvpgn/d2cs.conf
/etc/pvpgn/d2dbs.conf
/etc/pvpgn/realm.conf
/etc/pvpgn/address_translation.conf
endef

CMAKE_OPTIONS += \
	-DWITH_BNETD=ON \
	-DWITH_D2CS=ON \
	-DWITH_D2DBS=ON \
	-DWITH_LUA=OFF \
	-DWITH_MYSQL=OFF \
	-DWITH_PGSQL=OFF \
	-DWITH_ODBC=OFF \
	-DWITH_SQLITE3=OFF

TARGET_CXXFLAGS += -I$(STAGING_DIR)/usr/lib/libiconv-full/include
TARGET_LDFLAGS += -Wl,-rpath-link=$(STAGING_DIR)/usr/lib -L$(STAGING_DIR)/usr/lib/libiconv-full/lib -Wl,--no-as-needed -liconv -Wl,--as-needed

define Package/pvpgn/install
	$(INSTALL_DIR) $(1)/usr/sbin $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_INSTALL_DIR)/usr/sbin/bnetd $(1)/usr/sbin/bnetd
	$(INSTALL_BIN) $(PKG_INSTALL_DIR)/usr/sbin/d2cs $(1)/usr/sbin/d2cs
	$(INSTALL_BIN) $(PKG_INSTALL_DIR)/usr/sbin/d2dbs $(1)/usr/sbin/d2dbs
	$(INSTALL_BIN) $(PKG_INSTALL_DIR)/usr/bin/bnpass $(1)/usr/bin/bnpass
	$(INSTALL_DIR) $(1)/etc/pvpgn $(1)/opt/pvpgn
	$(CP) $(PKG_INSTALL_DIR)/usr/etc/pvpgn/. $(1)/etc/pvpgn/
	$(CP) $(PKG_INSTALL_DIR)/usr/var/pvpgn/. $(1)/opt/pvpgn/
	find $(1)/etc/pvpgn $(1)/opt/pvpgn -type d -name CMakeFiles -prune -exec rm -rf {} +
	find $(1)/etc/pvpgn $(1)/opt/pvpgn -name 'cmake_install.cmake' -delete
	find $(1)/etc/pvpgn -type f -exec sed -i \
		-e 's#/usr/var/pvpgn#/opt/pvpgn#g' \
		-e 's#/usr/etc/pvpgn#/etc/pvpgn#g' \
		-e 's#//etc/pvpgn#/etc/pvpgn#g' {} +
	sed -i \
		-e 's#^track = 60#track = 0#' \
		-e 's#^loglevels = fatal,error,warn,info,debug,trace#loglevels = fatal,error,warn,info#' \
		-e 's|^#servername = "PvPGN Realm"|servername = "PvPGN Realm"|' \
		$(1)/etc/pvpgn/bnetd.conf
	$(INSTALL_DIR) $(1)/etc/init.d $(1)/etc/config
	$(INSTALL_BIN) ./files/pvpgn.init $(1)/etc/init.d/pvpgn
	$(INSTALL_CONF) ./files/pvpgn.config $(1)/etc/config/pvpgn
	$(INSTALL_DIR) $(1)/usr/libexec/pvpgn
	$(INSTALL_BIN) ./files/pvpgn-admin.py $(1)/usr/libexec/pvpgn/pvpgn-admin.py
	$(INSTALL_DATA) ./files/d2items.py $(1)/usr/libexec/pvpgn/d2items.py
	$(INSTALL_BIN) ./files/d2-chat-patch.py $(1)/usr/libexec/pvpgn/d2-chat-patch.py
	$(INSTALL_DATA) ./files/d2-gateway.py $(1)/usr/libexec/pvpgn/d2-gateway.py
	$(INSTALL_BIN) ./files/d2-headless-test.py $(1)/usr/libexec/pvpgn/d2-headless-test.py
	$(INSTALL_BIN) ./files/d2-headless-test.py $(1)/usr/bin/d2-headless-test
	$(INSTALL_DIR) $(1)/lib/upgrade/keep.d
	$(INSTALL_DATA) ./files/pvpgn.keep $(1)/lib/upgrade/keep.d/pvpgn
endef

define Package/pvpgn/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	/etc/init.d/pvpgn enable >/dev/null 2>&1
	# Avoid an extra restart here when the service is already running;
	# default_postinst handles the normal start afterwards.
	pidof bnetd >/dev/null 2>&1 && /etc/init.d/pvpgn restart >/dev/null 2>&1
}
exit 0
endef

$(eval $(call BuildPackage,pvpgn))