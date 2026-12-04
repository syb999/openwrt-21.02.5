#!/usr/bin/env python3
"""给 Android 格式的 boot 镜像补 SHA1(boot头 id) + AVB footer + vbmeta，并切好待写块。

用法:
  python3 sign_boot.py out/boot-emmc.img recovery 0x2d800 /tmp/ow-emmc

产出:
  <workdir>/o00..oNN   每块 2MiB（按镜像实际长度）
  <workdir>/end.bin    分区末尾 4KB 的 AVB footer 副本
  <workdir>/vb.bin     vbmeta（4KB 补零）
  <workdir>/write.sh   直接可执行的写入脚本（含 db 重试）
"""
import os, struct, sys, hashlib, subprocess, glob, shutil

AVBTOOL = os.environ.get("RK_AVBTOOL", os.path.join(os.path.dirname(os.path.abspath(__file__)), "avbtool.py"))
KEY = os.environ.get("RK_AVB_KEY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "avb-test-key.pem"))
PART_SIZE = 100663296          # recovery 分区 96MiB
TOOL = "/home/oem/rk3576-port/tools/rkdeveloptool-rk3576"
LOADER = "/home/oem/rk3576-port/rkbin/rk3576_spl_loader_v1.09.107.bin"


def sh(a, **kw):
    return subprocess.run(a, capture_output=True, text=True, **kw)


def main():
    img, part, lba, work = sys.argv[1], sys.argv[2], int(sys.argv[3], 0), sys.argv[4]
    global PART_SIZE
    if len(sys.argv) > 5:
        PART_SIZE = int(sys.argv[5], 0)
    d = bytearray(open(img, "rb").read())
    ks, ka, rs, ra, ss, sa, tags, pg, hv, osv = struct.unpack("<10I", d[8:48])

    # 1) U-Boot 的 CONFIG_ANDROID_BOOT_IMAGE_HASH
    A = lambda x: (x + pg - 1) // pg * pg
    h = hashlib.sha1()
    h.update(d[pg:pg + ks]); h.update(struct.pack("<I", ks))
    roff = pg + A(ks)
    h.update(d[roff:roff + rs]); h.update(struct.pack("<I", rs))
    soff = roff + A(rs)
    h.update(d[soff:soff + ss]); h.update(struct.pack("<I", ss))
    d[576:596] = h.digest()
    image = work + ".img"
    open(image, "wb").write(bytes(d))
    print("kernel=%d ramdisk=%d second=%d  sha1(id)=%s" % (ks, rs, ss, h.hexdigest()))

    # 2) AVB footer + vbmeta
    r = sh(["python3", AVBTOOL, "add_hash_footer", "--image", image,
            "--partition_name", part, "--partition_size", str(PART_SIZE),
            "--key", KEY, "--algorithm", "SHA256_RSA2048"])
    if r.returncode:
        print(r.stdout, r.stderr); sys.exit("add_hash_footer 失败")
    vb = work + "-vbmeta.img"
    r = sh(["python3", AVBTOOL, "make_vbmeta_image",
            "--include_descriptors_from_image", image,
            "--key", KEY, "--algorithm", "SHA256_RSA2048", "--output", vb])
    if r.returncode:
        print(r.stdout, r.stderr); sys.exit("make_vbmeta_image 失败")

    # 3) 切块
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    padded = open(image, "rb").read()
    n = (len(d) + 2 * 1024 * 1024 - 1) // (2 * 1024 * 1024)
    for i in range(n):
        open("%s/o%02d" % (work, i), "wb").write(
            padded[i * 2 * 1024 * 1024:(i + 1) * 2 * 1024 * 1024])
    FOOT = PART_SIZE - 4096
    open(work + "/end.bin", "wb").write(padded[FOOT:FOOT + 4096])
    v = open(vb, "rb").read()
    open(work + "/vb.bin", "wb").write(v + b"\0" * (4096 - len(v)))

    # 4) 写脚本
    items = ['"0x%x:%s/o%02d"' % (lba + i * 4096, work, i) for i in range(n)]
    items.append('"0x%x:%s/end.bin"' % (lba + PART_SIZE // 512 - 8, work))
    items.append('"0xd000:%s/vb.bin"' % work)
    items_s = " \\\n              ".join(items)
    script = """#!/bin/bash
set -u
T=%s
LD=%s
for rnd in $(seq 1 25); do
  echo; echo "===== 第 $rnd 轮 ====="
  lsusb | grep -q 2207 || { echo "  等 Maskrom…（短接 BOOT 上电，全程保持短接，只插刷机线）"; sleep 6; continue; }
  ok=0
  for a in $(seq 1 300); do
    if $T db "$LD" 2>&1 | grep -q succeeded; then ok=1; echo "  db OK (第 $a 次)"; break; fi
    sleep 0.2
  done
  [ $ok = 1 ] || continue
  sleep 2
  all=1
  for item in %s; do
    lba="${item%%:*}"; f="${item##*:}"
    w=0
    for a in $(seq 1 20); do
      if $T wl "$lba" "$f" 2>&1 | grep -q "100%%"; then w=1; break; fi
      sleep 0.8
    done
    echo "  $(basename $f) ($(stat -c%%s $f) B) -> $lba : $([ $w = 1 ] && echo OK || echo FAIL)"
    [ $w = 1 ] || { all=0; break; }
  done
  [ $all = 1 ] || continue
  echo "== 全部写入 OK，复位 =="
  $T rd
  exit 0
done
echo "!! 没成功"
""" % (TOOL, LOADER, items_s)
    p = work + "/write.sh"
    open(p, "w").write(script)
    os.chmod(p, 0o755)
    print("块数 %d, vbmeta %d B" % (n, len(v)))
    print("写入脚本: %s" % p)


if __name__ == "__main__":
    main()
