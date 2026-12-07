#!/usr/bin/env python3
"""eMMC 启动用的 boot 镜像（Android 格式）：内核 + 无 ramdisk + root=/dev/mmcblk1p15

与 build_bootimg_owrt.py 的差别：
  · ramdisk_size = 0（根文件系统在 eMMC 的 userdata 分区，第 15 分区）
  · DT 里不能有 linux,initrd-start/end（否则内核会去解压不存在的 initramfs）
  · cmdline 带 root= / rootfstype=

输出：out/boot-emmc.img（未签名），后续由 sign_boot.py 补 SHA1 + AVB
"""
import os, struct, subprocess, sys

OUT = os.environ.get("RK_OUT", "/tmp/rk3576-img")
PAGE = 2048
KERNEL = os.path.join(OUT, "Image")
DTB = os.path.join(OUT, "rk3576-test1-v10-bringup.dtb")
RESC = os.path.join(OUT, "resource-emmc.bin")
BOOTIMG = os.path.join(OUT, "boot-emmc.img")
DTB_EMMC = os.path.join(OUT, "dtb-emmc.dtb")

KERNEL_ADDR = 0x50080000
TAGS_ADDR = 0x52000000
ROOT = os.environ.get("RK_ROOT", "PARTLABEL=userdata")   # 不能写死 mmcblkN：PMIC/控制器改成模块后 probe 顺序会变（实测 eMMC mmc2→mmc1）
import os
ROOTFS_TYPE = os.environ.get("ROOTFS_TYPE", "ext4")   # ext4 | squashfs
CMDLINE = ("console=ttyS0,1500000 earlycon=uart8250,mmio32,0x2ad40000 "
           "root=%s rootfstype=%s rw rootwait ignore_loglevel "
           "usbcore.autosuspend=-1 libata.force=1.5G "
           "cma=512M rk_video_cma=256M" % (ROOT, ROOTFS_TYPE))


def pad(b, page=PAGE):
    return b + b"\0" * ((-len(b)) % page)


def main():
    # 1) 复制 dtb 并去掉 initrd 属性
    subprocess.run(["cp", "-f", DTB, DTB_EMMC], check=True)
    for prop in ("linux,initrd-start", "linux,initrd-end"):
        subprocess.run(["fdtput", "-d", DTB_EMMC, "/chosen", prop],
                       check=False)

    # 2) 用这个 dtb 生成 resource
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import build_itb
    build_itb.build_resc(DTB_EMMC, RESC)

    kernel = open(KERNEL, "rb").read()
    resc = open(RESC, "rb").read()
    kpad = pad(kernel)

    hdr = bytearray(PAGE)
    struct.pack_into("<8s", hdr, 0, b"ANDROID!")
    struct.pack_into("<10I", hdr, 8,
                     len(kernel), KERNEL_ADDR,
                     0, 0,                      # ramdisk: 没有
                     0, TAGS_ADDR,
                     TAGS_ADDR, PAGE,
                     0, 0)                      # header_version = 0
    struct.pack_into("<16s", hdr, 8 + 40, b"rk3576-owrt-emmc")
    struct.pack_into("<512s", hdr, 8 + 56, CMDLINE.encode())

    img = bytes(hdr) + kpad + resc
    open(BOOTIMG, "wb").write(img)
    print("boot-emmc.img %d bytes (kernel %d, 无 ramdisk, resource %d)"
          % (len(img), len(kernel), len(resc)))
    print("cmdline: %s" % CMDLINE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
