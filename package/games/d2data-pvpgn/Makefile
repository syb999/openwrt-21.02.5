include $(TOPDIR)/rules.mk

PKG_NAME:=d2data-pvpgn
PKG_VERSION:=1.14d
PKG_RELEASE:=1
PKG_LICENSE:=Proprietary
PKG_MAINTAINER:=local

include $(INCLUDE_DIR)/package.mk

define Package/d2data-pvpgn
  SECTION:=games
  CATEGORY:=Games
  TITLE:=Diablo II 1.14d MPQ data for PvPGN/D2GS
endef

define Package/d2data-pvpgn/description
  Diablo II 1.14d MPQ archives (d2data.mpq, d2exp.mpq, patch_d2.mpq)
  installed to /opt/pvpgn/d2data so they survive a firmware reflash.
endef

define Build/Compile
endef

define Package/d2data-pvpgn/install
	$(INSTALL_DIR) $(1)/opt/pvpgn/d2data
	if [ -f "$(CURDIR)/files/d2data.mpq" ]; then $(INSTALL_DATA) "$(CURDIR)/files/d2data.mpq" "$(1)/opt/pvpgn/d2data/d2data.mpq"; else echo "WARNING: d2data-pvpgn missing d2data.mpq" >&2; fi
	if [ -f "$(CURDIR)/files/d2exp.mpq" ]; then $(INSTALL_DATA) "$(CURDIR)/files/d2exp.mpq" "$(1)/opt/pvpgn/d2data/d2exp.mpq"; else echo "WARNING: d2data-pvpgn missing d2exp.mpq" >&2; fi
	if [ -f "$(CURDIR)/files/patch_d2.mpq" ]; then $(INSTALL_DATA) "$(CURDIR)/files/patch_d2.mpq" "$(1)/opt/pvpgn/d2data/patch_d2.mpq"; else echo "WARNING: d2data-pvpgn missing patch_d2.mpq" >&2; fi
endef

$(eval $(call BuildPackage,d2data-pvpgn))
