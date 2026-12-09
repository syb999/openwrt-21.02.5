# SMB（\\IP）共享打印：samba36 + CUPS 改造记录

目标：Windows 7 通过 `\\<盒子>\<队列>` 直接打印 USB 打印机（HP LaserJet Professional P1106），
盒子侧 CUPS 同时保留 IPP/mDNS 给 macOS/iOS/Linux。

设备：玩客云 OneCloud（amlogic / meson8b 目标，包架构 `arm_cortex-a5_vfpv4`），OpenWrt 21.02.5。
CUPS：2.3.3 + cups-filters 1.28.15 + foo2zjs 2021-04-26。

---

## 1. 为什么原厂 samba36 不能打印

`package/network/services/samba36/patches/200-remove_printer_support.patch`
把打印分支整个编译掉了，`smbd/open.c`：

```c
#ifndef PRINTER_SUPPORT
        return NT_STATUS_ACCESS_DENIED;   /* 打印共享一进 open 就被拒 */
#endif
```

客户端表现为 `NT_STATUS_ACCESS_DENIED`（SMB1）/ `0xC00000E5`（SMB2）/ Windows「无法连接到打印机」。
**改 smb.conf 一点用都没有，必须重编。**

## 2. 本树对 samba36 的改动（三处）

`package/network/services/samba36/Makefile`：

```make
PKG_RELEASE:=13
TARGET_CFLAGS += -DPRINTER_SUPPORT -DREGISTRY_BACKEND
```

- `-DPRINTER_SUPPORT`：让上面那段 `#ifdef` 走打印分支。
- `-DREGISTRY_BACKEND`：`smbd/server.c` 里 `registry_init_full()` 包在 `#ifdef REGISTRY_BACKEND` 里，
  而这个宏在 3.6.25 的 configure/Makefile/config.h 中**从未定义** → 注册表启动期永不初始化
  （`registry.tdb` 从不被创建），spoolss 的权限检查必然失败。

新增补丁：

- `patches/340-allow_print_without_registry.patch`（`source3/printing/nt_printing.c`）
  - `print_access_check()`：拿不到打印机安全描述符时 `return True`（原来 `return False`）
  - `print_time_access_check()`：拿不到 PrinterInfo2 时 `return True`
  - 原因：这套构建里 `_winreg_OpenHKLM` 永远返回 `0x2e`，注册表拿不到 SD/时间表，
    不放过就永远 ACCESS_DENIED。日志标志：
    `print_access_check: no security descriptor for printer [...]`、
    `print_job_checks: job start denied by time check`。
- `patches/350-spoolss-getprinter-local-fallback.patch`（`source3/rpc_server/spoolss/srv_spoolss_nt.c`）
  - `_spoolss_GetPrinter`：`winreg_get_printer_internal()` 失败时用本机配置构造 PrinterInfo2
    （printername/sharename=队列名、portname="Samba Printer Port"、**drivername 留空**、
    printprocessor=winprint、datatype=RAW、attributes=PRINTER_ATTRIBUTE_SHARED、priority=1）
  - 原因：不构造的话 Windows 添加打印机时 `GetPrinter` 直接 0x2e，向导中断。

### 编译（必须切 target）

```sh
cd /home/oem/myopenwrt/openwrt-21.02.5
cp /home/oem/openwrt-configs/airoha-an7583-recovered-20261028.config .config   # 先存一份
printf 'CONFIG_TARGET_amlogic=y\nCONFIG_TARGET_amlogic_meson8b=y\n' \
       'CONFIG_TARGET_amlogic_meson8b_DEVICE_thunder-onecloud=y\n' \
       'CONFIG_PACKAGE_samba36-server=m\nCONFIG_PACKAGE_SAMBA_MAX_DEBUG_LEVEL=10\n' > .config
make defconfig
make package/network/services/samba36/clean
make package/network/services/samba36/compile V=s      # 约 3.5 分钟
# 产物：bin/packages/arm_cortex-a5_vfpv4/base/samba36-server_3.6.25-13_arm_cortex-a5_vfpv4.ipk
cp /home/oem/openwrt-configs/airoha-an7583-recovered-20261028.config .config   # 立刻还原
```

