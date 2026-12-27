include $(TOPDIR)/rules.mk

PKG_NAME:=avi2smk
PKG_SOURCE_PROTO:=git
PKG_SOURCE_URL:=https://github.com/floriandotorg/avi2smk.git
PKG_SOURCE_VERSION:=50585c660b081f7d95a419c5e357a6c1b7ee6c0e
PKG_SOURCE_DATE:=2025-04-26
PKG_RELEASE:=2
PKG_MIRROR_HASH:=f12a1f826b0111a7fc0b5daae1c6b07ad628f88f6a3576c5569b62163cad6b97

PKG_MAINTAINER:=local
PKG_LICENSE:=MIT
PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

define Package/avi2smk
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Smacker (SMK) video encoder/decoder (avi2smk)
  DEPENDS:=+libstdcpp
  URL:=https://github.com/floriandotorg/avi2smk
endef

define Package/avi2smk/description
  avi2smk is a portable Smacker (.smk) video encoder/decoder. It converts
  uncompressed 24-bit AVI files to Smacker videos used by legacy games such
  as Diablo II Battle.net ad banners (PvPGN).
endef

define Package/avi2smk/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/avi2smk $(1)/usr/bin/avi2smk
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/smk2avi $(1)/usr/bin/smk2avi
endef

$(eval $(call BuildPackage,avi2smk))
