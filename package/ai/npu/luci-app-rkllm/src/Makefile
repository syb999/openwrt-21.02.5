# C agent framework + plugins for luci-app-rkllm
# 从 luci-app-llama 移植：路径/模型改为 rkllm，插件按 PORTING.md 逐个加入

CC      ?= gcc
CFLAGS  := -O2 -Wall -Wextra -fPIC -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0
LDFLAGS ?= -ldl

# 第一批：不依赖 NPU 模型/训练工具的插件
PLUGINS := sys net owrt sysmon math table batch jsonq curl netcap image doc music video voice browser

all: agent cgi mediad desub_fill desub_shot $(PLUGINS:%=plugins/%.so)
compile: all

WRAP := -Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=strdup,--wrap=free

desub_fill: desub_fill.c
	$(CC) $(CFLAGS) -o $@ desub_fill.c $(LDFLAGS)

mediad: media.c
	$(CC) $(CFLAGS) -o $@ media.c $(LDFLAGS)

desub_shot: desub_shot.c
	$(CC) $(CFLAGS) -o $@ desub_shot.c $(LDFLAGS)

agent: agent.c json.c memcheck.c plugin.h json.h
	$(CC) $(CFLAGS) -o $@ agent.c json.c memcheck.c -lm $(WRAP) $(LDFLAGS)

cgi: cgi.c json.c json.h plugin.h
	$(CC) $(CFLAGS) -o $@ cgi.c json.c $(LDFLAGS)

plugins/doc.so: py_write.h plugins/doc_read.inc
plugins/browser.so: py_browse.h
plugins/music.so: plugins/music_sheet.inc
plugins/jsonq.so: plugins/json_table.inc
plugins/%.so: plugins/%.c plugin.h
	$(CC) $(CFLAGS) -I. -shared -o $@ $< -lz -lm $(LDFLAGS)

install: all
	install -d $(DESTDIR)/opt/rkllm/agent/plugins
	install -d $(DESTDIR)/www/cgi-bin
	install -m 755 agent $(DESTDIR)/opt/rkllm/agent/agent-c
	install -m 755 cgi $(DESTDIR)/www/cgi-bin/rkllm_agent
	install -m 755 $(PLUGINS:%=plugins/%.so) $(DESTDIR)/opt/rkllm/agent/plugins/
	install -m 755 desub_fill $(DESTDIR)/opt/rkllm/agent/desub_fill
	install -m 755 mediad $(DESTDIR)/opt/rkllm/agent/mediad
	install -m 755 desub_shot $(DESTDIR)/opt/rkllm/agent/desub_shot
	install -m 755 memstat.sh $(DESTDIR)/opt/rkllm/agent/memstat.sh
	install -m 755 demoire.py $(DESTDIR)/opt/rkllm/agent/demoire.py
	install -m 755 curl_loop.py $(DESTDIR)/opt/rkllm/agent/curl_loop.py
	install -m 755 meeting_minutes.py $(DESTDIR)/opt/rkllm/agent/meeting_minutes.py
	install -m 755 minutes_run.sh $(DESTDIR)/opt/rkllm/agent/minutes_run.sh
	install -m 755 archive_outputs.sh $(DESTDIR)/opt/rkllm/agent/archive_outputs.sh

clean:
	rm -f agent cgi mediad desub_fill desub_shot $(PLUGINS:%=plugins/%.so)

.PHONY: all compile install clean
