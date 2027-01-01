include $(TOPDIR)/rules.mk

PKG_NAME:=d2gs-pvpgn
PKG_VERSION:=1.0.0
PKG_RELEASE:=23
PKG_LICENSE:=GPL-2.0-or-later
PKG_MAINTAINER:=local

include $(INCLUDE_DIR)/package.mk

define Package/d2gs-pvpgn
  SECTION:=games
  CATEGORY:=Games
  TITLE:=Native Diablo II game server for PvPGN (Redivivus)
  DEPENDS:=+pvpgn +d2data-pvpgn
  URL:=https://github.com/jaenster/redivivus
endef

define Package/d2gs-pvpgn/description
  Native aarch64 musl Diablo II 1.14d game server (D2GS replacement)
  connected to PvPGN d2cs/d2dbs.  Pure C host around the Redivivus
  game-server library; no Wine, Box64 or Docker required.
endef

define Package/d2gs-pvpgn/conffiles
/etc/config/d2gs-pvpgn
endef

# Full vendored Redivivus source (commit 8034b5ffd37b12c6913d411106a3732ff0a914fb)
# is built in-tree with the OpenWrt aarch64 toolchain; no prebuilt binary is shipped.
define Build/Prepare
	rm -rf $(PKG_BUILD_DIR)
	mkdir -p $(PKG_BUILD_DIR)
	tar -xJf $(CURDIR)/src/redivivus-src.tar.xz --strip-components=1 -C $(PKG_BUILD_DIR)
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/001-cmake-3.21-compat.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/002-musl-execinfo.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/003-max-pool-systems.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/004-enhanced-event-room.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/005-debug-commands.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/006-max-games-64.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/006-warp-select.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/007-world-players.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/008-resurrect-heal.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/010-bot-buy.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/011-corpse-level.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/012-bot-states-pets.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/014-bot-setup.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/015-drlg-guard.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/016-vis-guard.patch
	patch -d $(PKG_BUILD_DIR) -p1 < $(CURDIR)/patches/017-drlg-link-order.patch
endef

define Build/Configure
	mkdir -p $(PKG_BUILD_DIR)/build
	cd $(PKG_BUILD_DIR)/build && \
	$(STAGING_DIR_HOST)/bin/cmake -G Ninja \
		-DCMAKE_SYSTEM_NAME=Linux \
		-DCMAKE_SYSTEM_VERSION=1 \
		-DCMAKE_SYSTEM_PROCESSOR=aarch64 \
		-DCMAKE_C_COMPILER=$(TARGET_CC) \
		-DCMAKE_CXX_COMPILER=$(TARGET_CXX) \
		-DCMAKE_ASM_COMPILER=$(TARGET_CC) \
		-DCMAKE_AR=$(TARGET_AR) \
		-DCMAKE_RANLIB=$(TARGET_RANLIB) \
		-DCMAKE_STRIP=$(TARGET_STRIP) \
		-DCMAKE_FIND_ROOT_PATH="$(STAGING_DIR)/usr;$(TOOLCHAIN_DIR)" \
		-DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER \
		-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY \
		-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY \
		-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY \
		-DREDIVIVUS_SERVER=ON \
		-DREDIVIVUS_OPENGL=OFF \
		-DREDIVIVUS_CHECKED=OFF \
		-DD2_LINUX_MODERN=ON \
		-DREDIVIVUS_FFMPEG_INCLUDE=$(STAGING_DIR)/usr/include \
		..
endef

define Build/Compile
	+$(STAGING_DIR_HOST)/bin/ninja -C $(PKG_BUILD_DIR)/build redivivus_server_static
	$(TARGET_CC) -O2 -std=gnu11 -pthread \
		-I$(PKG_BUILD_DIR)/Redivivus/Server/include \
		-c $(CURDIR)/src/d2gs_pvpgn.c \
		-o $(PKG_BUILD_DIR)/d2gs_pvpgn.o
	$(TARGET_CXX) -no-pie -o $(PKG_BUILD_DIR)/d2gs-pvpgn \
		$(PKG_BUILD_DIR)/d2gs_pvpgn.o \
		$(PKG_BUILD_DIR)/build/libredivivus_server.a \
		-pthread -lm -ldl
	$(TARGET_CROSS)strip --strip-all $(PKG_BUILD_DIR)/d2gs-pvpgn
endef

define Package/d2gs-pvpgn/install
	$(INSTALL_DIR) $(1)/usr/sbin $(1)/etc/init.d $(1)/etc/config
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/d2gs-pvpgn $(1)/usr/sbin/d2gs-pvpgn
	$(INSTALL_BIN) $(CURDIR)/files/d2gs-pvpgn.init $(1)/etc/init.d/d2gs-pvpgn
	$(INSTALL_CONF) $(CURDIR)/files/d2gs-pvpgn.config $(1)/etc/config/d2gs-pvpgn
	$(INSTALL_DIR) $(1)/usr/share/d2gs-pvpgn
	$(INSTALL_DATA) $(CURDIR)/src/d2gs_pvpgn.c $(1)/usr/share/d2gs-pvpgn/d2gs_pvpgn.c
	$(INSTALL_DATA) $(CURDIR)/README.md $(1)/usr/share/d2gs-pvpgn/README.md
endef

define Package/d2gs-pvpgn/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	/etc/init.d/d2gs-pvpgn enable >/dev/null 2>&1
	# Start only when the PvPGN server is actually running; otherwise a
	# stopped server would be followed by an orphan D2GS reconnect loop.
	pidof bnetd >/dev/null 2>&1 && /etc/init.d/d2gs-pvpgn restart >/dev/null 2>&1
}
exit 0
endef

$(eval $(call BuildPackage,d2gs-pvpgn))
