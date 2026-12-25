#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PvPGN Diablo II 自定义服务器网关设置脚本（Linux / Windows）

由 LuCI 生成，服务器地址、端口和网关名称已经写入本脚本。
运行环境：
- Linux / Wine / Proton / Box64：直接修改 Wine 前缀的 user.reg，修改前自动备份；
- Windows：直接修改当前用户的 HKCU 注册表项（无需 Wine）。

设置内容：
  HKCU\\Software\\Battle.net\\Configuration
    "Diablo II Battle.net gateways" (REG_MULTI_SZ)
  HKCU\\Software\\Blizzard Entertainment\\Diablo II
    "BNETIP" (REG_SZ)

用法：
  Linux:   python3 pvpgn-d2-gateway.py [--prefix <Wine前缀>] [--force]
           WINEPREFIX=/path/to/prefix python3 pvpgn-d2-gateway.py
  Windows: python pvpgn-d2-gateway.py [--force]
  请先完全退出 Diablo II（Game.exe）后再运行；--force 可跳过运行检查。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time

SERVER_IP = "@@IP@@"
SERVER_PORT = "@@PORT@@"
GATEWAY_NAME = "@@NAME@@"
TIMEZONE = "1"


def _safe_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def is_game_running():
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq Game.exe"],
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            txt = out.decode("mbcs", errors="replace")
            return bool(re.search(r'(?im)^"Game\.exe"', txt))
        except Exception:
            return False
    try:
        if shutil.which("pgrep"):
            return subprocess.run(["pgrep", "-x", "Game.exe"],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        pass
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                comm = open("/proc/%s/comm" % pid, "rb").read().strip()
            except OSError:
                continue
            if comm == b"Game.exe":
                return True
    except Exception:
        pass
    return False


def _prefix_has_d2(prefix):
    for sub in ("drive_c/Program Files/Diablo II/Game.exe",
                "drive_c/Program Files (x86)/Diablo II/Game.exe",
                "drive_c/Diablo II/Game.exe"):
        if os.path.isfile(os.path.join(prefix, sub)):
            return True
    return False


def find_wine_prefix(explicit):
    if explicit:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(explicit)))
    env = os.environ.get("WINEPREFIX")
    if env:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(env)))
    home = os.path.expanduser("~")
    for cand in (os.path.join(home, ".wine-d2"), os.path.join(home, ".wine")):
        if os.path.isfile(os.path.join(cand, "user.reg")):
            return cand
    roots = [
        os.path.join(home, ".local/share/Steam/steamapps/compatdata"),
        os.path.join(home, ".steam/steam/steamapps/compatdata"),
        os.path.join(home, ".steam/root/steamapps/compatdata"),
    ]
    found = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            pfx = os.path.join(root, name, "pfx")
            if os.path.isfile(os.path.join(pfx, "user.reg")) and _prefix_has_d2(pfx):
                if pfx not in found:
                    found.append(pfx)
    if found:
        return found[0]
    return None


def _multisz_hex(lines):
    data = bytearray()
    for s in lines:
        data += s.encode("utf-16-le") + b"\x00\x00"
    data += b"\x00\x00"
    return "hex(7):" + ",".join("%02x" % b for b in data)


def _find_section(text, section):
    variants = [section]
    if "\\\\" in section:
        variants.append(section.replace("\\\\", "\\"))
    for sec in variants:
        m = re.search(r"^\[" + re.escape(sec) + r"\](?:\s+\d+)?\s*$", text, re.M)
        if not m:
            continue
        start = m.end() + 1
        m2 = re.search(r"^\[", text[start:], re.M)
        end = start + m2.start() if m2 else len(text)
        return m.start(), start, end
    return None


def _set_reg_text_value(text, section, name, valueline, now=None):
    now = int(now if now is not None else time.time())
    found = _find_section(text, section)
    if found is None:
        if not text.endswith("\n"):
            text += "\n"
        text += "\n[%s] %d\n\"%s\"=%s\n" % (section, now, name, valueline)
        return text
    mstart, start, end = found
    text = text[:mstart] + "[%s] %d\n" % (section, now) + text[start:]
    start = text.find("\n", mstart) + 1
    m2 = re.search(r"^\[", text[start:], re.M)
    end = start + m2.start() if m2 else len(text)
    body = text[start:end]
    lines = body.split("\n")
    out, i, replaced = [], 0, False
    pat = re.compile(r'^"%s"=' % re.escape(name))
    while i < len(lines):
        ln = lines[i]
        if pat.match(ln):
            out.append('"%s"=%s' % (name, valueline))
            replaced = True
            while ln.endswith("\\") and i + 1 < len(lines):
                i += 1
                ln = lines[i]
            i += 1
            continue
        out.append(ln)
        i += 1
    if not replaced:
        while out and out[-1] == "":
            out.pop()
        out.append('"%s"=%s' % (name, valueline))
        out.append("")
    text = text[:start] + "\n".join(out) + text[end:]
    return text


