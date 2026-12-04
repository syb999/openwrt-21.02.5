#!/usr/bin/env python3
"""Build linux.itb the way this vendor U-Boot expects it.

board_do_bootm() calls bootm_image_populate_dtb() before booting a FIT, and
that only knows how to get the dtb out of a Rockchip *resource image*: it
looks for /images/resource and parses it with resource_setup_ram_list().

Resource image layout (arch/arm/mach-rockchip/resource_img.c):
  block 0 : struct resource_img_hdr  { "RSCE", ver, c_ver, blks, c_offset,
                                       e_blks, e_nums }
  block i : struct resource_entry    { "ENTR", name[220], hash[32],
                                       hash_size, blk_offset, size }
  block ..: file contents, blk_offset counted from the header in 512B blocks
"""
import os, struct, subprocess, sys

import os as _os
OUT = _os.environ.get("RK_OUT", "/tmp/rk3576-img")
BLK = 512
DTB = os.path.join(OUT, "rk3576-test1-v10-bringup.dtb")
IMG = os.path.join(OUT, "Image")
RESC = os.path.join(OUT, "resource.bin")
ITS = _os.environ.get("RK_ITS", "")
ITB = os.path.join(OUT, "linux.itb")
MKIMAGE = _os.environ.get("RK_MKIMAGE", "mkimage")

KLOAD = 0x50080000
DLOAD = 0x51000000


def build_resc(dtb_path, resc_path, entries=None):
    dtb = open(dtb_path, "rb").read()
    entries = entries or [("rk-kernel.dtb", dtb)]

    blks = 1
    c_offset = 1
    e_blks = 1
    n = len(entries)

    # the C struct is naturally aligned: e_nums sits at offset 12 (a pad byte
    # follows e_blks), so pack each field at its own offset instead of using
    # one "<4sHHBBI" format string
    hdr = bytearray(BLK)
    struct.pack_into("<4s", hdr, 0, b"RSCE")
    struct.pack_into("<H", hdr, 4, 0)          # version
    struct.pack_into("<H", hdr, 6, 0)          # c_version
    struct.pack_into("<B", hdr, 8, blks)
    struct.pack_into("<B", hdr, 9, c_offset)
    struct.pack_into("<B", hdr, 10, e_blks)
    struct.pack_into("<I", hdr, 12, n)         # e_nums

    body = bytearray()
    data_blk = c_offset + e_blks * n
    for i, (name, data) in enumerate(entries):
        ent = bytearray(BLK)
        struct.pack_into("<4s", ent, 0, b"ENTR")
        struct.pack_into("<%ds" % 220, ent, 4, name.encode()[:219])
        struct.pack_into("<I", ent, 4 + 220 + 32, 0)          # hash_size
        struct.pack_into("<I", ent, 4 + 220 + 32 + 4, data_blk)  # blk_offset
        struct.pack_into("<I", ent, 4 + 220 + 32 + 8, len(data))  # size
        body += ent
        pad = (-len(data)) % BLK
        body += data + b"\0" * pad
        data_blk += (len(data) + pad) // BLK

    blob = bytes(hdr) + bytes(body)
    open(resc_path, "wb").write(blob)
    print("resource.bin: %d bytes (%d entries)" % (len(blob), n))
    return blob


def build_its(its_path, kernel, dtb, resc):
    text = """/dts-v1/;

/ {
	description = "RK3576 TEST1 V10 5.4 bring-up (kernel + resource)";
	#address-cells = <2>;

	images {
		kernel {
			description = "Linux 5.4.215 arm64 Image";
			data = /incbin/("%(k)s");
			type = "kernel";
			arch = "arm64";
			os = "linux";
			compression = "none";
			load = <0x0 %(kl)#x>;
			entry = <0x0 %(kl)#x>;
		};
		fdt {
			description = "rk3576-test1-v10-bringup";
			data = /incbin/("%(d)s");
			type = "flat_dt";
			arch = "arm64";
			compression = "none";
			load = <0x0 %(dl)#x>;
		};
		resource {
			description = "rockchip resource (dtb)";
			data = /incbin/("%(r)s");
			type = "flat_dt";
			compression = "none";
		};
	};

	configurations {
		default = "conf";
		conf {
			description = "4.19 bringup";
			kernel = "kernel";
			fdt = "fdt";
		};
	};
};
""" % dict(k=kernel, d=dtb, r=resc, kl=KLOAD, dl=DLOAD)
    open(its_path, "w").write(text)


def main():
    build_resc(DTB, RESC)
    build_its(ITS, IMG, DTB, RESC)
    subprocess.run([MKIMAGE, "-f", ITS, ITB], check=True)
    b = open(ITB, "rb").read()
    koff = b.find(bytes.fromhex("00c02b14"))
    doff = b.find(bytes.fromhex("d00dfeed"), 0x1000)
    roff = b.find(b"RSCE")
    print("itb %d bytes | kernel@0x%x fdt@0x%x resource@0x%x" % (len(b), koff, doff, roff))
    print("ram: kernel 0x%x  fdt 0x%x  resource 0x%x" %
          (0x40c00800 + koff, 0x40c00800 + doff, 0x40c00800 + roff))


if __name__ == "__main__":
    sys.exit(main())