`CONFIG_PACKAGE_SAMBA_MAX_DEBUG_LEVEL=10` 只是让 DEBUG 输出能编进去；默认 `-1` 会把所有
DEBUG 抹掉（`/var/log/log.smbd` 一个字都没有），调这个功能必须打开。
日志文件是 **`/var/log/log.smbd`**（`--with-logfilebase=/var/log`），不是 /var/log/samba。

安装：`opkg install --force-reinstall /tmp/samba36-server_3.6.25-13_*.ipk`
注意：ipk 里是**原版** `/etc/init.d/samba`，装完要把改造版拷回去（见下）。

## 3. 运行期配置：/etc/init.d/samba 里的 `smb_add_print_share`

ipk 不包含这段，属于设备侧改动；副本：`/home/oem/openwrt-configs/samba-init-cups-helper.sh`
（md5 c1082932a90fd4394f6eaa035c1a68f4）。重装 samba36-server 后要拷回 `/etc/init.d/samba`。

函数在 `init_config()` 末尾调用，samba 每次启动/reload 都会重建，内容是：

```
mkdir -p /var/spool/samba; chmod 1777
mkdir -p /var/cache/samba/printing /var/lock/printing; chmod 700   # 打印 tdb 目录，tmpfs 每次自建
在 [global] 补:  printing = sysv
               cache directory = /var/cache/samba
               rpc_server:spoolss = embedded
               rpc_server:winreg = embedded
每个 CUPS 队列一个具名共享 [<队列名>]:
    path = /var/spool/samba
    printable = yes / browseable = yes / guest ok = yes
    use client driver = yes
    printing = sysv
    print command = /usr/bin/lp -d <队列名> %s; rm -f %s
```

要点（都是踩过的坑）：

- **`print command` 不要写 `-o raw`**：写死后在 LuCI 里把队列切到 PPD 也永远按 raw 走，
  用户会觉得"改了没生效"。不写：raw 队列天然透传，PPD 队列由 cups 渲染，
  Windows 发来的 octet-stream 走 `mime.convs` 的 `application/octet-stream → application/vnd.cups-raw` 直通。
- **不要写 `/etc/printcap`，保持 `load printers = no`**：cupsd 会周期性把 `/etc/printcap`
  重写成 `q:rm=<host>:rp=<q>`（一条指向自己的"远程打印机"）。samba 若 `load printers = yes`，
  启动时读到哪版就按哪版认队列 → 作业被当远程转发 → 表现是"重启后打印/添加时好时坏"。
- `cache directory`/`printing tdb` 目录：Samba 把队列数据库放在 `cache_path("printing/")/<q>.tdb`，
  目录不存在时 `tdb_open(O_CREAT)` 失败 → 客户端看到 `NT_STATUS_INTERNAL_DB_CORRUPTION`。
- 监听接口：`uci set samba.@samba[0].interface='loopback lan wan'`（单网口盒子只有 wan，lan 也要写）。

## 4. LuCI 插件（luci-app-cups-helper）几个坑

- 队列名只允许 `[A-Za-z0-9._-]`（CUPS 限制），页面 JS 边输入边过滤，否则"点了没反应"。
- 设备地址用 `usb://HP/LaserJet%20...?serial=...`：`safe_uri()` 的字符类必须含 `%`，否则被判非法。
- 提示要用 `?msg=` 显式拼（本版 LuCI 的 `build_url(path, "msg=x")` 不产生 query，提示会被吞）。
- 测试页用 `/usr/share/cups/data/default-testpage.pdf`：设备没装字体，`text/plain` 会
  `texttopdf: No usable font available`。
- **编辑页必须预选当前 PPD**：拿 `/etc/cups/ppd/<队列>.ppd` 的 md5 去和 PPD 清单比对反查；
  没有这个 .ppd 就显示"当前驱动: raw"。否则"选 PPD 方式"会套用清单第一项（常常是 P1006 foo2xqx）→ 打乱码。
- **增删改队列后要重建 samba 共享**：共享名 = 队列名，只在 samba 启动时生成。
  控制器里 add/edit/del 成功后要 `sh("[ -x /etc/init.d/samba ] && /etc/init.d/samba reload")`，
  只跑 `apply.sh mdns` 不够；否则 `\\盒子\旧队列名` 一直指向不存在的队列 → Windows「无法添加打印机」。
