# d2gs-pvpgn

Native Diablo II 1.14d game server for PvPGN on OpenWrt (aarch64 musl).

- Binary: `/usr/sbin/d2gs-pvpgn` (stripped, built entirely from vendored source
  in this package with the OpenWrt aarch64 toolchain; no prebuilt binary)
- Vendored engine: `src/redivivus-src.tar.xz` (jaenster/redivivus commit
  `8034b5ffd37b12c6913d411106a3732ff0a914fb`, full source tree)
- Host source: `src/d2gs_pvpgn.c`
- Build patches:
  - `patches/001-cmake-3.21-compat.patch` — lower CMake requirement to the
    OpenWrt host CMake 3.21 and skip `$<LINK_GROUP>` on CMake < 3.24
  - `patches/002-musl-execinfo.patch` — guard glibc-only `<execinfo.h>` so the
    engine builds against OpenWrt musl
- Init: `/etc/init.d/d2gs-pvpgn` (procd, starts after `pvpgn`, respawns on crash)
- Config: `/etc/config/d2gs-pvpgn`
- Default MPQ dir: `/opt/pvpgn/d2data` (requires `d2data.mpq`, `d2exp.mpq`,
  `patch_d2.mpq`; installed by the companion `d2data-pvpgn` package from
  `package/games/d2data-pvpgn/files/`, so a firmware reflash keeps them)
- Reads `pvpgn.main.d2gs_list`, `d2cs_port`, `d2dbs_port`, `realm_name` from
  `/etc/config/pvpgn`, so the game server connects to the local d2cs/d2dbs.
- Log: `/opt/pvpgn/d2gs.log`

The host is also installed at `/usr/share/d2gs-pvpgn/d2gs_pvpgn.c` for reference.
SIGTERM wakes the d2cs/d2dbs worker threads and exits cleanly (`stop` works
without kill -9).