def apply_wine(prefix, host, name):
    reg = os.path.join(prefix, "user.reg")
    if not os.path.isfile(reg):
        print("错误：找不到 Wine 注册表文件：%s" % reg)
        print("请用 --prefix 指定正确的 Wine 前缀（或设置 WINEPREFIX）。")
        return 1
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = reg + ".bak.pvpgn-" + stamp
    try:
        shutil.copy2(reg, backup)
    except OSError as e:
        print("错误：无法备份 Wine 注册表：%s" % e)
        return 1
    try:
        with open(reg, "r", encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
        text = _set_reg_text_value(
            text, r"Software\\Battle.net\\Configuration",
            "Diablo II Battle.net gateways",
            _multisz_hex(["1001", "01", host, TIMEZONE, name]))
        text = _set_reg_text_value(
            text, r"Software\\Blizzard Entertainment\\Diablo II",
            "BNETIP", '"%s"' % host)
        mode = os.stat(reg).st_mode
        tmp = reg + ".pvpgn.tmp"
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, reg)
    except Exception as e:
        print("错误：写入 Wine 注册表失败：%s" % e)
        return 1
    print("已成功设置 Diablo II 自定义服务器：")
    print("  服务器: %s:%s" % (host, SERVER_PORT))
    print("  网关名称: %s" % name)
    print("  Wine 前缀: %s" % prefix)
    print("  注册表备份: %s" % backup)
    print("启动 Diablo II 后选择 Battle.net，即可看到并选择这个网关。")
    return 0


def apply_windows(host, name):
    try:
        import winreg
    except ImportError:
        print("错误：当前 Python 缺少 winreg 模块，无法修改 Windows 注册表。")
        return 1
    specs = [
        (r"Software\Battle.net\Configuration", "Diablo II Battle.net gateways",
         winreg.REG_MULTI_SZ, ["1001", "01", host, TIMEZONE, name]),
        (r"Software\Blizzard Entertainment\Diablo II", "BNETIP",
         winreg.REG_SZ, host),
    ]
    views = [("默认", 0)]
    flag32 = getattr(winreg, "KEY_WOW64_32KEY", 0)
    if flag32:
        views.append(("32位(Wow6432)", flag32))
    errors = []
    any_ok = False
    for subkey, valuename, typ, value in specs:
        wrote = False
        for label, flag in views:
            try:
                key = winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, subkey, 0,
                    winreg.KEY_SET_VALUE | winreg.KEY_CREATE_SUB_KEY | flag)
                try:
                    winreg.SetValueEx(key, valuename, 0, typ, value)
                finally:
                    winreg.CloseKey(key)
                wrote = True
                any_ok = True
            except OSError as e:
                errors.append("%s %s\\%s: %s" % (label, subkey, valuename, e))
        if not wrote:
            print("错误：无法写入注册表项 HKCU\\%s\\%s" % (subkey, valuename))
    for e in errors:
        print("警告：部分注册表视图写入失败：%s" % e)
    if not any_ok:
        return 1
    print("已成功设置 Diablo II 自定义服务器（Windows 当前用户）：")
    print("  服务器: %s:%s" % (host, SERVER_PORT))
    print("  网关名称: %s" % name)
    print("  已写入 HKCU\\Software\\Battle.net\\Configuration -> Diablo II Battle.net gateways")
    print("  已写入 HKCU\\Software\\Blizzard Entertainment\\Diablo II -> BNETIP")
    print("启动 Diablo II 后选择 Battle.net，即可看到并选择这个网关。")
    return 0


def main():
    _safe_stdio()
    ap = argparse.ArgumentParser(
        description="PvPGN Diablo II 自定义服务器网关设置脚本（Linux/Wine 与 Windows）")
    ap.add_argument("--prefix", help="Wine 前缀目录（仅 Linux/Wine 使用；默认 ~/.wine-d2 或 ~/.wine）")
    ap.add_argument("--force", action="store_true", help="即使检测到 Game.exe 正在运行也继续")
    args = ap.parse_args()
    if str(SERVER_PORT) != "6112":
        print("提示：PvPGN bnetd 当前端口为 %s；Diablo II 网关通常使用 6112 端口。" % SERVER_PORT,
              file=sys.stderr)
    if not args.force and is_game_running():
        print("检测到 Diablo II (Game.exe) 正在运行。", file=sys.stderr)
        print("请先完全退出游戏后再运行本脚本；如果确定要继续，可加 --force 参数。", file=sys.stderr)
        return 1
    if os.name == "nt":
        if args.prefix:
            print("提示：Windows 下不需要 --prefix，将直接修改当前用户注册表。")
        return apply_windows(SERVER_IP, GATEWAY_NAME)
    prefix = find_wine_prefix(args.prefix)
    if not prefix:
        print("错误：没有找到 Wine/D2 前缀（~/.wine-d2、~/.wine 或含 Diablo II 的 Steam 前缀）。",
              file=sys.stderr)
        print("请用 --prefix 指定前缀目录（例如 Steam/Proton 的 compatdata/<AppID>/pfx）。",
              file=sys.stderr)
        return 1
    return apply_wine(prefix, SERVER_IP, GATEWAY_NAME)


if __name__ == "__main__":
    sys.exit(main())
