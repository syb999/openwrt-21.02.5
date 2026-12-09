#!/bin/sh
# 卡纸 / USB 掉线后的一键恢复：recover.sh [队列名]
#   1) cancel 掉该队列里失败的、卡住的作业
#      （ErrorPolicy 是 stop-printer 时，失败作业会一直 holding，新作业只会无限排队）
#   2) cupsenable + cupsaccept —— 后端出错一次 CUPS 会把队列 disable，不 enable 就永远"卡住"
#   3) 给打印机发 PJL RESET，冲掉打印机内部残留的半截作业
#      卡纸时后端写到一半就断了，打印机还在等剩下的数据；不清掉它，
#      下一条作业会和残料粘在一起 ⇒ 表现就是"卡纸修好了、再打还是不动"
Q="$1"
[ -n "$Q" ] || Q=$(lpstat -d 2>/dev/null | sed -n 's/^system default destination: *//p')
[ -n "$Q" ] || Q=$(lpstat -v 2>/dev/null | sed -n 's/^device for \(.*\): .*/\1/p' | head -1)
[ -n "$Q" ] || { echo "no queue"; exit 1; }

echo "queue: $Q"
cancel -a "$Q" 2>/dev/null
cupsenable "$Q" 2>/dev/null
cupsaccept "$Q" 2>/dev/null
lpadmin -p "$Q" -o printer-error-policy=abort-job >/dev/null 2>&1

# PJL RESET 只对 HP/PCL(PJL) 系有意义：P1102/P1106/P1005 这些 ZjStream/host-based 机
# 卡纸后会把半截作业留在缓冲里。Epson ESC/P、Brother、Canon 等发 PJL 可能被当成正文打出乱码，
# 所以按 PPD 名/设备地址判断，不是 HP/PCL 系就只做 cancel + enable。
ppd="/etc/cups/ppd/$Q.ppd"
nick=$(sed -n 's/^[*]NickName:[[:space:]]*"\(.*\)"$/\1/p' "$ppd" 2>/dev/null | head -1)
dev=$(lpstat -v "$Q" 2>/dev/null)
case "$nick $dev" in
	*foo2*|*FOO2*|*HP*|*hp*|*PCL*|*PCLXL*|*LaserJet*) pjl=1 ;;
	*) pjl="${FORCE_PJL:-0}" ;;
esac
if [ "$pjl" = "1" ]; then
	PJL=/tmp/.cups-recover.pjl
	printf '\033%%-12345X@PJL RESET\r\n\033%%-12345X\r\n' > "$PJL"
	lp -d "$Q" -t pjl-reset -o document-format=application/vnd.cups-postscript "$PJL" >/dev/null 2>&1
	sleep 2
else
	echo "not an HP/PCL queue - skipped PJL reset (set FORCE_PJL=1 to send it anyway)"
	sleep 1
fi
echo "after reset:"
lpstat -p "$Q"
lpstat -W not-completed -o "$Q" 2>/dev/null
echo "still nothing on paper? power-cycle the printer once (host-based printers keep the"
echo "interrupted job in their buffer even after a PJL reset), then print again."
exit 0
