include $(TOPDIR)/rules.mk

# llama.cpp —— llama-server / llama-cli / llama-bench，编译进固件
#
# 源码：官方 tag v1.0.0（github archive，PKG_HASH 固定）
#
# 为什么需要 3 个补丁（patches/）：
#   OpenWrt 21.02 的工具链是 GCC 8.4，llama.cpp 1.0.0 是按 GCC 9+ 写的：
#   001  在 -mcpu=cortex-a55+dotprod 模式下 arm_neon.h 没有 vld1q_u8_x4 /
#        vld1q_s8_x4 / vld1_s8_x4（GCC 9 才有），且 repack.cpp 用的是裸名字，
#        所以连别名一起补
#   002  server-context.cpp 用 std::setw 但没 include <iomanip>
#   003  GCC 8 不支持 `new field_num(...)` 的类模板实参推导（CTAD），
#        用 make_field_num<T>() 工厂替换 48 处调用
#
# 性能：目标 SoC（RK3566）是 4×Cortex-A55，支持 ARMv8.2 dotprod。
#   不加 -mcpu 的话不生成 SDOT，Q4_K 反量化点积退化成标量循环，
#   实测 pp512 从 4.5 t/s 掉到 0.9 t/s。注意：这个包因此不能在真 A53
#   板子（RK3399 等）上跑，会 SIGILL。
PKG_NAME:=llama.cpp
PKG_VERSION:=1.0.0
PKG_RELEASE:=3
PKG_SOURCE:=llama.cpp-v$(PKG_VERSION).tar.gz
PKG_SOURCE_URL:=https://github.com/ggml-org/llama.cpp/archive/refs/tags/v$(PKG_VERSION).tar.gz
PKG_HASH:=3f5f750e36326aea4d65c7623e7d597a33e395d65f4d76e5e0532171f252532b
PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_NAME)-$(PKG_VERSION)
PKG_LICENSE:=MIT
PKG_LICENSE_FILES:=LICENSE
PKG_BUILD_PARALLEL:=1

# 本树的 rstrip.sh 用宿主 strip 处理 aarch64 二进制，会把 ELF 段表抹掉
# （生成物 0 个段、无法执行）。这个包不让构建系统 strip。
RSTRIP:=:

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

# -mcpu 同时给指令集（SDOT）和 A55 调度模型；-O3 对齐手工构建验证过的版本
TARGET_CFLAGS   += -O3 -mcpu=cortex-a55+dotprod
TARGET_CXXFLAGS += -O3 -mcpu=cortex-a55+dotprod

define Package/llama.cpp
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=llama.cpp tools (server / cli / bench)
  DEPENDS:=+libstdcpp +libpthread
endef

define Package/llama.cpp/description
  llama.cpp built with the OpenWrt toolchain (musl/aarch64), installed to
  /opt/llama/. Flash-safe: the binaries ship inside the firmware image.
endef

CMAKE_OPTIONS += \
	-DCMAKE_CXX_STANDARD_LIBRARIES="-lstdc++fs" \
	-DLLAMA_BUILD_SERVER=ON \
	-DLLAMA_BUILD_TOOLS=ON \
	-DLLAMA_BUILD_TESTS=OFF \
	-DLLAMA_BUILD_EXAMPLES=OFF \
	-DLLAMA_BUILD_HTML=OFF \
	-DLLAMA_CURL=OFF \
	-DGGML_NATIVE=OFF \
	-DGGML_OPENMP=OFF \
	-DGGML_BACKEND_DL=OFF \
	-DGGML_CCACHE=OFF \
	-DBUILD_SHARED_LIBS=OFF

define Package/llama.cpp/install
	$(INSTALL_DIR) $(1)/opt/llama
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/bin/llama-server $(1)/opt/llama/llama-server
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/bin/llama-cli    $(1)/opt/llama/llama-cli
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/bin/llama-bench  $(1)/opt/llama/llama-bench
endef

$(eval $(call BuildPackage,llama.cpp))
