#!/bin/sh
# /usr/lib/aivideo/runner.sh
# 系列模式守护：每天免费积分刷新后自动把"等待积分"的作业接上继续跑。
# 逻辑：余额够 → 把 waiting 改回 pending → 调 CGI 的 qworker 跑一轮 → 循环。
. /lib/functions.sh

SESS=/etc/aivideo/sessionid
GEN=/usr/lib/aivideo/gen.py
QDIR=/etc/aivideo/queue
CGI=/www/cgi-bin/aivideo
CHECK_GAP=300
TO=""

command -v timeout >/dev/null 2>&1 && TO="timeout 30"

log() { logger -t aivideo-runner "$*"; }

jobs_with_state() {
	ls -1 "$QDIR"/*.json 2>/dev/null | while read -r f; do
		[ -f "$f" ] || continue
		st=$(jq -r '.state // empty' "$f" 2>/dev/null)
		[ "$st" = "$1" ] && echo "$f"
	done
}

last_check=0
log "runner started"

while :; do
	if [ -s "$SESS" ]; then
		n_wait=$(jobs_with_state waiting | wc -l)
		if [ "$n_wait" -gt 0 ]; then
			now=$(date +%s)
			if [ $((now - last_check)) -ge $CHECK_GAP ]; then
				last_check=$now
				bal=$(AIVIDEO_SESS="$SESS" $TO python3 "$GEN" quota 2>/dev/null | jq -r '.balance // empty' 2>/dev/null)
				if [ -n "$bal" ]; then
					for f in $(jobs_with_state waiting); do
						need=$(jq -r '.cost_needed // 10' "$f" 2>/dev/null)
						[ -n "$need" ] || need=10
						if [ "$bal" -ge "$need" ]; then
							jq '.state="pending" | .error=""' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
							log "余额 $bal 恢复，续跑 $(basename "$f" .json)"
						fi
					done
				fi
			fi
		fi

		if [ -n "$(jobs_with_state pending | head -1)" ]; then
			QUERY_STRING="op=qworker" "$CGI" >/dev/null 2>&1
		fi
	fi
	sleep 20
done
