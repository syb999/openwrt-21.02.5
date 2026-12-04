// SPDX-License-Identifier: GPL-2.0
/*
 * devfreq compatibility layer for the RKNPU driver back-ported to this 5.4
 * kernel.
 *
 * rknpu_devfreq.c is not built here: it needs the vendor OPP/DVFS framework
 * (rockchip_opp_select, IPA, system monitor), none of which is part of this
 * port.  Its header only falls back to inline stubs when CONFIG_PM_DEVFREQ is
 * disabled, and this kernel has it enabled, so the six exported helpers are
 * provided here instead:
 *
 *   - lock/unlock: in the vendor driver these serialise voltage/rate changes
 *     against devfreq's own callbacks.  Nothing changes rate or voltage now,
 *     so they are no-ops.
 *   - init/remove: no devfreq device or OPP table is registered.
 *   - runtime suspend/resume: with no OPP table the NPU keeps the fixed rate
 *     the SoC dtsi assigns (600 MHz) and the fixed vdd_npu rail, so there is
 *     nothing to save or restore.  They succeed so that the PM core sees a
 *     clean runtime-PM transition.
 *
 * Wiring DVFS back in means porting the vendor framework and swapping this
 * file for drivers/rknpu/rknpu_devfreq.c in the Makefile.
 */

#include <linux/errno.h>
#include <linux/pm_opp.h>
#include <linux/regulator/consumer.h>

/* rknpu_devfreq.h expects struct rknpu_device to be known already. */
#include "rknpu_drv.h"
#include "rknpu_devfreq.h"

/*
 * 目标频率：800MHz —— 不是 950MHz，因为 CLK_RKNN_DSU0 只有整数分频：
 *   mux{gpll 1188M, cpll 1000M, aupll 786.432M, spll 702M} + div(1..32)
 * 可达频率 1188/1000/786.432/702/... —— 请求 950M 会被取整成 786.432M。
 * 786MHz@750mV 正是原厂 J/M 档的合法档位（800MHz 档 ≤750mV）。
 * 想真正上 950MHz 需要小数分频（厂商用专用 PLL），5.4 这份 clk 驱动没有。
 */
#ifndef RKNPU_FIXED_FREQ_HZ
#define RKNPU_FIXED_FREQ_HZ	800000000UL
#endif

void rknpu_devfreq_lock(struct rknpu_device *rknpu_dev)
{
}

void rknpu_devfreq_unlock(struct rknpu_device *rknpu_dev)
{
}

/*
 * 这个 port 没有搬厂商的 OPP/DVFS 框架（rockchip_opp_select / IPA / system
 * monitor），所以 rknpu_devfreq.c 不参与编译，devfreq 设备也没注册 —— 结果是
 * NPU 一直跑 dtsi 里 assigned-clock-rates 的 198MHz。
 *
 * 这里用 5.4 就有的标准 OPP API 做一个"固定高频"的最小实现：
 *   注册 OPP 表 → 绑定 clk_npu → 绑定 rknpu 稳压器 → set_rate 到目标频率
 *   （dev_pm_opp_set_rate 会按 OPP 表同时把 vdd_npu_s0 设到对应电压）
 * 不做动态调频（没有负载采样），但对"跑满频"足够，且不会碰厂商框架。
 */
#define RKNPU_TARGET_FREQ	RKNPU_FIXED_FREQ_HZ

static const char * const rknpu_reg_names[] = { "rknpu" };

int rknpu_devfreq_init(struct rknpu_device *rknpu_dev)
{
	struct device *dev = rknpu_dev->dev;
	unsigned long freq = RKNPU_TARGET_FREQ;
	struct opp_table *opp_tbl;
	int ret;

	/*
	 * 5.4 的顺序要求：set_regulators / set_clkname 必须在 OPP 表初始化之前，
	 * dev_pm_opp_set_clkname() 里直接 WARN_ON(!list_empty(&opp_table->opp_list))
	 * 并返回 -EBUSY —— 之前先 of_add_table 再 set_clkname，既刷 WARN 又导致
	 * 调压没生效。
	 */
	/* 注意：这两个函数返回 struct opp_table *，不是 int */
	opp_tbl = dev_pm_opp_set_regulators(dev, rknpu_reg_names, 1);
	if (IS_ERR(opp_tbl) && PTR_ERR(opp_tbl) != -ENODEV)
		LOG_DEV_ERROR(dev, "set_regulators failed: %ld\n", PTR_ERR(opp_tbl));

	opp_tbl = dev_pm_opp_set_clkname(dev, "clk_npu");
	if (IS_ERR(opp_tbl) && PTR_ERR(opp_tbl) != -ENODEV)
		LOG_DEV_ERROR(dev, "set_clkname failed: %ld\n", PTR_ERR(opp_tbl));

	ret = dev_pm_opp_of_add_table(dev);
	if (ret)
		LOG_DEV_ERROR(dev, "no opp table (%d), keep default freq\n", ret);

	ret = dev_pm_opp_set_rate(dev, freq);
	if (ret) {
		LOG_DEV_ERROR(dev, "set_rate %lu failed: %d\n", freq, ret);
		return 0;	/* 不要因此让 probe 失败，退回默认频率 */
	}

	{
		struct dev_pm_opp *opp;
		opp = dev_pm_opp_find_freq_exact(dev, freq, true);
		if (!IS_ERR(opp)) {
			LOG_DEV_INFO(dev, "npu fixed at %lu Hz, %lu uV\n",
				     freq, dev_pm_opp_get_voltage(opp));
			dev_pm_opp_put(opp);
		} else {
			LOG_DEV_INFO(dev, "npu fixed at %lu Hz\n", freq);
		}
	}
	return 0;
}

void rknpu_devfreq_remove(struct rknpu_device *rknpu_dev)
{
}

int rknpu_devfreq_runtime_suspend(struct device *dev)
{
	return 0;
}

int rknpu_devfreq_runtime_resume(struct device *dev)
{
	return 0;
}
