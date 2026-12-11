#!/bin/sh
# cups-helper: USB 打印机掉线 / 重新上电后的自动恢复
#
# 场景（卡纸后的实际处理方式）：关掉打印机电源再开。对主机来说 USB 先 remove 再 add。
# 掉线那一瞬间 cupsd 起的 usb backend 还占着设备；有的机型 / USB 控制器在设备消失后
# write() 不返回，backend 进程一直不退出，作业永远停在 processing，
# 之后的新作业全排在它后面 —— 界面上就是 "卡住了"，只能重启 cupsd。
#
# 用法: usb-recover.sh remove|add   （由 /etc/hotplug.d/usb/25-cups-usb-recover 后台调用）
#   remove: 取证。只有留下卡死现场（usb backend 还挂着 / 队列被停用 / cupsd 不回话）
#           才写记录；干净拔插什么都不做。cupsd 已经不应答就当场重启。
#   add   : 打印机回来以后才动手（此时重启 cupsd，被打断的作业能带着设备重打）。
#           只有确实有残留 backend / cupsd 无响应 / 队列被 disable 才 kill + 重启或 enable。
#
# 关掉: uci set cups_helper.main.usb_autorecover=0

STATEDIR=/var/run/cups-helper
MARK="$STATEDIR/usb-out"
INIT=/etc/init.d/cupsd
SYSUSB=/sys/bus/usb/devices

log() { logger -t cups-usb "$*"; }

# lpstat 对卡死的 cupsd 会一直不返回，所以每个 lpstat 调用都带超时
# （这个 busybox 没有 timeout 命令，用 kill -0 轮询实现）
run_to() {
	local t=$1 i=0 p
	shift
	"$@" &
	p=$!
	while kill -0 "$p" 2>/dev/null && [ "$i" -lt "$t" ]; do
		sleep 1
		i=$((i + 1))
	done
	if kill -0 "$p" 2>/dev/null; then
		kill -9 "$p" 2>/dev/null
		wait "$p" 2>/dev/null
		log "timeout ${t}s: $*"
		return 124
	fi
	wait "$p"
	return $?
}

usb_queues() {
	run_to 5 lpstat -v 2>/dev/null | sed -n 's/^device for \(.*\): usb:\/\/.*/\1/p'
}

# cupsd 卡死时 lpstat 什么都拿不到（-v 也会挂），只能从 printers.conf 认 usb:// 队列
conf_usb_queues() {
	awk '
		/^<(Default)?Printer / { n = $2; sub(/>$/, "", n); next }
		/^DeviceURI usb:\/\//  { if (n != "") print n }
	' /etc/cups/printers.conf 2>/dev/null
}

# 这个 backend 进程就是"正占着打印机的那个作业"。
# 🔴 只能按 /proc/PID/exe 判：CUPS 把 backend 的 argv[0] 设成设备 URI（真机实测 cmdline 是
#    "usb://HP/LaserJet... 7 root title ..."，没有 backend 路径），而 DEVICE_URI 这个环境变量
#    会被整条作业链路（filters/gs/foomatic-rip）一起继承 —— 按 environ 判会一次匹配出
#    七八个假 backend，绝不能用来认"卡住的 backend"。
is_usb_backend() {
	case "$(readlink "/proc/$1/exe" 2>/dev/null)" in
		*/cups/backend/usb*) return 0 ;;
	esac
	return 1
}

backend_pids() {
	local d
	for d in /proc/[0-9]*; do
		is_usb_backend "${d#/proc/}" && echo "${d#/proc/}"
	done
}

