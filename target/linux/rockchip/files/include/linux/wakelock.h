/* SPDX-License-Identifier: GPL-2.0 */
/*
 * 最小化的 wakelock 兼容头。
 *
 * Rockchip 的 vendor 驱动（phy-rockchip-inno-usb2.c 等）用了 Android 的
 * wakelock API。5.4 主线没有这个接口，而 wakelock 只影响"检测到 USB 事件时
 * 阻止系统休眠"，对功能没有影响。这里给一组空实现，让 vendor 驱动能原样编译。
 */
#ifndef _LINUX_WAKELOCK_H
#define _LINUX_WAKELOCK_H

#include <linux/types.h>

struct wake_lock {
	int dummy;
};

#define WAKE_LOCK_SUSPEND	0

static inline void wake_lock_init(struct wake_lock *lock, int type, const char *name) { }
static inline void wake_lock_destroy(struct wake_lock *lock) { }
static inline void wake_lock(struct wake_lock *lock) { }
static inline void wake_lock_timeout(struct wake_lock *lock, long timeout) { }
static inline void wake_unlock(struct wake_lock *lock) { }
static inline int wake_lock_active(struct wake_lock *lock) { return 0; }

#endif /* _LINUX_WAKELOCK_H */
