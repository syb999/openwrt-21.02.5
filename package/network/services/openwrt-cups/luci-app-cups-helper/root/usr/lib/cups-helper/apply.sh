#!/bin/sh
# cups-helper: apply tuning to cupsd.conf and publish queues over mDNS.
# Runs from LuCI (after saving settings) and from uci-defaults on first install.

# "apply.sh mdns" = 只重建 mDNS 发布并重启 avahi（LuCI 增删改队列后调用，
# 免得改了队列还要手动点"应用优化设置"才被客户端搜到）
ONLY_MDNS=0
[ "$1" = "mdns" ] && ONLY_MDNS=1

# CUPS 拒绝执行 group-writable 目录里的 filter：
#   "Directory /usr/lib/cups/filter has insecure permissions" -> "Unable to start filter pdftopdf"
# 打包时目录权限若被留成 0775（老版本包就是这样），所有打印作业会直接失败，
# 界面上表现为"点测试页没反应"。每次 apply 都覆盖一遍，任何来源的 0775 都能自愈。
for d in /usr/lib/cups /usr/lib/cups/filter /usr/lib/cups/backend; do
	[ -d "$d" ] && [ "$(stat -c %a "$d" 2>/dev/null)" != "755" ] && chmod 755 "$d"
done

CONF=cups_helper.main
CUPSD_CONF=/etc/cups/cupsd.conf
PRINTERS_CONF=/etc/cups/printers.conf
PPD_DIR=/etc/cups/ppd
AVAHI_DIR=/etc/avahi/services

opt() {
	v=$(uci -q get "$CONF.$1")
	[ -n "$v" ] || v="$2"
	echo "$v"
}

LOG_LEVEL=$(opt log_level warn)
MAX_JOBS=$(opt max_jobs 50)
MAX_JOBS_PP=$(opt max_jobs_per_printer 10)
KEEP_DAYS=$(opt keep_jobs_days 1)
LISTEN_ANY=$(opt listen_any 1)
AVAHI=$(opt avahi 1)
# no fallback here on purpose: absent or empty = leave the CUPS defaults untouched
SUBNET=$(uci -q get cups_helper.main.access_subnet 2>/dev/null)

# 只接受 a.b.c.d/p 且各段合法: 坏值写进 cupsd.conf 会让 cupsd 直接起不来
cidr_ok() {
	case "$1" in */*) ;; *) return 1 ;; esac
	o1=${1%%.*}; r=${1#*.}; o2=${r%%.*}; r=${r#*.}
	o3=${r%%.*}; r=${r#*.}; o4=${r%%/*}; p=${r#*/}
	for x in "$o1" "$o2" "$o3" "$o4" "$p"; do
		case "$x" in ""|*[!0-9]*) return 1 ;; esac
	done
	[ "$o1" -le 255 ] && [ "$o2" -le 255 ] && [ "$o3" -le 255 ] &&
		[ "$o4" -le 255 ] && [ "$p" -le 32 ]
}

# accept a comma/space separated list; keep only valid CIDRs
NETS=$(printf '%s\n' "$SUBNET" | tr ',[:space:]' '\n' | while read -r n || [ -n "$n" ]; do
	[ -n "$n" ] || continue
	cidr_ok "$n" && printf '%s\n' "$n"
done | sort -u)

# ---------- 0.1 mDNS: 安卓只认 IPv4，avahi 不要发布 AAAA ----------
# Android 默认打印服务 (BuiltInPrintService / MdnsDiscovery.toNetworkPrinter)
# 明确把解析结果不是 Inet4Address 的服务扔掉。avahi 默认 use-ipv6=yes 会同时
# 给 OneCloud.local 发布 fe80:: 的 AAAA；安卓 NsdManager 解析到 IPv6 就看不到打印机
# （表现：电脑搜到能打，手机打印列表里没有/重启后消失）。
# 本机 eth0 也只有 link-local IPv6，关掉 IPv6 发布没有任何副作用。
AV_CONF=/etc/avahi/avahi-daemon.conf
if [ -f "$AV_CONF" ] && [ "$AVAHI" = "1" ]; then
	if grep -q '^[[:space:]]*use-ipv6=' "$AV_CONF"; then
		sed -i 's/^[[:space:]]*use-ipv6=.*/use-ipv6=no/' "$AV_CONF"
	elif grep -q '^\[server\]' "$AV_CONF"; then
		sed -i '/^\[server\]/a use-ipv6=no' "$AV_CONF"
	fi
	# 关键: 光 use-ipv6=no 还不够，0.8 仍会把 eth0 的 fe80:: 链路本地地址
	# 当 AAAA 发布到 IPv4 接口上 (publish-aaaa-on-ipv4 默认 yes)，安卓照样丢。
	if grep -q '^[[:space:]]*publish-aaaa-on-ipv4=' "$AV_CONF"; then
		sed -i 's/^[[:space:]]*publish-aaaa-on-ipv4=.*/publish-aaaa-on-ipv4=no/' "$AV_CONF"
	elif grep -q '^\[publish\]' "$AV_CONF"; then
		sed -i '/^\[publish\]/a publish-aaaa-on-ipv4=no' "$AV_CONF"
	fi
