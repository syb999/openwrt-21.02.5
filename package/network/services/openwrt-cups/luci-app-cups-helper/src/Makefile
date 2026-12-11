# pwg2pbm - CUPS/PWG raster -> PBM，给 zjs-smart 用
# 由 luci.mk 以 `make -C src clean compile` / `install` 调用（TARGET_CC 等由 package.mk 导出）

CC ?= gcc
CFLAGS ?= -O2 -Wall
CPPFLAGS += -I$(STAGING_DIR)/usr/include
LDFLAGS += -L$(STAGING_DIR)/usr/lib
LIBS := -lcups

all: compile

compile: pwg2pbm

pwg2pbm: pwg2pbm.c
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ $< $(LDFLAGS) $(LIBS)

install: pwg2pbm
	install -d -m0755 $(DESTDIR)/usr/bin
	install -m0755 pwg2pbm $(DESTDIR)/usr/bin/pwg2pbm

clean:
	rm -f pwg2pbm
