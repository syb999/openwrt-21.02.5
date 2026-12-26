Maskrom 刷机工具（按 SoC 分目录，每个目录自成一套）
==============================================================

  rk3528/   H28K 等       loader + rkdeveloptool + flash.sh
  rk356x/   panther-x2、jp_tv  同上
  rk3576/   test1-v10 / CX-YH（本板）  同上，且带分段刷机支持

  共用：lib/（libudev + libusb，脚本会自动设置 LD_LIBRARY_PATH）
        upgrade_tool（Rockchip 官方工具，需要时手动用）

进 Maskrom：断电 → 短接 BOOT（或按住 RECOVERY）→ 插 USB → 上电
确认设备：  lsusb | grep 2207

--------------------------------------------------------------
rk3576
--------------------------------------------------------------
cd rk3576
./flash.sh --list                      # 先确认能看到设备
./flash.sh rk3576.img                  # 整盘写 LBA 0
./flash.sh rk3576.img.gz               # 自动解压再写
./flash.sh --chunks <chunks.list>      # 分段写（1.7GiB 级镜像推荐）

等价手工四步：
LD_LIBRARY_PATH=../lib ./rkdeveloptool ld
LD_LIBRARY_PATH=../lib ./rkdeveloptool db rk3576_spl_loader_v1.09.107.bin
LD_LIBRARY_PATH=../lib ./rkdeveloptool wl 0 rk3576.img
LD_LIBRARY_PATH=../lib ./rkdeveloptool rd

要点：
1) loader 必须与 SoC 匹配：rk3576 只能用 rk3576_spl_loader_v1.09.107.bin，
   用 rk356x/rk3528 的 loader 会在 db 阶段直接失败。
2) 1.7 GiB 级整盘镜像在部分板子上单次 wl 0 会超时 → 用 --chunks 分段写。
   manifest 每行 "lba file"，路径相对 manifest 所在目录。
   本项目的 make_boot_pkg.sh 会自动生成 release/factory/chunks.list。
3) db 偶发超时是常见现象，脚本会把"等设备→db→写→复位"整轮重试（默认 25 轮）。
4) 写整盘后脚本会回读前 32 KiB 与源镜像比对（--no-verify 可跳过）。
5) 刷完首启会重建 f2fs overlay（日志 "overlay ... has not been formatted yet"），
   属正常，此时 /etc 回到镜像默认配置。
6) rkdeveloptool 一律用本目录里这份（1.32，带本项目补丁），
   不要和 rk3528/rk356x 目录里的混用。

--------------------------------------------------------------
rk356x（panther-x2 / jp_tv）
--------------------------------------------------------------
cd rk356x
./flash.sh panther-x2.img
./flash.sh panther-x2.img.gz     # 自动解压；OpenWrt img.gz 末尾带元数据，脚本已容忍 gzip rc=2

手工：
LD_LIBRARY_PATH=../lib ./rkdeveloptool ld
LD_LIBRARY_PATH=../lib ./rkdeveloptool db rk356x_loader_v1.26.114.bin
LD_LIBRARY_PATH=../lib ./rkdeveloptool rci          # 只有 rk356x 需要 rci
LD_LIBRARY_PATH=../lib ./rkdeveloptool wl 0 panther-x2.img
LD_LIBRARY_PATH=../lib ./rkdeveloptool rd

jp_tv 若已在 loader 模式（不是 maskrom），可省掉 db，直接 wl 0 + rd。

--------------------------------------------------------------
rk3528（H28K）
--------------------------------------------------------------
cd rk3528
./flash.sh h28k.img

手工：
LD_LIBRARY_PATH=../lib ./rkdeveloptool ld
LD_LIBRARY_PATH=../lib ./rkdeveloptool db rk3528_loader_miniall.bin
LD_LIBRARY_PATH=../lib ./rkdeveloptool rci
LD_LIBRARY_PATH=../lib ./rkdeveloptool wl 0 h28k.img
LD_LIBRARY_PATH=../lib ./rkdeveloptool rd

注意（panther-x2 重新编译的 OpenWrt 镜像）：
- openwrt-rockchip-armv8-panther_x2-squashfs-sysupgrade.img.gz 解压后约 1.7 GiB
  （rootfs 分区 CONFIG_TARGET_ROOTFS_PARTSIZE=1600）。
- 该 .img.gz 末尾有 append-metadata 的约 790 字节 JSON+签名，gzip 解压会报
  "decompression OK, trailing garbage ignored" 且退出码为 2；旧 flash.sh 的
  gunzip -c ... || die "解压失败" 会因此直接失败。已改为容忍 rc=2（输出非空）。
- 想减小整盘镜像/加快 maskrom 写入：把 CONFIG_TARGET_ROOTFS_PARTSIZE 从 1600
  改小（需大于 squashfs 实际大小，当前约 574 MiB），或改用 TF 卡启动。
