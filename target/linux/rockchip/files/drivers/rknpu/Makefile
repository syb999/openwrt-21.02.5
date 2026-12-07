# SPDX-License-Identifier: GPL-2.0
obj-$(CONFIG_ROCKCHIP_RKNPU) += rknpu.o

ccflags-y += -I$(srctree)/$(src)/include
ccflags-y += -I$(src)/include
# Temporarily disabled while the driver is being back-ported to 5.4 so that the
# full warning list is visible; re-enabled before the final build.
#ccflags-y += -Werror

rknpu-y += rknpu_drv.o
rknpu-y += rknpu_reset.o
rknpu-y += rknpu_job.o
rknpu-y += rknpu_debugger.o
# Real IOMMU path (vendor rknpu_iommu.c, ported to 5.4; only the two tiny
# 5.4 shims dev_is_dma_coherent/dma-map-ops include were adapted).
rknpu-y += rknpu_iommu.o
# rknpu_devfreq.o needs the vendor OPP/DVFS + IPA + system-monitor frameworks
# (leakage and pvtpll based voltage selection), none of which are part of this
# port yet.  The locking/suspend helpers the rest of the driver calls are
# provided by rknpu_devfreq_compat.o instead.  Without devfreq the NPU runs at
# the clock rate the CRU provides and with whatever voltage the board rail is
# set to.
#rknpu-$(CONFIG_PM_DEVFREQ) += rknpu_devfreq.o
rknpu-y += rknpu_devfreq_compat.o
rknpu-$(CONFIG_ROCKCHIP_RKNPU_SRAM) += rknpu_mm.o
rknpu-$(CONFIG_ROCKCHIP_RKNPU_FENCE) += rknpu_fence.o
rknpu-$(CONFIG_ROCKCHIP_RKNPU_DRM_GEM) += rknpu_gem.o
rknpu-$(CONFIG_ROCKCHIP_RKNPU_DMA_HEAP) += rknpu_mem.o