fi

if [ "$ONLY_MDNS" = "0" ]; then

# ---------- 0. restrict who may use CUPS (rewrite Allow lines) ----------
# CUPS ships <Location> blocks allowing 10/8, 172.16/12 and 192.168/16.
# If access_subnet is set, every "Allow from ..." inside a Location block is
# replaced by 127.0.0.1 + that subnet. Empty value leaves CUPS defaults alone.
if [ -n "$NETS" ] && [ -f "$CUPSD_CONF" ]; then
	printf '%s\n' "$NETS" > /tmp/.cups-helper-nets
	awk '
		BEGIN {
			n = 0
			while ((getline l < "/tmp/.cups-helper-nets") > 0)
				if (l != "") a[++n] = l
			close("/tmp/.cups-helper-nets")
		}
		/^[[:space:]]*<Location/     { inloc=1; done=0; print; next }
		/^[[:space:]]*<\/Location>/  { inloc=0; print; next }
		inloc && /^[[:space:]]*Allow[[:space:]]+from/ {
			if (!done) {
				print "  Allow from 127.0.0.1"
				for (i = 1; i <= n; i++)
					print "  Allow from " a[i]
				done = 1
			}
			next
		}
		{ print }
	' "$CUPSD_CONF" > "$CUPSD_CONF.new"
	# 只有 awk 成功才替换, 否则回滚 (cupsd.conf 被写坏 = CUPS 起不来)
	if [ -s "$CUPSD_CONF.new" ]; then
		cp -f "$CUPSD_CONF" "$CUPSD_CONF.cups-helper.bak"
		mv -f "$CUPSD_CONF.new" "$CUPSD_CONF"
	else
		rm -f "$CUPSD_CONF.new"
	fi
	rm -f /tmp/.cups-helper-nets
fi

# ---------- 1. managed block inside cupsd.conf ----------
if [ -f "$CUPSD_CONF" ]; then
	awk '
		/^# BEGIN cups-helper/ { skip=1; next }
		/^# END cups-helper/   { skip=0; next }
		# 顺手清掉旧版留下来的非法指令 (CUPS 2.3 不认识 MaxPrinterHistory)
		!skip && !/^[[:space:]]*MaxPrinterHistory([[:space:]]|$)/ { print }
	' "$CUPSD_CONF" > "$CUPSD_CONF.new"

	{
		echo "# BEGIN cups-helper"
		echo "LogLevel $LOG_LEVEL"
		echo "MaxJobs $MAX_JOBS"
		echo "MaxJobsPerPrinter $MAX_JOBS_PP"
		echo "MaxJobsPerUser 20"
		if [ "$KEEP_DAYS" = "0" ]; then
			echo "PreserveJobHistory No"
		else
			echo "PreserveJobHistory Yes"
		fi
		echo "PreserveJobFiles No"
		echo "MaxJobTime 0"
		if [ "$LISTEN_ANY" = "1" ]; then
			echo "Listen 0.0.0.0:631"
			echo "Listen [::]:631"
		else
			echo "Listen localhost:631"
		fi
		echo "# END cups-helper"
	} >> "$CUPSD_CONF.new"

	if [ -s "$CUPSD_CONF.new" ]; then
		[ -f "$CUPSD_CONF.cups-helper.bak" ] || cp -f "$CUPSD_CONF" "$CUPSD_CONF.cups-helper.bak"
		mv -f "$CUPSD_CONF.new" "$CUPSD_CONF"
	else
		rm -f "$CUPSD_CONF.new"
	fi
fi

fi

