include $(TOPDIR)/rules.mk

PKG_NAME:=gitea
PKG_VERSION:=28.3.0
PKG_RELEASE:=1

include $(INCLUDE_DIR)/package.mk

define Package/$(PKG_NAME)
  TITLE:=Web administration of git repositories
  URL:=https://gitea.com/
  SECTION:=net
  CATEGORY:=Network
  SUBMENU:=Version Control Systems
  USERID:=gitea=6801:gitea=6801
  DEPENDS:=@(TARGET_amlogic||TARGET_rockchip||TARGET_sunxi_cortexa7||TARGET_brcm2708_bcm2710||TARGET_bcm27xx||TARGET_armvirt||TARGET_x86_64) +git-http +sqlite3-cli +shadow-utils +shadow-useradd +shadow-su
endef

define Package/$(PKG_NAME)/description
  Gitea: Git with a cup of tea
  git management with a web interface
endef

ifeq ($(ARCH),x86_64)
	gitea_ARCH:=linux-amd64
	PKG_HASH:=5f834e8f04986f3b9206cf14743b5a6e6996ceddc238dac6409866ebda2a0686
endif

ifeq ($(ARCH),arm)
	gitea_ARCH:=linux-arm-5
	PKG_HASH:=d5aa953729f1cde340b63491f36e7ec4a8ffb6851e08d2756bebbceb37472c0e
endif

ifeq ($(ARCH),aarch64)
	gitea_ARCH:=linux-arm64
	PKG_HASH:=24d146e8f5c986b86e5a3311e3ec349ded35202cba056952ab5b585511ace82d
endif

PKG_SOURCE_URL:=https://gh-proxy.com/https://github.com/go-gitea/gitea/releases/download/v28.3.0/ \
	https://ghproxy.net/https://github.com/go-gitea/gitea/releases/download/v28.3.0/ \
	https://dl.gitea.com/gitea/28.3.0/
PKG_SOURCE:=gitea-28.3.0-$(gitea_ARCH)

define Build/Prepare
	mv $(DL_DIR)/$(PKG_SOURCE) $(PKG_BUILD_DIR)
endef

define Build/Compile
endef

define Package/$(PKG_NAME)/install
	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/gitea.init $(1)/etc/init.d/gitea
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/$(PKG_SOURCE) $(1)/usr/bin/gitea
endef

$(eval $(call BuildPackage,$(PKG_NAME)))
