#!/usr/bin/env python3
"""eMMC 启动用的 boot 镜像（Android 格式）：内核 + 无 ramdisk + root=/dev/mmcblk1p15

与 build_bootimg_owrt.py 的差别：
  · ramdisk_size = 0（根文件系统在 eMMC 的 userdata 分区，第 15 分区）
  · DT 里不能有 linux,initrd-start/end（否则内核会去解压不存在的 initramfs）
  · cmdline 带 root= / rootfstype=

输出：out/boot-emmc.img（未签名），后续由 sign_boot.py 补 SHA1 + AVB
"""
import os, shutil, struct, subprocess, sys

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
           "cma=512M" % (ROOT, ROOTFS_TYPE))


def pad(b, page=PAGE):
    return b + b"\0" * ((-len(b)) % page)


def fdt_del_props(dtb_path, node_path, props):
    """从 DTB 的指定节点里删属性。

    优先用 fdtput（device-tree-compiler 包）；没有就用纯 Python 把该属性的
    FDT_PROP 令牌改成 FDT_NOP —— 令牌仍占原字节，只是被 dtc/内核忽略，
    所以不需要重排整个 blob。
    """
    fdtput = shutil.which("fdtput")
    if fdtput:
        for p in props:
            subprocess.run([fdtput, "-d", dtb_path, node_path, p], check=False)
        return "fdtput"

    FDT_MAGIC, BEGIN_NODE, END_NODE, PROP, NOP = 0xd00dfeed, 1, 2, 3, 4
    buf = bytearray(open(dtb_path, "rb").read())
    hdr = struct.unpack_from(">10I", buf, 0)
    if hdr[0] != FDT_MAGIC:
        raise RuntimeError("not an FDT blob: %s" % dtb_path)
    off_struct = hdr[2]
    strings_off = hdr[3]

    def cstr(off):
        end = buf.index(b"\0", off)
        return buf[off:end].decode("ascii", "replace")

    pos = off_struct
    stack = []
    removed = []
    while True:
        tok = struct.unpack_from(">I", buf, pos)[0]
        if tok == BEGIN_NODE:
            name = cstr(pos + 4)
            stack.append(name)
            pos += 4 + ((len(name) + 1 + 3) & ~3)
        elif tok == END_NODE:
            stack.pop()
            pos += 4
        elif tok == PROP:
            plen, nameoff = struct.unpack_from(">II", buf, pos + 4)
            pname = cstr(strings_off + nameoff)
            path = "/" + "/".join(n for n in stack if n)
            rec_len = 12 + ((plen + 3) & ~3)   # token + len + nameoff + data(对齐)
            if path == node_path and pname in props:
                # 只把 token 换成 NOP 不够：len/nameoff/data 会被当成新令牌。
                # 把整条属性的每个 4 字节字都写成 NOP，长度不变、解析器直接跳过。
                for off in range(0, rec_len, 4):
                    struct.pack_into(">I", buf, pos + off, NOP)
                removed.append(pname)
            pos += rec_len
        elif tok == NOP:
            pos += 4
        elif tok == 9:  # FDT_END
            break
        else:
            raise RuntimeError("bad FDT token 0x%x" % tok)
    if removed:
        open(dtb_path, "wb").write(buf)
    return "python(nop) removed=%s" % ",".join(removed)


def main():
    # 1) 复制 dtb 并去掉 initrd 属性
    subprocess.run(["cp", "-f", DTB, DTB_EMMC], check=True)
    how = fdt_del_props(DTB_EMMC, "/chosen",
                        ("linux,initrd-start", "linux,initrd-end"))
    print("dtb: initrd 属性处理方式 -> %s" % how)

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
