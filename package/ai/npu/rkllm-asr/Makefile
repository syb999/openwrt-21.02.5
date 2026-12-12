include $(TOPDIR)/rules.mk

PKG_NAME:=rkllm-asr
PKG_VERSION:=0.1.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT
PKG_MAINTAINER:=RK3576 project

include $(INCLUDE_DIR)/package.mk

define Package/rkllm-asr
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Sherpa-ONNX ASR runtime for luci-app-rkllm (aarch64)
  URL:=https://github.com/k2-fsa/sherpa-onnx
  DEPENDS:=@TARGET_rockchip @aarch64 +tts-rk3566 +rk35xx-npu-runtime
endef

define Package/rkllm-asr/description
  Offline speech recognition runtime used by luci-app-rkllm's voice plugin.

  Installs /opt/rkllm/asr/asr_sherpa (glibc aarch64) and links /opt/rkllm/asr/lib
  to the sherpa-onnx shared libraries already provided by tts-rk3566.
  Recognition models are NOT bundled; download one from the web UI
  (voice → 语音识别模型), it lands in /opt/rkllm/asr/models/<name>/.
endef

define Build/Prepare
endef
define Build/Compile
endef

define Package/rkllm-asr/install
	$(INSTALL_DIR) $(1)/opt/rkllm/asr
	$(INSTALL_BIN) ./files/asr_sherpa $(1)/opt/rkllm/asr/asr_sherpa
	$(LN) /opt/tts-rk3566/lib $(1)/opt/rkllm/asr/lib
endef

$(eval $(call BuildPackage,rkllm-asr))