# ---------- 1.5 让 PPD 队列走智能分流过滤器 zjs-smart ----------
# 客户端若按同一份 PPD 先渲染过(Mint 用 -P 建的队列就是), 发来的是 ESC%-12345X…PJL,
# 盒子再跑一遍 foomatic-rip 就会 "Unknown filetype" / Sent 0 bytes, 客户端一直等。
# zjs-smart 只在 %PDF/%!PS 时才调 foomatic-rip, 设备语言原样透传。
SMART=/usr/lib/cups/filter/zjs-smart
if [ -x "$SMART" ]; then
	for ppd in "$PPD_DIR"/*.ppd; do
		[ -f "$ppd" ] || continue
		# 只处理 foomatic-rip 的 PPD：gutenprint(rastertogutenprint)、PostScript 直通、
		# 厂商原生驱动(如 epson/escpr) 的 cupsFilter 不能动，改了那些打印机会直接不出纸
		grep -q '^[*]cupsFilter:.*\(foomatic-rip\|zjs-smart\)' "$ppd" || continue
		sed -i 's|^\([*]cupsFilter:.*\)foomatic-rip\(.*\)$|\1zjs-smart\2|' "$ppd"
		# 再给 PDF 开一条直通：CUPS 自带的 pdftops 是 gs ps2write|pstops，PDF 先变成
		# PostScript 再被重新光栅化；某些手机文档在 ps2write 里一页能耗上百秒（实测
		# 596s/6 页）。cupsFilter2 让 PDF 直接进 zjs-smart，它在内部用
		# gs -sDEVICE=pbmraw 只光栅化一次，边转边发。
		if ! grep -q '^[*]cupsFilter2:.*application/pdf' "$ppd"; then
			awk '{ print }
			     /^[*]cupsFilter:.*zjs-smart/ && !done {
				print "*cupsFilter2: \"application/pdf application/vnd.cups-postscript 0 zjs-smart\""
				done = 1
			     }' "$ppd" > "$ppd.new" && mv -f "$ppd.new" "$ppd"
		fi
	done
fi

# 卡纸/USB 掉线：默认 ErrorPolicy=stop-printer 会把队列停在 disabled + 一堆 holding 作业，
# 客户端只会"一直等"。改成 abort-job：失败的作业立即结束，队列保持可用。
for q in $(lpstat -v 2>/dev/null | sed -n 's/^device for \(.*\): .*/\1/p'); do
	lpadmin -p "$q" -o printer-error-policy=abort-job >/dev/null 2>&1
done

# ---------- 2. mDNS publication ----------
rm -f "$AVAHI_DIR"/cups-helper-*.service 2>/dev/null

if [ "$AVAHI" = "1" ] && [ -x /usr/sbin/avahi-daemon ] && [ -d "$AVAHI_DIR" ]; then
	# 队列名从 lpstat -v 取。不能只 sed printers.conf 的 <Printer X>：
	# 默认队列的标签是 <DefaultPrinter X>，会被漏掉 —— 而加上来的打印机默认就设成默认队列，
	# 结果就是"加好了但笔记本搜不到"
	lpstat -v 2>/dev/null | sed -n 's/^device for \(.*\): .*/\1/p' | while read -r q; do
		[ -n "$q" ] || continue
		case "$q" in
			*[!A-Za-z0-9_.-]*) continue ;;   # skip odd names
		esac

		ppd="$PPD_DIR/$q.ppd"
		if [ -f "$ppd" ]; then
			ty=$(sed -n 's/^\*NickName:[[:space:]]*"\(.*\)"$/\1/p' "$ppd" | head -1)
			pdl="application/pdf,application/postscript,image/jpeg,image/png"
		else
			ty="Raw queue (client renders)"
			pdl=""
		fi
		[ -n "$ty" ] || ty="CUPS queue $q"

		# 队列的 UUID（printers.conf 里那一行）写进 TXT：安卓/苹果都拿它当打印机
		# 的稳定身份，主机名或 IP 变了也不用重新添加。
		uuid=$(awk -v q="$q" '
			$0 ~ "^<(Default)?Printer " q ">$" { f = 1; next }
			f && /^UUID urn:uuid:/ { sub(/^UUID urn:uuid:/, ""); print; exit }
			f && /^<(Default)?Printer / { exit }
		' "$PRINTERS_CONF" 2>/dev/null)

		# 注意: TXT 记录总长必须能塞进 avahi 的"legacy unicast 应答"(512 字节包)。
		# 安卓的 NsdManager 从随机端口发 QU 查询，avahi 走 legacy unicast，按 512
		# 字节打包；TXT 太长时 avahi 会直接丢掉 SRV 和 A 记录
		#   "Record [...] not fitting in legacy unicast packet, dropping."
		# 手机就解析不到主机名/端口，打印机在列表里消失。TXT rdata 控制在 ~300 字节内。
		cat > "$AVAHI_DIR/cups-helper-$q.service" <<EOF
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">%h $q</name>
  <service>
    <type>_ipp._tcp</type>
    <subtype>_universal._sub._ipp._tcp</subtype>
    <port>631</port>
    <txt-record>txtvers=1</txt-record>
    <txt-record>qtotal=1</txt-record>
    <txt-record>rp=printers/$q</txt-record>
    <txt-record>ty=$ty</txt-record>
    <txt-record>note=OpenWrt CUPS ($q)</txt-record>
    <txt-record>pdl=$pdl</txt-record>
    <txt-record>UUID=$uuid</txt-record>
    <txt-record>adminurl=http://%h:631/printers/$q</txt-record>
  </service>
</service-group>
EOF
	done
fi

# ---------- 3. restart what we touched ----------
if [ "$ONLY_MDNS" = "1" ]; then
	[ -x /etc/init.d/avahi-daemon ] && /etc/init.d/avahi-daemon restart >/dev/null 2>&1
	exit 0
fi
/etc/init.d/cupsd restart >/dev/null 2>&1
[ -x /etc/init.d/avahi-daemon ] && /etc/init.d/avahi-daemon restart >/dev/null 2>&1

exit 0