- **删除按钮要 `confirm()`**：它紧挨着"测试页"，误点就整条队列（含 PPD）没了，
  现象会被误认为"点测试页后队列自动消失"（CUPS access_log 里能看到 `CUPS-Delete-Printer`）。
- 状态页显示设备地址要读 `lpstat -v`，不要读 `printers.conf`（CUPS 异步落盘，且默认队列标签是
  `<DefaultPrinter X>`，`sed 's/^<Printer //'` 会漏）。

## 5. 验证方法（判据要落在 page_log）

```sh
# 服务端自测：造一页真 ZjStream 再走 SMB 打
cd /tmp
cupsfilter -p /etc/cups/ppd/<q>.ppd -i application/pdf \
           /usr/share/cups/data/default-testpage.pdf > t.ps
CUPS_SERVERBIN=/usr/lib/cups /usr/lib/cups/filter/foomatic-rip \
           -P /etc/cups/ppd/<q>.ppd < t.ps > t.zjs      # 必须带 -P，否则 exit 9
smbclient //127.0.0.1/<q> -N -c 'print /tmp/t.zjs'
tail -3 /var/log/cups/page_log      # 期望: <q> nobody N ... smbprn.XXXX total 1
```

`page_log` 里出现 `smbprn.*` 那一行才算 SMB→CUPS 通了，`total 0` 说明盒子渲染失败（多半没字体/格式不认）。

## 6. 已知限制 / 安全

- 注册表（winreg）在这套 3.6.25 构建里依然不可用（`_winreg_OpenHKLM` 返回 `0x2e`），
  所以：**spoolss 远程 AddPrinter 不可用**（还要 `addprinter command`，本来也没配）、
  驱动枚举会失败 → Windows 端要么已装本地驱动、要么用「本地端口(Local Port) → \\盒子\队列」绕过。
- 两个补丁等于把「打印机 ACL / 允许打印时段」在 Samba 侧放开了（只影响打印，不影响文件共享）。
- 部署面：`445` 监听 `0.0.0.0`，本机 `zone_wan_input` 为空（WAN 侧 input 全通），共享 `guest ok = yes`；
  Samba 3.6.25 已 EOL。若要收紧：共享加 `hosts allow = <你的网段>`、`max print jobs = 20`、
  或关 `guest ok` 改用 smb 账号。
- Windows 侧残留会话会让 `\\IP\共享` 报 1219/无法添加：`net use \\<ip> /delete /y` 或重启电脑；
  用主机名访问（`\\openwrt\...`）是另一条等价路径。

## 7. 产物与备份

| 东西 | 位置 | md5 |
|---|---|---|
| samba36-server 3.6.25-13 | `bin/packages/arm_cortex-a5_vfpv4/base/samba36-server_3.6.25-13_arm_cortex-a5_vfpv4.ipk` | 2264eb38dbb5f2faa9ce93b9bdb2faab |
| luci-app-cups-helper 1.0.0-18 | 同上目录 | 3599ae9e1561cd77299dfe185f63484b |
| luci-i18n-cups-helper-zh-cn | 同上目录 | 7b7a046ad30ca3835af2e7d1f4bec88a |
| 改造版 samba init | `/home/oem/openwrt-configs/samba-init-cups-helper.sh` | c1082932a90fd4394f6eaa035c1a68f4 |
| airoha 构建配置备份 | `/home/oem/openwrt-configs/airoha-an7583-recovered-20261028.config` | aee109c328c08338e6cf3f4b3fc7327e |

## 2026-12-09 收口：打印共享已进包的 files/samba.init

`files/samba.init` 现在就是带 `smb_add_print_share()` 的版本（md5 c1082932a90fd4394f6eaa035c1a68f4，5022B），
`Package/samba36-server/install` 本来就是 `$(INSTALL_BIN) ./files/samba.init`，所以以后出的固件自带打印共享，
不用再手工往设备上推（以前每次重刷都要推一遍，`opkg install samba36-server` 也会覆盖）。

设备侧仍需（/etc/config/samba，已配好）：`uci set samba.@samba[0].interface="loopback lan wan"` ——
单网口盒子（eth0 在 wan 区）默认的 `loopback lan` 里 lan 不存在，SMB 浏览只在 loopback 生效。