# 打印机在不在：这个 CUPS 是 --enable-libusb 编的（直接走 /dev/bus/usb，不经过 usblp），
# 所以不能只看 /dev/usb/lp*。USB PRINTER 接口类 = 07，设备拔掉/断电后 sysfs 里就没有了。
present() {
	local f
	for f in "$SYSUSB"/*/bInterfaceClass; do
		[ -r "$f" ] || continue
		[ "$(cat "$f" 2>/dev/null)" = "07" ] && return 0
	done
	ls /dev/usb/lp* >/dev/null 2>&1 && return 0
	return 1
}

case "$1" in
remove)
	# 先判 cupsd 还应不应答：它卡死时 lpstat 连 -v 都拿不到，不能靠 lpstat 认队列
	if run_to 5 lpstat -r >/dev/null 2>&1; then resp=1; else resp=0; fi

	be=$(backend_pids)
	dis=""
	if [ "$resp" = 1 ]; then
		qs=$(usb_queues)
		for q in $qs; do
			run_to 3 lpstat -p "$q" 2>/dev/null | grep -q disabled && dis="$dis $q"
		done
	else
		qs=$(conf_usb_queues)
	fi
	[ -n "$qs" ] || exit 0		# 这台盒子上没有 usb:// 队列

	# 没有残留 backend、没有队列被停、cupsd 也应答 = 这次拔插没留下东西可修
	[ -z "$be" ] && [ -z "$dis" ] && [ "$resp" = 1 ] && exit 0

	mkdir -p "$STATEDIR"
	{
		echo "ts=$(date +%s)"
		printf '%s\n' "$qs" | sed 's/^/q=/'
		for p in $be; do echo "pid=$p"; done
	} > "$MARK"
	log "usb printer gone: queues=$(echo $qs) stuck_backend=$(echo $be) disabled=$(echo $dis) cupsd_responsive=$resp"

	# cupsd 都不回话了就不用等打印机回来，当场重启
	if [ "$resp" = 0 ]; then
		log "cupsd not responding -> restart"
		kill -9 $be 2>/dev/null
		"$INIT" restart >/dev/null 2>&1
	fi
	;;

add)
	[ -f "$MARK" ] || exit 0		# 没有卡死记录 = 普通插打印机，不动

	ts=$(sed -n 's/^ts=//p' "$MARK")
	case "$ts" in ''|*[!0-9]*) ts=0 ;; esac
	[ "$ts" -gt 0 ] && [ $(( $(date +%s) - ts )) -gt 3600 ] && { rm -f "$MARK"; exit 0; }

	i=0
	while [ "$i" -lt 20 ]; do
		present && break
		sleep 1
		i=$((i + 1))
	done
	present || exit 0			# 回来的不是打印机（或还没回来），记录留着

	if [ -z "$(pidof cupsd)" ]; then
		log "cupsd not running -> start"
		"$INIT" start >/dev/null 2>&1
		rm -f "$MARK"
		exit 0
	fi

	stale=""
	for p in $(sed -n 's/^pid=//p' "$MARK"); do
		is_usb_backend "$p" && stale="$stale $p"
	done

	if [ -n "$stale" ]; then
		log "stale usb backend(s)$stale survived the outage -> kill + restart cupsd"
		kill -9 $stale 2>/dev/null
		"$INIT" restart >/dev/null 2>&1
	elif ! run_to 5 lpstat -r >/dev/null 2>&1; then
		log "cupsd not responding -> restart"
		"$INIT" restart >/dev/null 2>&1
	fi

	i=0
	while [ "$i" -lt 10 ]; do
		run_to 3 lpstat -r >/dev/null 2>&1 && break
		sleep 1
		i=$((i + 1))
	done
	for q in $(sed -n 's/^q=//p' "$MARK"); do
		if run_to 3 lpstat -p "$q" 2>/dev/null | grep -q disabled; then
			cupsenable "$q" >/dev/null 2>&1
			cupsaccept "$q" >/dev/null 2>&1
			log "queue $q was disabled -> enabled"
		fi
	done
	log "recovery done"
	rm -f "$MARK"
	;;

*)
	echo "usage: $0 remove|add" >&2
	exit 1
	;;
esac
exit 0
