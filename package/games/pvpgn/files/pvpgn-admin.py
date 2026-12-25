#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PvPGN helper for OpenWrt/LuCI.

Manages the plain-file account storage, Diablo II closed-realm character
files, and renders the PvPGN config files from /etc/config/pvpgn.
"""
import errno
import glob
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

CONF_DIR = "/etc/pvpgn"
DATA_DIR = "/opt/pvpgn"
USERS_DIR = os.path.join(DATA_DIR, "users")
CHARINFO_DIR = os.path.join(DATA_DIR, "charinfo")
CHARSAVE_DIR = os.path.join(DATA_DIR, "charsave")
FILES_DIR = os.path.join(DATA_DIR, "files")
NEWBIE = os.path.join(FILES_DIR, "newbie.save")

K_USER = "BNET\\acct\\username"
K_UID = "BNET\\acct\\userid"
K_PASS = "BNET\\acct\\passhash1"
K_CTIME = "BNET\\acct\\ctime"
K_EMAIL = "BNET\\acct\\email"
K_ADMIN = "BNET\\auth\\admin"
K_LOCK = "BNET\\auth\\lock"
K_GROUPS = "BNET\\auth\\command_groups"
K_LAST = "BNET\\acct\\lastlogin_time"

ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9_\[\]\-]{2,15}$")
CHAR_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z_.\-]{1,14}$")
CLASS_NAMES = ["Amazon", "Sorceress", "Necromancer", "Paladin",
               "Barbarian", "Druid", "Assassin"]

D2_INIT = 0x01
D2_EXPANSION = 0x20
D2_LADDER = 0x40
D2_HARDCORE = 0x04
D2_DEAD = 0x08
D2_INIT_MASK = D2_INIT | D2_EXPANSION | D2_LADDER | D2_HARDCORE


def out(obj, rc=0):
    print(json.dumps(obj, ensure_ascii=False))
    return rc


def die(msg):
    out({"ok": False, "error": msg}, 1)
    sys.exit(1)


def uci(key, default=""):
    try:
        v = subprocess.check_output(["uci", "-q", "get", "pvpgn.main." + key],
                                    stderr=subprocess.DEVNULL)
        v = v.decode("utf-8", "replace").strip()
        return v if v != "" else default
    except Exception:
        return default


def uci_bool(key, default=True):
    v = uci(key, "1" if default else "0").lower()
    return v not in ("0", "false", "no", "off", "disabled")


def ensure_dirs():
    for d in (USERS_DIR, os.path.join(DATA_DIR, "clans"),
              os.path.join(DATA_DIR, "teams"), FILES_DIR,
              os.path.join(DATA_DIR, "bnmail"),
              os.path.join(DATA_DIR, "reports"),
              os.path.join(DATA_DIR, "chanlogs"),
              os.path.join(DATA_DIR, "userlogs"),
              os.path.join(DATA_DIR, "ladders"),
              os.path.join(DATA_DIR, "status"),
              CHARINFO_DIR, CHARSAVE_DIR,
              os.path.join(DATA_DIR, "bak", "charinfo"),
              os.path.join(DATA_DIR, "bak", "charsave")):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass


def detect_realm_ip():
    ip = uci("realm_ip", "").strip()
    if ip:
        return ip
    try:
        s = subprocess.check_output(["ip", "-4", "route", "get", "1.1.1.1"],
                                    stderr=subprocess.DEVNULL).decode()
        m = re.search(r"\bsrc\s+([0-9.]+)", s)
        if m:
            return m.group(1)
    except Exception:
        pass
    try:
        ip = subprocess.check_output(["uci", "-q", "get", "network.lan.ipaddr"],
                                     stderr=subprocess.DEVNULL).decode().strip()
        ip = ip.split("/")[0]
        if ip:
            return ip
    except Exception:
        pass
    return "127.0.0.1"


# ---------------------------------------------------------------------------
# account files (plain storage: "key"="value", keys use escaped backslashes)
# ---------------------------------------------------------------------------

LINE_RE = re.compile(r'^\s*"((?:\\.|[^"\\])*)"\s*=\s*"((?:\\.|[^"\\])*)"')


def unesc(s):
    return s.replace('\\"', '"').replace("\\\\", "\\")


def esc(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def read_account_file(path):
    attrs = {}
    order = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = LINE_RE.match(line)
                if not m:
                    continue
                k, v = unesc(m.group(1)), unesc(m.group(2))
                if k not in attrs:
                    order.append(k)
                attrs[k] = v
    except OSError:
        return None, []
    return attrs, order


def write_account_file(path, attrs, order=None):
    keys = list(order or [])
    for k in attrs:
        if k not in keys:
            keys.append(k)
    tmp = path + ".tmp.%d" % os.getpid()
    os.makedirs(USERS_DIR, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        for k in keys:
            if k in attrs and attrs[k] is not None:
                f.write('"%s"="%s"\n' % (esc(k), esc(str(attrs[k]))))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def account_path(name):
    """Find an account file by username (case-insensitive)."""
    name = (name or "").strip()
    if not name:
        return None
    if os.path.sep in name or ".." in name:
        return None
    low = name.lower()
    cand = os.path.join(USERS_DIR, low)
    if os.path.isfile(cand):
        return cand
    for fp in glob.glob(os.path.join(USERS_DIR, "*")):
        if not os.path.isfile(fp):
            continue
        attrs, _ = read_account_file(fp)
        if attrs and attrs.get(K_USER, "").lower() == low:
            return fp
    return None


def load_default_attrs():
    path = os.path.join(CONF_DIR, "bnetd_default_user.plain")
    attrs, order = read_account_file(path)
    if not attrs:
        attrs = {}
        order = []
    # Drop the template identity values; they are overwritten per account.
    for k in (K_USER, K_UID, K_PASS):
        attrs.pop(k, None)
        if k in order:
            order.remove(k)
    return attrs, order


def all_accounts():
    res = []
    for fp in sorted(glob.glob(os.path.join(USERS_DIR, "*"))):
        if not os.path.isfile(fp):
            continue
        attrs, _ = read_account_file(fp)
        if not attrs:
            continue
        u = attrs.get(K_USER, "")
        if not u:
            continue
        try:
            uid = int(attrs.get(K_UID, "0"))
        except ValueError:
            uid = 0
        if uid == 0 and u == "bnetd_default_user":
            continue
        res.append({"file": fp, "attrs": attrs, "username": u, "uid": uid})
    return res


def account_public(a):
    attrs = a["attrs"]
    u = a["username"].lower()
    chars = 0
    cdir = os.path.join(CHARINFO_DIR, u)
    if os.path.isdir(cdir):
        chars = len([x for x in os.listdir(cdir) if os.path.isfile(os.path.join(cdir, x))])
    return {
        "username": a["username"],
        "uid": a["uid"],
        "admin": attrs.get(K_ADMIN, "false").lower() == "true",
        "locked": attrs.get(K_LOCK, "false").lower() == "true",
        "email": attrs.get(K_EMAIL, ""),
        "ctime": attrs.get(K_CTIME, ""),
        "lastlogin": attrs.get(K_LAST, ""),
        "characters": chars,
    }


def hash_password(password):
    if password is None or password == "":
        die("密码不能为空")
    if len(password) > 12:
        die("密码太长（Battle.net 客户端最多 12 个字符）")
    try:
        r = subprocess.run(["/usr/bin/bnpass", "--", password],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=10)
    except Exception as e:
        die("无法运行 bnpass: %s" % e)
    if r.returncode != 0:
        die("bnpass 执行失败: %s" % r.stderr.decode("utf-8", "replace").strip())
    s = r.stdout.decode("utf-8", "replace")
    m = re.search(r'"\s*=\s*"([0-9a-fA-F]{40})"', s)
    if not m:
        m = re.search(r'([0-9a-fA-F]{40})', s)
    if not m:
        die("无法解析 bnpass 输出")
    return m.group(1).lower()


def _pvpgn_pids():
    out = []
    for n in ("bnetd", "d2cs", "d2dbs"):
        try:
            pids = subprocess.check_output(["pidof", n], stderr=subprocess.DEVNULL).decode().split()
            out.extend([int(x) for x in pids if x.isdigit()])
        except Exception:
            pass
    return out


def service_running():
    try:
        return subprocess.call("pidof bnetd >/dev/null 2>&1", shell=True) == 0
    except Exception:
        return False


def stop_before_edit():
    """bnetd writes its in-memory accounts on shutdown; stop it first so our
    file edits are not overwritten by a stale copy."""
    was = service_running()
    if not was:
        return False
    if os.path.exists("/etc/init.d/pvpgn"):
        try:
            subprocess.run(["/etc/init.d/pvpgn", "stop"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
        except Exception:
            pass
    for _ in range(50):
        if not _pvpgn_pids():
            break
        time.sleep(0.2)
    else:
        try:
            subprocess.call(["killall", "-9", "bnetd", "d2cs", "d2dbs"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    return True


def resume_after_edit(was):
    if was and os.path.exists("/etc/init.d/pvpgn"):
        try:
            subprocess.run(["/etc/init.d/pvpgn", "start"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
        except Exception:
            pass


def cmd_accounts_list(_args):
    items = [account_public(a) for a in all_accounts()]
    items.sort(key=lambda x: x["username"].lower())
    return out({"ok": True, "accounts": items})


def cmd_account_create(args):
    username = (args.get("username") or "").strip()
    password = args.get("password") or ""
    if not ACCOUNT_NAME_RE.match(username):
        die("账号名只能是 2~15 位字母/数字/_-[]")
    username = username.lower()
    if account_path(username):
        die("账号已存在: %s" % username)
    attrs, order = load_default_attrs()
    nums = [a["uid"] for a in all_accounts()]
    uid = (max(nums) if nums else 0) + 1
    attrs[K_USER] = username
    attrs[K_UID] = str(uid)
    attrs[K_PASS] = hash_password(password)
    attrs[K_CTIME] = str(int(time.time()))
    attrs["BNET\\auth\\normallogin"] = "true"
    attrs["BNET\\auth\\botlogin"] = "true"
    admin = args.get("admin") in ("1", "true", "yes", "on")
    attrs[K_ADMIN] = "true" if admin else "false"
    attrs[K_GROUPS] = "255" if admin else "1"
    attrs[K_LOCK] = "false"
    if args.get("email"):
        attrs[K_EMAIL] = args["email"]
    path = os.path.join(USERS_DIR, username)
    was = stop_before_edit()
    write_account_file(path, attrs, order)
    resume_after_edit(was)
    return out({"ok": True, "username": username, "uid": uid, "admin": admin})


def _get_existing(username):
    p = account_path(username)
    if not p:
        die("账号不存在: %s" % username)
    attrs, order = read_account_file(p)
    return p, attrs, order


def cmd_account_setpass(args):
    p, attrs, order = _get_existing(args.get("username"))
    attrs[K_PASS] = hash_password(args.get("password") or "")
    # Drop W3 SRP credentials so the account falls back to passhash1.
    attrs.pop("BNET\\acct\\salt", None)
    attrs.pop("BNET\\acct\\verifier", None)
    was = stop_before_edit()
    write_account_file(p, attrs, order)
    resume_after_edit(was)
    return out({"ok": True})


def cmd_account_setadmin(args):
    p, attrs, order = _get_existing(args.get("username"))
    admin = args.get("admin") in ("1", "true", "yes", "on")
    attrs[K_ADMIN] = "true" if admin else "false"
    attrs[K_GROUPS] = "255" if admin else "1"
    was = stop_before_edit()
    write_account_file(p, attrs, order)
    resume_after_edit(was)
    return out({"ok": True, "admin": admin})


def cmd_account_setlock(args):
    p, attrs, order = _get_existing(args.get("username"))
    locked = args.get("lock") in ("1", "true", "yes", "on")
    attrs[K_LOCK] = "true" if locked else "false"
    if locked:
        attrs["BNET\\auth\\lockreason"] = args.get("reason") or "locked by admin"
        attrs["BNET\\auth\\lockby"] = "luci"
        attrs["BNET\\auth\\locktime"] = "0"
    else:
        attrs.pop("BNET\\auth\\lockreason", None)
        attrs.pop("BNET\\auth\\lockby", None)
        attrs.pop("BNET\\auth\\locktime", None)
    was = stop_before_edit()
    write_account_file(p, attrs, order)
    resume_after_edit(was)
    return out({"ok": True, "locked": locked})


def cmd_account_delete(args):
    p, attrs, order = _get_existing(args.get("username"))
    uname = attrs.get(K_USER, "").lower()
    was = stop_before_edit()
    try:
        os.remove(p)
    except OSError as e:
        die("删除账号文件失败: %s" % e)
    # Remove this account's D2 characters and the shared charsave files too.
    cdir = os.path.join(CHARINFO_DIR, uname)
    if os.path.isdir(cdir):
        for fp in glob.glob(os.path.join(cdir, "*")):
            try:
                cname = os.path.basename(fp).lower()
                os.remove(fp)
                for base in (CHARSAVE_DIR,
                             os.path.join(DATA_DIR, "bak", "charsave")):
                    sp = os.path.join(base, cname)
                    if os.path.isfile(sp):
                        os.remove(sp)
            except OSError:
                pass
        try:
            os.rmdir(cdir)
        except OSError:
            pass
    resume_after_edit(was)
    return out({"ok": True})


# ---------------------------------------------------------------------------
# Diablo II closed-realm character files (d2cs charinfo + charsave)
# ---------------------------------------------------------------------------

def _read_exact(path):
    with open(path, "rb") as f:
        return f.read()


def parse_charinfo(data):
    if len(data) < 192:
        return None
    magic, ver, ctime, ltime, _csum, playtime = struct.unpack_from("<6I", data, 0)
    if magic != 0x12345678 or ver != 0x00010000:
        return None
    def cstr(b):
        return b.split(b"\0", 1)[0].decode("utf-8", "replace")
    cname = cstr(data[48:64])
    acct = cstr(data[64:80])
    realm = cstr(data[80:112])
    exp, status, level, cls = struct.unpack_from("<4I", data, 176)
    return {
        "name": cname,
        "account": acct,
        "realm": realm,
        "level": level,
        "class": cls,
        "class_name": CLASS_NAMES[cls] if 0 <= cls < len(CLASS_NAMES) else "?",
        "experience": exp,
        "status": status,
        "expansion": bool(status & D2_EXPANSION),
        "hardcore": bool(status & D2_HARDCORE),
        "ladder": bool(status & D2_LADDER),
        "dead": bool(status & D2_DEAD),
        "ctime": ctime,
        "last_time": ltime,
        "playtime": playtime,
    }


def account_chars_dir(account):
    return os.path.join(CHARINFO_DIR, (account or "").lower())


def list_chars(account=None):
    res = []
    accounts = [account.lower()] if account else [a["username"].lower() for a in all_accounts()]
    for acct in accounts:
        cdir = os.path.join(CHARINFO_DIR, acct)
        if not os.path.isdir(cdir):
            continue
        for fp in sorted(glob.glob(os.path.join(cdir, "*"))):
            if not os.path.isfile(fp):
                continue
            try:
                data = _read_exact(fp)
            except OSError:
                continue
            info = parse_charinfo(data)
            if not info:
                continue
            info["file"] = os.path.basename(fp)
            info["account"] = acct
            info.update(inspect_save(os.path.join(CHARSAVE_DIR, info["name"].lower()), info))
            res.append(info)
    return res


D2_STAT_NAMES = {
    0: "strength", 1: "energy", 2: "dexterity", 3: "vitality",
    4: "statpoints", 5: "skillpoints",
    6: "life", 7: "maxlife", 8: "mana", 9: "maxmana",
    10: "stamina", 11: "maxstamina",
    12: "level", 13: "experience", 14: "gold", 15: "stashgold",
}
D2_STAT_IDS = {v: k for k, v in D2_STAT_NAMES.items()}
D2_STAT_WIDTHS = {
    0: 10, 1: 10, 2: 10, 3: 10, 4: 10, 5: 8,
    6: 21, 7: 21, 8: 21, 9: 21, 10: 21, 11: 21,
    12: 7, 13: 32, 14: 25, 15: 25,
}
D2_VITAL_IDS = (6, 7, 8, 9, 10, 11)
D2_FLAG_FIELDS = [
    (0, 0, "strength"), (0, 1, "energy"), (0, 2, "dexterity"), (0, 3, "vitality"),
    (0, 4, "statpoints"), (0, 5, "skillpoints"), (0, 6, "life"), (0, 7, "maxlife"),
    (1, 0, "mana"), (1, 1, "maxmana"), (1, 2, "stamina"), (1, 3, "maxstamina"),
    (1, 4, "level"), (1, 5, "experience"), (1, 6, "gold"), (1, 7, "stashgold"),
]
D2_STAT_LIMITS = {
    "strength": 1023, "energy": 1023, "dexterity": 1023, "vitality": 1023,
    "statpoints": 1023, "skillpoints": 255,
    "life": 8191, "maxlife": 8191, "mana": 8191, "maxmana": 8191,
    "stamina": 8191, "maxstamina": 8191,
    "experience": 0xffffffff, "gold": 0x1ffffff, "stashgold": 0x1ffffff,
}
# starting attributes per class: (str, energy, dex, vit, life, mana, stamina)
D2_CLASS_BASE = {
    0: (20, 15, 25, 20, 50, 15, 84),   # Amazon
    1: (10, 35, 25, 10, 40, 35, 74),   # Sorceress
    2: (15, 25, 25, 15, 45, 25, 79),   # Necromancer
    3: (25, 15, 20, 25, 55, 15, 89),   # Paladin
    4: (30, 10, 20, 25, 55, 10, 92),   # Barbarian
    5: (15, 20, 20, 25, 55, 20, 84),   # Druid
    6: (20, 25, 20, 20, 50, 25, 95),   # Assassin
}


def d2_default_stats(chclass, level=1):
    level = max(1, min(99, int(level or 1)))
    base = D2_CLASS_BASE.get(chclass, D2_CLASS_BASE[0])
    s = {
        "strength": base[0], "energy": base[1], "dexterity": base[2],
        "vitality": base[3],
        "statpoints": 5 * (level - 1), "skillpoints": max(0, level - 1),
        "life": base[4], "maxlife": base[4],
        "mana": base[5], "maxmana": base[5],
        "stamina": base[6], "maxstamina": base[6],
        "level": level, "experience": 0, "gold": 0, "stashgold": 0,
    }
    return s


def _d2_version(buf):
    return struct.unpack_from("<I", buf, 4)[0] if len(buf) >= 8 else 0


def _bits_get(buf, bitpos, nbits):
    v = 0
    for i in range(nbits):
        p = bitpos + i
        if (buf[p >> 3] >> (p & 7)) & 1:
            v |= 1 << i
    return v


def _parse_modern_stats(buf):
    if len(buf) < 0x2FF or buf[0x2FD:0x2FF] != b"gf":
        return None
    pos = 0x2FF * 8
    ids = {}
    total_bits = len(buf) * 8
    while True:
        if pos + 9 > total_bits:
            raise ValueError("属性位流截断")
        sid = _bits_get(buf, pos, 9)
        pos += 9
        if sid >= 0x1FF:
            break
        if sid not in D2_STAT_WIDTHS:
            raise ValueError("未知属性 ID %d" % sid)
        w = D2_STAT_WIDTHS[sid]
        if pos + w > total_bits:
            raise ValueError("属性数据截断")
        ids[sid] = _bits_get(buf, pos, w)
        pos += w
    end = (pos + 7) // 8
    return ids, end


def _parse_flag_stats(buf, tag_off, has_pad):
    if len(buf) < tag_off + 4 or buf[tag_off:tag_off + 2] != b"gf":
        return None
    f1 = buf[tag_off + 2]
    f2 = buf[tag_off + 3]
    p = tag_off + 4 + (1 if has_pad else 0)
    flags = [f1, f2]
    ids = {}
    for which, bit, name in D2_FLAG_FIELDS:
        if flags[which] & (1 << bit):
            if p + 4 > len(buf):
                raise ValueError("属性区截断")
            ids[D2_STAT_IDS[name]] = struct.unpack_from("<I", buf, p)[0]
            p += 4
    return ids, p


def _stat_dict_from_ids(ids):
    res = {}
    for sid, raw in ids.items():
        name = D2_STAT_NAMES.get(sid)
        if not name:
            continue
        if sid in D2_VITAL_IDS:
            raw //= 256
        res[name] = int(raw)
    return res


def _merge_stat_updates(ids, updates):
    for name, val in updates.items():
        sid = D2_STAT_IDS.get(name)
        if sid is None:
            continue
        ids[sid] = int(val) * 256 if sid in D2_VITAL_IDS else int(val)
    return ids


def _recompute_d2s_header(buf):
    if len(buf) >= 0x10 and _d2_version(buf) >= 0x5C:
        struct.pack_into("<I", buf, 0x08, len(buf))
        struct.pack_into("<I", buf, 0x0C, 0)
        struct.pack_into("<I", buf, 0x0C, d2charsave_checksum(buf, 0x0C))


def _write_modern_stats(buf, updates):
    parsed = _parse_modern_stats(buf)
    if not parsed:
        return buf
    ids, end = parsed
    _merge_stat_updates(ids, updates)
    out = bytearray()
    bitpos = 0
    def put(val, nbits):
        nonlocal bitpos
        for i in range(nbits):
            if bitpos % 8 == 0:
                out.append(0)
            if (val >> i) & 1:
                out[bitpos >> 3] |= 1 << (bitpos & 7)
            bitpos += 1
    for sid in sorted(ids):
        if sid not in D2_STAT_WIDTHS:
            continue
        put(sid, 9)
        put(ids[sid] & ((1 << D2_STAT_WIDTHS[sid]) - 1), D2_STAT_WIDTHS[sid])
    put(0x1FF, 9)
    newbuf = bytearray(buf[:0x2FF]) + out + bytearray(buf[end:])
    _recompute_d2s_header(newbuf)
    return bytes(newbuf)


def _write_flag_stats(buf, tag_off, has_pad, updates):
    parsed = _parse_flag_stats(buf, tag_off, has_pad)
    if not parsed:
        return buf
    ids, end = parsed
    _merge_stat_updates(ids, updates)
    f1 = f2 = 0
    for which, bit, name in D2_FLAG_FIELDS:
        if D2_STAT_IDS[name] in ids:
            if which == 0:
                f1 |= 1 << bit
            else:
                f2 |= 1 << bit
    body = bytes([f1, f2]) + (b"\0" if has_pad else b"")
    for _which, _bit, name in D2_FLAG_FIELDS:
        sid = D2_STAT_IDS[name]
        if sid in ids:
            body += struct.pack("<I", ids[sid] & 0xffffffff)
    newbuf = bytearray(buf[:tag_off + 2]) + body + bytearray(buf[end:])
    _recompute_d2s_header(newbuf)
    return bytes(newbuf)


def _build_legacy_full(stub, stats):
    b = bytearray(stub[:0x82].ljust(0x82, b"\0"))
    # Quests section ("Woo!")
    b += b"Woo!" + struct.pack("<I", 6) + bytes(288)
    # Waypoints section (82 bytes)
    b += b"\x00\x00WS\x01\x00\x00\x00\x50\x00"
    b += b"\x02\x01" + bytes([0x01, 0, 0, 0, 0]) + bytes(17)
    b += b"\x02\x01" + bytes(5) + bytes(17)
    b += b"\x02\x01" + bytes(5) + bytes(17)
    # NPC dialogue section (52 bytes)
    b += b"\x01w4\x00" + bytes(48)
    if len(b) != 0x230:
        raise ValueError("legacy 存档偏移错误: %d" % len(b))
    # Status block ("gf", both flags, pad byte, sixteen dwords)
    b += b"gf" + bytes([0xff, 0xff, 0])
    for _which, _bit, name in D2_FLAG_FIELDS:
        raw = int(stats.get(name, 0))
        sid = D2_STAT_IDS[name]
        if sid in D2_VITAL_IDS:
            raw *= 256
        b += struct.pack("<I", raw & 0xffffffff)
    # Skills ("if" + 30 skill levels)
    b += b"if" + bytes(30)
    # Empty inventory footer (classic layout)
    b += bytes.fromhex("4a4d00004a4d000000000000")
    return bytes(b)


def inspect_save(save_path, info):
    res = {"stats_supported": False, "legacy_stub": False,
           "save_version": 0, "save_size": 0, "stats": {}}
    if not os.path.isfile(save_path):
        return res
    try:
        buf = _read_exact(save_path)
    except OSError:
        return res
    ver = _d2_version(buf)
    res["save_version"] = ver
    res["save_size"] = len(buf)
    has_gf = False
    try:
        if ver >= 0x5C:
            if len(buf) >= 0x2FF and buf[0x2FD:0x2FF] == b"gf":
                has_gf = True
                if ver > 0x5E:
                    parsed = _parse_modern_stats(buf)
                    ids = parsed[0] if parsed else {}
                else:
                    parsed = _parse_flag_stats(buf, 0x2FD, False)
                    ids = parsed[0] if parsed else {}
        else:
            if len(buf) >= 0x232 and buf[0x230:0x232] == b"gf":
                has_gf = True
                parsed = _parse_flag_stats(buf, 0x230, True)
                ids = parsed[0] if parsed else {}
    except Exception:
        ids = {}
        has_gf = False
    if has_gf:
        res["stats_supported"] = True
        res["stats"] = _stat_dict_from_ids(ids)
    elif ver < 0x5C and len(buf) <= 0x82:
        # 1.08 header-only newbie stub: editable, expanded on first save.
        res["stats_supported"] = True
        res["legacy_stub"] = True
        res["stats"] = d2_default_stats(info.get("class", 0), info.get("level", 1))
    return res


def cmd_chars_list(args):
    account = args.get("account") or None
    q = (args.get("q") or "").strip().lower()
    try:
        page = int(args.get("page") or 1)
    except ValueError:
        page = 1
    try:
        per_page = int(args.get("per_page") or 50)
    except ValueError:
        per_page = 50
    if page < 1:
        page = 1
    per_page = max(10, min(200, per_page))
    items = list_chars(account)
    if q:
        items = [c for c in items
                 if q in (c.get("name") or "").lower()
                 or q in (c.get("account") or "").lower()
                 or q in (c.get("class_name") or "").lower()]
    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages
    start = (page - 1) * per_page
    return out({"ok": True,
                "characters": items[start:start + per_page],
                "total": total, "page": page, "pages": pages,
                "per_page": per_page})


def _make_charinfo(account, name, realm, chclass, status, now):
    data = bytearray(192)
    struct.pack_into("<6I", data, 0, 0x12345678, 0x00010000, now, now, 0, 0)
    # bytes 24..47 reserved (zero)
    def put(off, size, text):
        b = text.encode("utf-8", "replace")[:size - 1]
        data[off:off + len(b)] = b
    put(48, 16, name)
    put(64, 16, account)
    put(80, 32, realm)
    # portrait: 34 bytes at 112
    struct.pack_into("<H", data, 112, 0x8084)
    data[114:125] = b"\xff" * 11          # gfx
    data[125] = (chclass + 1) & 0xff      # class (1-based in portrait)
    data[126:137] = b"\xff" * 11          # color
    data[137] = 1                         # level
    data[138] = (status | 0x80) & 0xff    # status with portrait mask
    data[139:142] = b"\x80" * 3           # u1 mask
    data[142] = 1 if (status & D2_LADDER) else 0xff
    data[143:145] = b"\xff" * 2           # u2
    data[146] = 0
    # pad 30 bytes at 146..175 zero
    struct.pack_into("<4I", data, 176, 0, status, 1, chclass)
    return bytes(data)


def d2charsave_checksum(buf, offset):
    cs = 0
    for i, ch in enumerate(buf):
        if offset <= i < offset + 4:
            ch = 0
        if cs & 0x80000000:
            ch += 1
        cs = (cs * 2 + ch) & 0xffffffff
    return cs


def _fill_charsave(template, name, chclass, status):
    buf = bytearray(template)
    if len(buf) < 0x30:
        die("newbie.save 模板损坏")
    ver = struct.unpack_from("<I", buf, 0x04)[0]
    if ver >= 0x5C:
        # 1.10+ d2s layout used by d2charfile.cpp
        off_name, off_status, off_class = 0x14, 0x24, 0x28
        buf[off_name:off_name + 16] = b"\0" * 16
        nb = name.encode("ascii", "replace")[:15]
        buf[off_name:off_name + len(nb)] = nb
        struct.pack_into("<H", buf, off_status, status)
        buf[off_class] = chclass & 0xff
        struct.pack_into("<I", buf, 0x0C, 0)
        csum = d2charsave_checksum(buf, 0x0C)
        struct.pack_into("<I", buf, 0x0C, csum)
    else:
        off_name, off_status, off_class = 0x08, 0x18, 0x22
        buf[off_name:off_name + 16] = b"\0" * 16
        nb = name.encode("ascii", "replace")[:15]
        buf[off_name:off_name + len(nb)] = nb
        struct.pack_into("<H", buf, off_status, status)
        buf[off_class] = chclass & 0xff
    return bytes(buf)


def _write_file_mode(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o644)


def _char_paths(account, name):
    a = account.lower()
    n = name.lower()
    return (os.path.join(CHARINFO_DIR, a, n),
            os.path.join(CHARSAVE_DIR, n))


def cmd_char_create(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    if not account or not account_path(account):
        die("账号不存在: %s" % account)
    if not CHAR_NAME_RE.match(name):
        die("角色名只能是 2~15 位字母（可含 _ . -），且以字母开头，不能含数字")
    try:
        chclass = int(args.get("class", "0"))
    except ValueError:
        chclass = -1
    if chclass < 0 or chclass > 6:
        die("职业编号必须是 0~6")
    try:
        maxchar = int(uci("maxchar", "8"))
    except ValueError:
        maxchar = 8
    existing = list_chars(account)
    if len(existing) >= maxchar:
        die("该账号角色数已达上限 (%d)" % maxchar)
    if any(c["name"].lower() == name.lower() for c in existing):
        die("角色已存在: %s" % name)
    info_path, save_path = _char_paths(account, name)
    if os.path.exists(info_path) or os.path.exists(save_path):
        die("角色存档已存在: %s" % name)
    if not os.path.isfile(NEWBIE):
        die("缺少角色模板 /opt/pvpgn/files/newbie.save")
    status = D2_INIT
    if args.get("expansion") in ("1", "true", "yes", "on"):
        status |= D2_EXPANSION
    if args.get("hardcore") in ("1", "true", "yes", "on"):
        status |= D2_HARDCORE
    if args.get("ladder") in ("1", "true", "yes", "on"):
        status |= D2_LADDER
    status &= D2_INIT_MASK
    status |= D2_INIT
    realm = uci("realm_name", "D2CS")
    now = int(time.time())
    template = _read_exact(NEWBIE)
    save = _fill_charsave(template, name, chclass, status)
    info = _make_charinfo(account, name, realm, chclass, status, now)
    os.makedirs(os.path.dirname(info_path), exist_ok=True)
    _write_file_mode(info_path, info)
    _write_file_mode(save_path, save)
    return out({"ok": True, "account": account, "name": name,
                "class": chclass, "status": status})


def _load_char(account, name):
    info_path, save_path = _char_paths(account, name)
    if not os.path.isfile(info_path):
        die("角色不存在: %s" % name)
    data = _read_exact(info_path)
    info = parse_charinfo(data)
    if not info:
        die("角色信息文件损坏: %s" % info_path)
    return info_path, save_path, data, info


def cmd_char_delete(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    info_path, save_path, _data, _info = _load_char(account, name)
    try:
        os.remove(info_path)
    except OSError as e:
        die("删除角色信息失败: %s" % e)
    if os.path.isfile(save_path):
        try:
            os.remove(save_path)
        except OSError:
            pass
    for base in (os.path.join(DATA_DIR, "bak", "charinfo"),
                 os.path.join(DATA_DIR, "bak", "charsave")):
        for fp in (
            os.path.join(base, account.lower(), name.lower()),
            os.path.join(base, name.lower()),
        ):
            if os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
    return out({"ok": True})


def _arg_int(args, key, lo, hi, label):
    v = args.get(key)
    if v is None or str(v).strip() == "":
        return None
    try:
        n = int(str(v).strip())
    except ValueError:
        die("%s 必须是整数" % label)
    if n < lo or n > hi:
        die("%s 超出范围 (%d~%d)" % (label, lo, hi))
    return n


def cmd_char_update(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    info_path, save_path, data, info = _load_char(account, name)
    newname = (args.get("newname") or "").strip() or info["name"]
    if not CHAR_NAME_RE.match(newname):
        die("新角色名不合法")
    newinfo_path, newsave_path = _char_paths(account, newname)
    if newname.lower() != info["name"].lower() and (
            os.path.exists(newinfo_path) or os.path.exists(newsave_path)):
        die("目标角色名已存在")

    try:
        chclass = int(args.get("class", str(info["class"])))
    except ValueError:
        chclass = -1
    if chclass < 0 or chclass > 6:
        die("职业编号必须是 0~6")

    level_arg = _arg_int(args, "level", 1, 99, "等级")
    updates = {}
    for key, limit in D2_STAT_LIMITS.items():
        val = _arg_int(args, key, 0, limit, key)
        if val is not None:
            updates[key] = val
    if level_arg is not None:
        updates["level"] = level_arg

    def flag(key, old):
        v = args.get(key)
        if v is None:
            return old
        return v in ("1", "true", "yes", "on")

    status = info["status"]
    status = (status & ~D2_EXPANSION) | (D2_EXPANSION if flag("expansion", info["expansion"]) else 0)
    status = (status & ~D2_HARDCORE) | (D2_HARDCORE if flag("hardcore", info["hardcore"]) else 0)
    status = (status & ~D2_LADDER) | (D2_LADDER if flag("ladder", info["ladder"]) else 0)
    status &= (D2_INIT_MASK | D2_DEAD)

    if not os.path.isfile(save_path):
        die("角色存档文件不存在: %s" % save_path)
    save_orig = _read_exact(save_path)
    if len(save_orig) < 0x30:
        die("角色存档文件损坏: %s" % save_path)
    ver = _d2_version(save_orig)
    legacy_stub = (ver < 0x5C and not
                   (len(save_orig) >= 0x232 and save_orig[0x230:0x232] == b"gf"))
    modern_stub = (ver >= 0x5C and not
                   (len(save_orig) >= 0x2FF and save_orig[0x2FD:0x2FF] == b"gf"))
    want_convert = legacy_stub and (level_arg is not None or bool(updates))
    if want_convert:
        # Provide a real stats section and let the game load the character
        # instead of treating it as a freshly-created ignore-me stub.
        status &= ~D2_INIT
    if modern_stub and any(k != "level" for k in updates):
        die("当前存档是 1.10+ 未游玩存根（没有属性区），只能修改等级/职业/名字/标记；"
            "请先用完整存档模板，或进入游戏保存一次")
    final_level = level_arg if level_arg is not None else info["level"]
    final_exp = updates.get("experience", info["experience"])

    # Update charinfo in its existing buffer, preserving creation time.
    now = int(time.time())
    newdata = bytearray(data)
    newdata[48:64] = b"\0" * 16
    nb = newname.encode("utf-8", "replace")[:15]
    newdata[48:48 + len(nb)] = nb
    struct.pack_into("<I", newdata, 12, now)       # last_time
    struct.pack_into("<4I", newdata, 176,
                     final_exp if isinstance(final_exp, int) else 0,
                     status, final_level, chclass)
    newdata[125] = (chclass + 1) & 0xff
    newdata[137] = final_level & 0xff
    newdata[138] = (status | 0x80) & 0xff
    newdata[142] = 1 if (status & D2_LADDER) else 0xff

    # Update charsave: header plus the stats section when present.
    save = bytearray(save_orig)
    if ver >= 0x5C:
        off_name, off_status, off_class = 0x14, 0x24, 0x28
        save[off_name:off_name + 16] = b"\0" * 16
        sb = newname.encode("ascii", "replace")[:15]
        save[off_name:off_name + len(sb)] = sb
        struct.pack_into("<H", save, off_status, status & 0xffff)
        save[off_class] = chclass & 0xff
        save[0x2B] = final_level & 0xff
        if not modern_stub:
            if updates:
                if ver > 0x5E:
                    save = bytearray(_write_modern_stats(bytes(save), updates))
                else:
                    save = bytearray(_write_flag_stats(bytes(save), 0x2FD, False, updates))
            else:
                _recompute_d2s_header(save)
        else:
            _recompute_d2s_header(save)
    else:
        off_name, off_status, off_class = 0x08, 0x18, 0x22
        if legacy_stub and want_convert:
            st = d2_default_stats(chclass, final_level)
            st.update(updates)
            st["level"] = final_level
            st["experience"] = final_exp
            tmp = bytearray(save[:0x82].ljust(0x82, b"\0"))
            tmp[off_name:off_name + 16] = b"\0" * 16
            sb = newname.encode("ascii", "replace")[:15]
            tmp[off_name:off_name + len(sb)] = sb
            struct.pack_into("<H", tmp, off_status, status & 0xffff)
            tmp[off_class] = chclass & 0xff
            struct.pack_into("<H", tmp, 0x24, final_level & 0xffff)
            save = bytearray(_build_legacy_full(bytes(tmp), st))
        else:
            if legacy_stub:
                save[off_name:off_name + 16] = b"\0" * 16
                sb = newname.encode("ascii", "replace")[:15]
                save[off_name:off_name + len(sb)] = sb
                struct.pack_into("<H", save, off_status, status & 0xffff)
                save[off_class] = chclass & 0xff
                struct.pack_into("<H", save, 0x24, final_level & 0xffff)
            else:
                save[off_name:off_name + 16] = b"\0" * 16
                sb = newname.encode("ascii", "replace")[:15]
                save[off_name:off_name + len(sb)] = sb
                struct.pack_into("<H", save, off_status, status & 0xffff)
                save[off_class] = chclass & 0xff
                struct.pack_into("<H", save, 0x24, final_level & 0xffff)
                if updates:
                    save = bytearray(_write_flag_stats(bytes(save), 0x230, True, updates))

    # Write new files first, then remove old names if renamed.
    _write_file_mode(newinfo_path, bytes(newdata))
    _write_file_mode(newsave_path, bytes(save))
    if newinfo_path != info_path:
        try:
            os.remove(info_path)
        except OSError:
            pass
    if newsave_path != save_path and os.path.isfile(save_path):
        try:
            os.remove(save_path)
        except OSError:
            pass
    return out({"ok": True, "stats_supported": True})


# ---------------------------------------------------------------------------
# config rendering from UCI
# ---------------------------------------------------------------------------

def _conf_set(path, key, value):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    active = re.compile(r'^\s*' + re.escape(key) + r'\s*=')
    commented = re.compile(r'^\s*#\s*' + re.escape(key) + r'\s*=')
    active_idx = None
    commented_idx = None
    for i, l in enumerate(lines):
        if active_idx is None and active.match(l):
            active_idx = i
        if commented_idx is None and commented.match(l):
            commented_idx = i
    target = active_idx if active_idx is not None else commented_idx
    out_lines = []
    done = False
    for i, l in enumerate(lines):
        if active.match(l):
            # Replace the first active line, drop any duplicate active lines.
            if not done:
                out_lines.append("%s = %s\n" % (key, value))
                done = True
        elif i == target and target == commented_idx and not done:
            out_lines.append("%s = %s\n" % (key, value))
            done = True
        else:
            out_lines.append(l)
    if not done:
        out_lines.append("%s = %s\n" % (key, value))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out_lines)
    os.replace(tmp, path)


def q(s):
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"')


ALLOWED_CLIENT_TAGS = {
    "all", "chat", "dshr", "drtl", "sshr", "star", "sexp", "w2bn",
    "d2dv", "d2xp", "war3", "w3xp", "tsun", "tsxp", "ralt", "ral2",
    "dn2k", "nox", "noxq", "rngd", "rfds", "yuri", "ebfd",
}


def norm_allowed_clients(val):
    v = (val or "all").strip().lower()
    if not v or v == "all":
        return "all"
    parts = [p.strip() for p in v.split(",") if p.strip()]
    ok = [p for p in parts if p in ALLOWED_CLIENT_TAGS]
    return ",".join(ok) if ok else "all"


def norm_d2gs_list(val):
    parts = re.split(r"[,\s]+", (val or "").strip())
    ok = [p for p in parts if re.match(r"^[A-Za-z0-9][A-Za-z0-9.\-]*$", p)]
    return ",".join(ok)


def port_open(port, host="127.0.0.1"):
    if not port:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.35)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def cmd_render(_args):
    ensure_dirs()
    rp = detect_realm_ip()
    servername = uci("servername", "PvPGN Realm")
    desc = uci("description", "PvPGN Server")
    location = uci("location", "LAN")
    contact = uci("contact_email", "")
    bind = uci("bind", "0.0.0.0") or "0.0.0.0"
    try:
        port = int(uci("port", "6112"))
    except ValueError:
        port = 6112
    try:
        w3port = int(uci("w3route_port", "6200"))
    except ValueError:
        w3port = 6200
    w3ip = uci("w3route_ip", "").strip() or bind
    allowed_clients = norm_allowed_clients(uci("allowed_clients", "all"))
    wol_enabled = uci_bool("wol_enabled", False)
    def intopt(k, d):
        try:
            return int(uci(k, str(d)))
        except ValueError:
            return d
    wolv1_port = intopt("wolv1_port", 4000)
    wolv2_port = intopt("wolv2_port", 4005)
    wgameres_port = intopt("wgameres_port", 4807)
    apireg_port = intopt("apireg_port", 5400)
    w3_ladder_secs = max(0, intopt("w3_ladder_secs", 300))
    maxconn = max(32, intopt("max_connections", 200))
    maxperip = intopt("max_conns_per_ip", 0)
    maxlogins = intopt("max_concurrent_logins", 0)
    new_accounts = uci_bool("new_accounts", True)
    track = intopt("track", 0)
    loglevel = uci("loglevel", "fatal,error,warn,info")
    d2_chat_encoding = (uci("d2_chat_encoding", "cp936") or "cp936").strip().lower()
    if d2_chat_encoding not in ("cp936", "gbk", "cp950", "big5", "auto", "utf8", "utf-8", "off", "cp1252", "cp1251", "cp949", "cp932"):
        d2_chat_encoding = "cp936"

    bnetd = os.path.join(CONF_DIR, "bnetd.conf")
    _conf_set(bnetd, "servername", q(servername))
    _conf_set(bnetd, "description", q(desc))
    _conf_set(bnetd, "location", q(location))
    _conf_set(bnetd, "contact_email", q(contact))
    _conf_set(bnetd, "servaddrs", q("%s:%d" % (bind, port)))
    _conf_set(bnetd, "w3routeaddr", q("%s:%d" % (w3ip, w3port)))
    _conf_set(bnetd, "allowed_clients", allowed_clients)
    _conf_set(bnetd, "war3_ladder_update_secs", str(w3_ladder_secs))
    # Westwood Online (C&C: Tiberian Sun, RA2, Yuri's Revenge, Renegade, etc.)
    if wol_enabled:
        _conf_set(bnetd, "wolv1addrs", q("%s:%d" % (bind, wolv1_port)))
        _conf_set(bnetd, "wolv2addrs", q("%s:%d" % (bind, wolv2_port)))
        _conf_set(bnetd, "wgameresaddrs", q("%s:%d" % (bind, wgameres_port)))
        _conf_set(bnetd, "apiregaddrs", q("%s:%d" % (bind, apireg_port)))
        _conf_set(bnetd, "woltimezone", q(uci("wol_timezone", "-8")))
        _conf_set(bnetd, "wollongitude", q(uci("wol_longitude", "36.1083")))
        _conf_set(bnetd, "wollatitude", q(uci("wol_latitude", "-115.0582")))
    else:
        for k in ("wolv1addrs", "wolv2addrs", "wgameresaddrs", "apiregaddrs"):
            _conf_set(bnetd, k, q(""))
    _conf_set(bnetd, "max_connections", str(maxconn))
    _conf_set(bnetd, "max_conns_per_IP", str(maxperip))
    _conf_set(bnetd, "max_concurrent_logins", str(maxlogins))
    _conf_set(bnetd, "new_accounts", "true" if new_accounts else "false")
    _conf_set(bnetd, "track", str(track))
    _conf_set(bnetd, "loglevels", loglevel)
    _conf_set(bnetd, "d2_chat_encoding", d2_chat_encoding)
    _conf_set(bnetd, "shutdown_delay", "0")
    _conf_set(bnetd, "output_update_secs", "5")
    # D2 clients report their own gamelang (zhTW/zhCN/...); never override it
    # with the IP country, otherwise a zhTW client gets zhCN text and shows
    # '?' for every simplified-only glyph its Big5 font lacks.
    _conf_set(bnetd, "localize_by_country", "false")
    _conf_set(bnetd, "savebyname", "true")
    # Keep storage paths explicit (persistent /opt, not /var tmpfs)
    _conf_set(bnetd, "storage_path",
              q("file:mode=plain;dir=%s/users;clan=%s/clans;team=%s/teams;default=%s/bnetd_default_user.plain"
                % (DATA_DIR, DATA_DIR, DATA_DIR, CONF_DIR)))
    _conf_set(bnetd, "filedir", q(DATA_DIR + "/files"))
    _conf_set(bnetd, "logfile", q(DATA_DIR + "/bnetd.log"))
    _conf_set(bnetd, "i18ndir", q(CONF_DIR + "/i18n"))

    realm_name = uci("realm_name", "D2CS")
    realm_desc = uci("realm_desc", "PvPGN Closed Realm")
    try:
        d2port = int(uci("d2cs_port", "6113"))
    except ValueError:
        d2port = 6113
    try:
        d2dbport = int(uci("d2dbs_port", "6114"))
    except ValueError:
        d2dbport = 6114
    maxchar = intopt("maxchar", 8)
    if maxchar < 1:
        maxchar = 1
    if maxchar > 18:
        maxchar = 18
    allow_newchar = uci_bool("allow_newchar", True)
    lod = uci("d2_lod_realm", "2")
    if lod not in ("0", "1", "2"):
        lod = "2"
    d2gs_list = norm_d2gs_list(uci("d2gs_list", "")) or rp
    d2gs_secret = uci("d2gs" + "_password", "")
    d2cs = os.path.join(CONF_DIR, "d2cs.conf")
    if os.path.isfile(d2cs):
        _conf_set(d2cs, "realmname", q(realm_name))
        _conf_set(d2cs, "servaddrs", q("%s:%d" % (bind, d2port)))
        _conf_set(d2cs, "bnetdaddr", q("%s:%d" % (rp, port)))
        _conf_set(d2cs, "gameservlist", q(d2gs_list))
        _conf_set(d2cs, "d2gs_password", q(d2gs_secret))
        _conf_set(d2cs, "maxchar", str(maxchar))
        _conf_set(d2cs, "allow_newchar", "1" if allow_newchar else "0")
        _conf_set(d2cs, "lod_realm", lod)
        _conf_set(d2cs, "logfile", q(DATA_DIR + "/d2cs.log"))
        _conf_set(d2cs, "shutdown_delay", "0")
        _conf_set(d2cs, "shutdown_decr", "1")
        _conf_set(d2cs, "charsavedir", q(CHARSAVE_DIR))
        _conf_set(d2cs, "charinfodir", q(CHARINFO_DIR))
        _conf_set(d2cs, "bak_charsavedir", q(DATA_DIR + "/bak/charsave"))
        _conf_set(d2cs, "bak_charinfodir", q(DATA_DIR + "/bak/charinfo"))
        _conf_set(d2cs, "ladderdir", q(DATA_DIR + "/ladders"))
        for nm in ("amazon", "sorceress", "necromancer", "paladin",
                   "barbarian", "druid", "assasin"):
            _conf_set(d2cs, "newbiefile_" + nm, q(NEWBIE))

    d2dbs = os.path.join(CONF_DIR, "d2dbs.conf")
    if os.path.isfile(d2dbs):
        _conf_set(d2dbs, "servaddrs", q("%s:%d" % (bind, d2dbport)))
        _conf_set(d2dbs, "gameservlist", q(d2gs_list))
        _conf_set(d2dbs, "logfile", q(DATA_DIR + "/d2dbs.log"))
        _conf_set(d2dbs, "logfile-gs", q(DATA_DIR + "/d2dbs-gs.log"))
        _conf_set(d2dbs, "shutdown_delay", "0")
        _conf_set(d2dbs, "shutdown_decr", "1")
        _conf_set(d2dbs, "charsavedir", q(CHARSAVE_DIR))
        _conf_set(d2dbs, "charinfodir", q(CHARINFO_DIR))
        _conf_set(d2dbs, "bak_charsavedir", q(DATA_DIR + "/bak/charsave"))
        _conf_set(d2dbs, "bak_charinfodir", q(DATA_DIR + "/bak/charinfo"))
        _conf_set(d2dbs, "ladderdir", q(DATA_DIR + "/ladders"))

    # realm.conf: keep comments, replace active realm line
    realm_file = os.path.join(CONF_DIR, "realm.conf")
    if os.path.isfile(realm_file):
        with open(realm_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        kept = [l for l in lines if l.lstrip().startswith("#") or l.strip() == ""]
        kept.append('%s\t%s\t%s:%d\n' % (q(realm_name), q(realm_desc), rp, d2port))
        tmp = realm_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(kept)
        os.replace(tmp, realm_file)
    return out({"ok": True, "realm_ip": rp, "port": port,
                "w3route_port": w3port, "w3route_ip": w3ip,
                "realm_name": realm_name,
                "d2cs_port": d2port, "d2dbs_port": d2dbport,
                "allowed_clients": allowed_clients,
                "wol_enabled": wol_enabled,
                "d2gs_list": d2gs_list,
                "d2_chat_encoding": d2_chat_encoding,
                "d2gs_native_enabled": uci_bool("d2gs_native_enabled", True),
                "d2gs_native_port": int(uci("d2gs_native_port", "4000") or 4000),
                "d2gs_native_max_games": int(uci("d2gs_native_max_games", "1") or 1),
                "d2gs_native_log_level": int(uci("d2gs_native_log_level", "2") or 2),
                "d2gs_mpq_dir": uci("d2gs_mpq_dir", os.path.join(DATA_DIR, "d2data")) or os.path.join(DATA_DIR, "d2data")})


# ---------------------------------------------------------------------------
# status / service
# ---------------------------------------------------------------------------

def _pidof(name):
    try:
        pids = subprocess.check_output(["pidof", name], stderr=subprocess.DEVNULL).decode().split()
        return [int(x) for x in pids if x.isdigit()]
    except Exception:
        return []


def d2gs_native_info():
    """Native OpenWrt d2gs-pvpgn state, configured from pvpgn.main UCI."""
    enabled = uci_bool("d2gs_native_enabled", True)

    def _int(key, default):
        try:
            return int(uci(key, str(default)) or default)
        except ValueError:
            return default

    port = _int("d2gs_native_port", 4000)
    max_games = max(1, min(7, _int("d2gs_native_max_games", 1)))
    mpq_dir = uci("d2gs_mpq_dir", os.path.join(DATA_DIR, "d2data")) or os.path.join(DATA_DIR, "d2data")
    log = uci("d2gs_native_log", os.path.join(DATA_DIR, "d2gs.log")) or os.path.join(DATA_DIR, "d2gs.log")
    pids = _pidof("d2gs-pvpgn")
    mpq_ok = all(os.path.isfile(os.path.join(mpq_dir, f))
                 for f in ("d2data.mpq", "d2exp.mpq", "patch_d2.mpq"))
    return {
        "enabled": enabled,
        "running": bool(pids),
        "pids": pids,
        "port": port,
        "listening": port_open(port, "127.0.0.1"),
        "max_games": max_games,
        "mpq_dir": mpq_dir,
        "mpq_ok": mpq_ok,
        "log": log,
        "log_exists": os.path.isfile(log),
        "log_size": os.path.getsize(log) if os.path.isfile(log) else 0,
    }


def _port_list(ports, host="127.0.0.1"):
    return [{"port": p, "listening": port_open(p, host)} for p in ports]


def cmd_games(_args):
    bind = uci("bind", "0.0.0.0") or "0.0.0.0"
    allowed = norm_allowed_clients(uci("allowed_clients", "all"))
    allowed_set = set(allowed.split(",")) if allowed != "all" else ALLOWED_CLIENT_TAGS
    def allowed_any(tags):
        return allowed == "all" or any(t in allowed_set for t in tags)
    def intopt(k, d):
        try:
            return int(uci(k, str(d)))
        except ValueError:
            return d
    port = intopt("port", 6112)
    w3port = intopt("w3route_port", 6200)
    d2port = intopt("d2cs_port", 6113)
    d2dbport = intopt("d2dbs_port", 6114)
    wol_enabled = uci_bool("wol_enabled", False)
    wol_ports = [intopt("wolv1_port", 4000), intopt("wolv2_port", 4005),
                 intopt("wgameres_port", 4807), intopt("apireg_port", 5400)]
    bnetd_up = bool(_pidof("bnetd"))
    d2cs_up = bool(_pidof("d2cs"))
    d2dbs_up = bool(_pidof("d2dbs"))
    nd = d2gs_native_info()
    check_host = "127.0.0.1" if bind in ("0.0.0.0", "::", "*", "") else bind
    d2gs_list = norm_d2gs_list(uci("d2gs_list", "")) or detect_realm_ip()
    d2_ports = [port, d2port, d2dbport]
    if nd["enabled"]:
        d2_ports.append(nd["port"])
    d2_running = bnetd_up and d2cs_up and d2dbs_up
    if nd["enabled"]:
        d2_running = d2_running and nd["running"]
    if nd["enabled"]:
        if nd["running"]:
            d2_note = "本机原生 D2GS（d2gs-pvpgn）运行中，端口 %d，最大房间 %d；可直接创建并进入游戏。" % (nd["port"], nd["max_games"])
        elif not nd["mpq_ok"]:
            d2_note = "本机原生 D2GS 已启用，但 %s 缺少 d2data.mpq/d2exp.mpq/patch_d2.mpq，服务未启动。" % nd["mpq_dir"]
        else:
            d2_note = "本机原生 D2GS 已启用但进程未运行，请检查 /opt/pvpgn/d2gs.log 或重启 d2gs-pvpgn。"
    else:
        d2_note = "本机原生 D2GS 未启用；可在设置中启用 d2gs-pvpgn，或填写外部 D2GS 地址（gameservlist）和 d2gs_password。"
    games = [
        {
            "id": "d2", "name": "Diablo II / LoD",
            "tags": ["d2dv", "d2xp"], "mode": "bnetd 开放战网 + d2cs/d2dbs 封闭战网 + d2gs-pvpgn 原生游戏服",
            "enabled": allowed_any(["d2dv", "d2xp"]),
            "running": d2_running,
            "ports": _port_list(d2_ports, check_host),
            "note": d2_note,
        },
        {
            "id": "war3", "name": "Warcraft III: RoC / Frozen Throne",
            "tags": ["war3", "w3xp"], "mode": "bnetd + w3route 路由服",
            "enabled": allowed_any(["war3", "w3xp"]),
            "running": bnetd_up and port_open(w3port, check_host),
            "ports": _port_list([port, w3port], check_host),
            "note": "客户端使用 6112 登录，并使用 w3route 端口进行自定义游戏/组队。",
        },
        {
            "id": "starcraft", "name": "StarCraft / Brood War",
            "tags": ["star", "sexp", "sshr"], "mode": "bnetd",
            "enabled": allowed_any(["star", "sexp", "sshr"]),
            "running": bnetd_up,
            "ports": _port_list([port], check_host),
            "note": "通过 Battle.net 协议登录 bnetd，使用 6112 端口。",
        },
        {
            "id": "warcraft2", "name": "Warcraft II: Battle.net Edition",
            "tags": ["w2bn"], "mode": "bnetd",
            "enabled": allowed_any(["w2bn"]),
            "running": bnetd_up,
            "ports": _port_list([port], check_host),
            "note": "通过 Battle.net 协议登录 bnetd，使用 6112 端口。",
        },
        {
            "id": "diablo1", "name": "Diablo I",
            "tags": ["drtl", "dshr"], "mode": "bnetd",
            "enabled": allowed_any(["drtl", "dshr"]),
            "running": bnetd_up,
            "ports": _port_list([port], check_host),
            "note": "Battle.net 聊天/大厅支持；实际游戏联机建议使用开放战网模式。",
        },
        {
            "id": "wol", "name": "Westwood Online（C&C 系列）",
            "tags": ["tsun", "tsxp", "ralt", "ral2", "dn2k", "nox", "noxq", "rngd", "rfds", "yuri", "ebfd"],
            "mode": "bnetd WOLv1/WOLv2",
            "enabled": wol_enabled and allowed_any(["tsun", "tsxp", "ralt", "ral2", "dn2k", "nox", "noxq", "rngd", "rfds", "yuri", "ebfd"]),
            "running": bnetd_up and wol_enabled and port_open(wol_ports[0], check_host),
            "ports": _port_list(wol_ports, check_host),
            "note": "支持 Tiberian Sun/Firestorm、Red Alert/RA2、Yuri's Revenge、Renegade、"
                    "Dune 2000、Nox、Emperor: Battle for Dune 等；可在服务器设置中开关和修改端口。",
        },
    ]
    return out({
        "ok": True,
        "realm_ip": detect_realm_ip(),
        "allowed_clients": allowed,
        "wol_enabled": wol_enabled,
        "port": port, "w3route_port": w3port,
        "d2cs_port": d2port, "d2dbs_port": d2dbport,
        "d2gs_list": d2gs_list,
        "d2gs_native_enabled": nd["enabled"],
        "d2gs_native_running": nd["running"],
        "d2gs_native_port": nd["port"],
        "d2gs_native_max_games": nd["max_games"],
        "d2gs_native_mpq_ok": nd["mpq_ok"],
        "bnetd_running": bnetd_up,
        "d2cs_running": d2cs_up,
        "d2dbs_running": d2dbs_up,
        "games": games,
    })


def cmd_status(_args):
    accts = all_accounts()
    chars = list_chars()
    nd = d2gs_native_info()
    return out({
        "ok": True,
        "bnetd_pids": _pidof("bnetd"),
        "d2cs_pids": _pidof("d2cs"),
        "d2dbs_pids": _pidof("d2dbs"),
        "d2gs_pids": nd["pids"],
        "d2gs_native_enabled": nd["enabled"],
        "d2gs_native_running": nd["running"],
        "d2gs_native_port": nd["port"],
        "d2gs_native_max_games": nd["max_games"],
        "d2gs_mpq_dir": nd["mpq_dir"],
        "d2gs_mpq_ok": nd["mpq_ok"],
        "accounts": len(accts),
        "characters": len(chars),
        "realm_ip": detect_realm_ip(),
        "enabled": uci_bool("enabled", True),
        "d2cs_enabled": uci_bool("d2cs_enabled", True),
        "servername": uci("servername", "PvPGN"),
        "port": int(uci("port", "6112") or 6112),
        "w3route_port": int(uci("w3route_port", "6200") or 6200),
        "d2cs_port": int(uci("d2cs_port", "6113") or 6113),
        "d2dbs_port": int(uci("d2dbs_port", "6114") or 6114),
        "w3route_ip": uci("w3route_ip", "").strip() or (uci("bind", "0.0.0.0") or "0.0.0.0"),
        "allowed_clients": norm_allowed_clients(uci("allowed_clients", "all")),
        "wol_enabled": uci_bool("wol_enabled", False),
        "d2gs_list": norm_d2gs_list(uci("d2gs_list", "")) or detect_realm_ip(),
    })


def cmd_service(args):
    action = args.get("action", "")
    if action not in ("start", "stop", "restart", "reload", "enable", "disable"):
        die("不支持的操作: %s" % action)
    if action in ("enable", "disable"):
        subprocess.call(["uci", "set", "pvpgn.main.enabled=" + ("1" if action == "enable" else "0")])
        subprocess.call(["uci", "commit", "pvpgn"])
    has_d2gs = os.path.exists("/etc/init.d/d2gs-pvpgn")
    if action in ("stop", "disable") and has_d2gs:
        subprocess.call(["/etc/init.d/d2gs-pvpgn", "stop"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.path.exists("/etc/init.d/pvpgn"):
        subprocess.call(["/etc/init.d/pvpgn", action if action in ("start", "stop", "restart", "reload") else ("restart" if action == "enable" else "stop")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if has_d2gs:
        if action == "disable":
            subprocess.call(["/etc/init.d/d2gs-pvpgn", "disable"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action == "enable":
            subprocess.call(["/etc/init.d/d2gs-pvpgn", "enable"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.call(["/etc/init.d/d2gs-pvpgn", "restart"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action in ("start", "restart", "reload"):
            subprocess.call(["/etc/init.d/d2gs-pvpgn", action if action != "reload" else "restart"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out({"ok": True, "action": action})


def _safe_ascii_label(text, fallback="PvPGN"):
    s = re.sub(r"[^A-Za-z0-9 ._+()\-]", "_", text or "")
    s = re.sub(r"\s+", " ", s).strip()[:48].strip()
    return s or fallback


def cmd_d2_linux_script(_args):
    ip = re.sub(r"[^0-9A-Za-z.:\-]", "", detect_realm_ip() or "") or "127.0.0.1"
    try:
        port = int(uci("port", "6112") or 6112)
    except ValueError:
        port = 6112
    name = _safe_ascii_label(uci("servername", "PvPGN"), "PvPGN")
    script = r'''#!/bin/sh
# ---------------------------------------------------------------
# PvPGN Diablo II Linux/Wine 自定义服务器网关设置脚本
# 由 LuCI 生成；服务器 IP: @@IP@@  bnetd 端口: @@PORT@@
# 作用：直接修改 Wine 前缀的 user.reg：
#   HKCU\Software\Battle.net\Configuration
#     "Diablo II Battle.net gateways" (REG_MULTI_SZ)
#   HKCU\Software\Blizzard Entertainment\Diablo II
#     "BNETIP" (REG_SZ)
# 修改前会自动备份 user.reg。不需要 wine 命令，适用于 Wine/Proton/Box64。
# 用法：
#   sh pvpgn-d2-linux-gateway.sh
#   sh pvpgn-d2-linux-gateway.sh --prefix /path/to/prefix
#   WINEPREFIX=/path/to/prefix sh pvpgn-d2-linux-gateway.sh
# 默认前缀：~/.wine-d2（若存在），否则 ~/.wine
# 常见 Steam/Proton 前缀：
#   ~/.local/share/Steam/steamapps/compatdata/<AppID>/pfx
# 注意：请先完全退出 Diablo II / Wine 进程后再运行，否则退出时
#       wineserver 可能用内存中的旧注册表覆盖修改。
# ---------------------------------------------------------------
set -eu

PREFIX=""
FORCE=0
if [ -n "${WINEPREFIX:-}" ]; then
    PREFIX="$WINEPREFIX"
fi
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            if [ -z "${2:-}" ]; then
                echo "用法: $0 [--prefix <Wine前缀目录>] [--force]" >&2
                exit 2
            fi
            PREFIX="$2"
            shift 2
            ;;
        --force)
            FORCE=1
            shift
            ;;
        -h|--help)
            echo "用法: $0 [--prefix <Wine前缀目录>] [--force]"
            echo "也可以用 WINEPREFIX 环境变量指定前缀；默认优先 ~/.wine-d2，其次 ~/.wine"
            exit 0
            ;;
        *)
            echo "未知参数: $1" >&2
            echo "用法: $0 [--prefix <Wine前缀目录>] [--force]" >&2
            exit 2
            ;;
    esac
done

if [ -z "$PREFIX" ]; then
    if [ -f "$HOME/.wine-d2/user.reg" ]; then
        PREFIX="$HOME/.wine-d2"
    elif [ -f "$HOME/.wine/user.reg" ]; then
        PREFIX="$HOME/.wine"
    else
        echo "错误：没有找到 Wine/D2 前缀（~/.wine-d2 或 ~/.wine）。" >&2
        echo "请用 --prefix 指定前缀目录（例如 Steam/Proton 的 compatdata/<AppID>/pfx）。" >&2
        exit 1
    fi
fi

if [ ! -f "$PREFIX/user.reg" ]; then
    echo "错误：找不到 Wine 注册表文件：$PREFIX/user.reg" >&2
    echo "请用 --prefix 指定正确的 Wine 前缀（或设置 WINEPREFIX）。" >&2
    exit 1
fi

if [ "$FORCE" != "1" ] && command -v pgrep >/dev/null 2>&1 && pgrep -x Game.exe >/dev/null 2>&1; then
    echo "检测到 Diablo II (Game.exe) 正在运行。" >&2
    echo "请先完全退出游戏和 Wine 进程后再运行本脚本；" >&2
    echo "如果确定要继续，可加 --force 参数。" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "错误：需要 python3 来修改 Wine 注册表。" >&2
    exit 1
fi

if [ "@@PORT@@" != "6112" ]; then
    echo "提示：PvPGN bnetd 当前端口为 @@PORT@@；Diablo II 网关通常使用 6112 端口。" >&2
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP="$PREFIX/user.reg.bak.pvpgn-$STAMP"
cp -p "$PREFIX/user.reg" "$BACKUP"

python3 - "$PREFIX" "@@IP@@" "@@NAME@@" "1" <<'PvPgnPyEOF'
import os, re, sys, time

prefix, host, name, tz = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
reg = os.path.join(prefix, "user.reg")

def multisz_hex(lines):
    data = bytearray()
    for s in lines:
        data += s.encode("utf-16-le") + b"\x00\x00"
    data += b"\x00\x00"
    return "hex(7):" + ",".join("%02x" % b for b in data)

def find_section(text, section):
    m = re.search(r"^\[" + re.escape(section) + r"\](?:\s+\d+)?\s*$", text, re.M)
    if not m:
        return None
    start = m.end() + 1
    m2 = re.search(r"^\[", text[start:], re.M)
    end = start + m2.start() if m2 else len(text)
    return m.start(), start, end

def set_value(text, section, name, valueline, now=None):
    now = int(now if now is not None else time.time())
    found = find_section(text, section)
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
    pat = re.compile(r"^\"%s\"=" % re.escape(name))
    while i < len(lines):
        ln = lines[i]
        if pat.match(ln):
            out.append("\"%s\"=%s" % (name, valueline))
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
        out.append("\"%s\"=%s" % (name, valueline))
        out.append("")
    text = text[:start] + "\n".join(out) + text[end:]
    return text

text = open(reg, encoding="utf-8", errors="surrogateescape").read()
text = set_value(text, r"Software\\Battle.net\\Configuration",
                 "Diablo II Battle.net gateways",
                 multisz_hex(["1001", "01", host, tz, name]))
text = set_value(text, r"Software\\Blizzard Entertainment\\Diablo II",
                 "BNETIP", "\"%s\"" % host)
tmp = reg + ".tmp"
with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
    f.write(text)
os.replace(tmp, reg)
PvPgnPyEOF

echo "已成功设置 Diablo II 自定义服务器："
echo "  服务器: @@IP@@:@@PORT@@"
echo "  网关名称: @@NAME@@"
echo "  Wine 前缀: $PREFIX"
echo "  注册表备份: $BACKUP"
echo "启动 Diablo II 后选择 Battle.net，即可看到并选择这个网关。"
'''
    script = (script.replace("@@IP@@", ip)
                    .replace("@@PORT@@", str(port))
                    .replace("@@NAME@@", name))
    sys.stdout.write(script)
    return 0


LOG_FILES = {
    "bnetd": os.path.join(DATA_DIR, "bnetd.log"),
    "d2cs": os.path.join(DATA_DIR, "d2cs.log"),
    "d2dbs": os.path.join(DATA_DIR, "d2dbs.log"),
    "d2gs": os.path.join(DATA_DIR, "d2gs.log"),
}


def _tail_text(path, max_lines):
    if not os.path.isfile(path):
        return "(日志文件不存在: %s)" % path
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > 512 * 1024:
                f.seek(size - 512 * 1024)
            data = f.read()
    except OSError as e:
        return "(读取日志失败: %s)" % e
    lines = data.decode("utf-8", "replace").splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return "\n".join(lines) if lines else "(日志为空)"


def cmd_logs(args):
    which = (args.get("file") or "all").strip().lower()
    if which != "all" and which not in LOG_FILES:
        die("未知日志类型: %s" % which)
    try:
        nlines = int(args.get("lines", "200"))
    except ValueError:
        nlines = 200
    nlines = max(20, min(1000, nlines))
    names = list(LOG_FILES) if which == "all" else [which]
    chunks = []
    meta = {}
    for n in names:
        path = LOG_FILES[n]
        meta[n] = {
            "path": path,
            "exists": os.path.isfile(path),
            "size": os.path.getsize(path) if os.path.isfile(path) else 0,
        }
        if which == "all":
            chunks.append("===== %s (%s) =====" % (n, path))
        chunks.append(_tail_text(path, nlines))
    return out({"ok": True, "file": which, "lines": nlines,
                "text": "\n".join(chunks), "logs": meta})


def cmd_logs_clear(args):
    which = (args.get("file") or "all").strip().lower()
    if which != "all" and which not in LOG_FILES:
        die("未知日志类型: %s" % which)
    names = list(LOG_FILES) if which == "all" else [which]
    for n in names:
        path = LOG_FILES[n]
        try:
            with open(path, "w"):
                pass
        except OSError:
            pass
    return out({"ok": True, "file": which})


# ---------------------------------------------------------------------------
# server live status (server.dat + /proc)
# ---------------------------------------------------------------------------

def _read_proc_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _parse_proc_meminfo():
    res = {}
    for line in _read_proc_text("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        parts = v.strip().split()
        if not parts:
            continue
        try:
            kb = int(parts[0])
        except ValueError:
            continue
        res[k.strip()] = kb
    def mb(k):
        return round(res.get(k, 0) / 1024.0, 1)
    return {
        "total_kb": res.get("MemTotal", 0),
        "free_kb": res.get("MemFree", 0),
        "available_kb": res.get("MemAvailable", res.get("MemFree", 0)),
        "buffers_kb": res.get("Buffers", 0),
        "cached_kb": res.get("Cached", 0),
        "swap_total_kb": res.get("SwapTotal", 0),
        "swap_free_kb": res.get("SwapFree", 0),
        "total_mb": mb("MemTotal"),
        "free_mb": mb("MemFree"),
        "available_mb": mb("MemAvailable"),
        "swap_total_mb": mb("SwapTotal"),
        "swap_free_mb": mb("SwapFree"),
    }


def _parse_proc_loadavg():
    parts = _read_proc_text("/proc/loadavg").split()
    try:
        load = [float(x) for x in parts[:3]]
    except Exception:
        load = [0.0, 0.0, 0.0]
    try:
        procs = parts[3] if len(parts) > 3 else ""
    except Exception:
        procs = ""
    return {"load1": load[0], "load5": load[1], "load15": load[2],
            "procs": procs, "cpu_count": os.cpu_count() or 1}


def _parse_proc_uptime():
    parts = _read_proc_text("/proc/uptime").split()
    try:
        up = float(parts[0])
    except Exception:
        up = 0.0
    return up


def _proc_rss_kb(pid):
    try:
        with open("/proc/%d/status" % pid, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except Exception:
        pass
    return 0


def _proc_info(name):
    res = []
    try:
        pids = subprocess.check_output(["pidof", name], stderr=subprocess.DEVNULL).decode().split()
    except Exception:
        pids = []
    for s in pids:
        if not s.isdigit():
            continue
        pid = int(s)
        rss = _proc_rss_kb(pid)
        threads = 0
        try:
            with open("/proc/%d/status" % pid, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("Threads:"):
                        threads = int(line.split()[1])
                        break
        except Exception:
            pass
        res.append({"name": name, "pid": pid, "rss_kb": rss,
                    "rss_mb": round(rss / 1024.0, 1), "threads": threads})
    return res


def _tcp_conn_counts(ports):
    """Count TCP sockets by state for local ports, without requiring ss/netstat."""
    ports = set(int(p) for p in ports if p)
    counts = {p: {"established": 0, "listen": 0, "other": 0} for p in ports}
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in _read_proc_text(path).splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4:
                continue
            local = parts[1]
            state = parts[3].upper()
            try:
                port = int(local.rsplit(":", 1)[1], 16)
            except Exception:
                continue
            if port not in counts:
                continue
            if state == "01":
                counts[port]["established"] += 1
            elif state == "0A":
                counts[port]["listen"] += 1
            else:
                counts[port]["other"] += 1
    return counts


def _parse_server_dat():
    path = os.path.join(DATA_DIR, "status", "server.dat")
    res = {"exists": False, "path": path, "age": None,
           "version": "", "uptime": "", "games_count": 0, "users_count": 0,
           "channels_count": 0, "user_accounts": 0,
           "channels": [], "games": [], "users": []}
    raw = ""
    try:
        st = os.stat(path)
        res["exists"] = True
        res["age"] = round(max(0.0, time.time() - st.st_mtime), 1)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
    except OSError:
        return res
    section = ""
    for line in raw.splitlines():
        line = line.rstrip("\r\n")
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().upper()
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if section == "STATUS":
            if k == "Version":
                res["version"] = v
            elif k == "Uptime":
                res["uptime"] = v
            elif k == "Games":
                res["games_count"] = int(v) if v.isdigit() else 0
            elif k == "Users":
                res["users_count"] = int(v) if v.isdigit() else 0
            elif k == "Channels":
                res["channels_count"] = int(v) if v.isdigit() else 0
            elif k == "UserAccounts":
                res["user_accounts"] = int(v) if v.isdigit() else 0
        elif section == "CHANNELS":
            res["channels"].append(v)
        elif section == "GAMES":
            parts = v.split(",", 2)
            res["games"].append({
                "clienttag": parts[0] if len(parts) > 0 else "",
                "id": parts[1] if len(parts) > 1 else "",
                "name": parts[2] if len(parts) > 2 else "",
            })
        elif section == "USERS":
            parts = v.split(",")
            res["users"].append({
                "clienttag": parts[0] if len(parts) > 0 else "",
                "username": parts[1] if len(parts) > 1 else "",
                "version": parts[2] if len(parts) > 2 else "",
                "country": parts[3] if len(parts) > 3 else "",
                "gameid": parts[4] if len(parts) > 4 else "",
            })
    return res


def cmd_server_status(_args):
    bind = uci("bind", "0.0.0.0") or "0.0.0.0"
    def intopt(k, d):
        try:
            return int(uci(k, str(d)))
        except ValueError:
            return d
    port = intopt("port", 6112)
    w3port = intopt("w3route_port", 6200)
    d2port = intopt("d2cs_port", 6113)
    d2dbport = intopt("d2dbs_port", 6114)
    nd = d2gs_native_info()
    wol_ports = []
    if uci_bool("wol_enabled", False):
        wol_ports = [intopt("wolv1_port", 4000), intopt("wolv2_port", 4005),
                     intopt("wgameres_port", 4807), intopt("apireg_port", 5400)]
    check_ports = [port, w3port, d2port, d2dbport] + wol_ports
    if nd["enabled"] and nd["port"] not in check_ports:
        check_ports.append(nd["port"])
    tcp = _tcp_conn_counts(check_ports)
    port_names = {port: "bnetd", w3port: "w3route", d2port: "d2cs", d2dbport: "d2dbs"}
    if wol_ports:
        for idx, p in zip(("wolv1", "wolv2", "wgameres", "apireg"), wol_ports):
            port_names[p] = idx
    if nd["enabled"]:
        old = port_names.get(nd["port"])
        port_names[nd["port"]] = (old + "/d2gs-pvpgn") if old and old != "d2gs-pvpgn" else "d2gs-pvpgn"
    port_rows = []
    total_est = 0
    for p in check_ports:
        c = tcp.get(p, {"established": 0, "listen": 0, "other": 0})
        total_est += c["established"]
        port_rows.append({"port": p, "role": port_names.get(p, "tcp"),
                          "listening": c["listen"] > 0,
                          "established": c["established"],
                          "other": c["other"]})
    procs = []
    for n in ("bnetd", "d2cs", "d2dbs", "d2gs-pvpgn"):
        procs.extend(_proc_info(n))
    pvpgn_rss = sum(p["rss_kb"] for p in procs if p.get("name") != "d2gs-pvpgn")
    d2gs_rss = sum(p["rss_kb"] for p in procs if p.get("name") == "d2gs-pvpgn")
    status = _parse_server_dat()
    load = _parse_proc_loadavg()
    mem = _parse_proc_meminfo()
    up = _parse_proc_uptime()
    d2gs_list = norm_d2gs_list(uci("d2gs_list", "")) or detect_realm_ip()
    # last D2GS activation / current games from d2cs.log if any
    d2gs_active = ""
    d2gs_games_current = None
    d2gs_games_max = None
    try:
        tail = _tail_text(os.path.join(DATA_DIR, "d2cs.log"), 600)
        for line in reversed(tail.splitlines()):
            low = line.lower()
            if not d2gs_active and "d2gs_active" in low and "active" in low:
                d2gs_active = line.strip()
            if d2gs_games_current is None and "on_d2gs_setgsinfo" in low:
                m = re.search(r"max game from (\d+) to (\d+) \((\d+) current\)", line)
                if m:
                    d2gs_games_max = int(m.group(2))
                    d2gs_games_current = int(m.group(3))
            if d2gs_active and d2gs_games_current is not None:
                break
    except Exception:
        pass
    return out({
        "ok": True,
        "time": int(time.time()),
        "hostname": socket.gethostname(),
        "bind": bind,
        "load": load,
        "mem": mem,
        "system_uptime": round(up, 1),
        "pids": {"bnetd": _pidof("bnetd"), "d2cs": _pidof("d2cs"), "d2dbs": _pidof("d2dbs"), "d2gs-pvpgn": nd["pids"]},
        "procs": procs,
        "pvpgn_rss_kb": pvpgn_rss,
        "pvpgn_rss_mb": round(pvpgn_rss / 1024.0, 1),
        "d2gs_native": nd,
        "d2gs_native_rss_kb": d2gs_rss,
        "connections_total": total_est,
        "ports": port_rows,
        "status": status,
        "d2gs_list": d2gs_list,
        "d2gs_active": d2gs_active,
        "d2gs_games_current": d2gs_games_current,
        "d2gs_games_max": d2gs_games_max,
        "servername": uci("servername", "PvPGN"),
    })


# ---------------------------------------------------------------------------
# daily MOTD and channel ad banner content
# ---------------------------------------------------------------------------

MOTD_LANGS = {
    "zhTW": "/etc/pvpgn/i18n/zhTW/bnmotd.txt",
    "zhCN": "/etc/pvpgn/i18n/zhCN/bnmotd.txt",
    "enUS": "/etc/pvpgn/i18n/enUS/bnmotd.txt",
    "default": "/etc/pvpgn/i18n/bnmotd.txt",
}


def _motd_path(lang):
    lang = (lang or "zhTW").strip()
    if lang not in MOTD_LANGS:
        die("不支持的语言: %s" % lang)
    return lang, MOTD_LANGS[lang]


def cmd_motd_get(args):
    lang, path = _motd_path(args.get("lang"))
    text = ""
    exists = os.path.isfile(path)
    if exists:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            die("读取失败: %s" % e)
    else:
        # fall back to the generic file for display
        try:
            with open(MOTD_LANGS["default"], "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            pass
    return out({"ok": True, "lang": lang, "path": path, "exists": exists,
                "text": text,
                "langs": ["zhTW", "zhCN", "enUS", "default"]})


def cmd_motd_set(args):
    lang, path = _motd_path(args.get("lang"))
    src = args.get("file") or ""
    if not src or not os.path.isfile(src):
        die("缺少临时内容文件")
    try:
        with open(src, "rb") as f:
            data = f.read(65537)
    except OSError as e:
        die("读取临时文件失败: %s" % e)
    if len(data) > 65536:
        die("每日说明太长（最多 64KB）")
    if b"\x00" in data:
        die("内容包含非法空字节")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        die("内容不是有效的 UTF-8 文本")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isfile(path):
        try:
            shutil.copyfile(path, path + ".pvpgn.bak")
        except OSError:
            pass
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return out({"ok": True, "lang": lang, "path": path, "bytes": len(data)})


AD_JSON = "/etc/pvpgn/ad.json"
AD_FILES_DIR = FILES_DIR
AD_DEFAULT = {
    "ads": [
        {"filename": "ad000001.smk", "url": "http://pvpgn.pro", "client": "NULL", "lang": "NULL"},
        {"filename": "ad000002.smk", "url": "http://pvpgn.pro", "client": "NULL", "lang": "NULL"},
        {"filename": "ad000001.png", "url": "http://pvpgn.pro", "client": "W3XP", "lang": "NULL"},
        {"filename": "ad000002.mng", "url": "http://pvpgn.pro", "client": "W3XP", "lang": "NULL"},
    ]
}
AD_CLIENTS = ("NULL", "D2DV", "D2XP", "WAR3", "W3XP", "STAR", "SEXP",
              "DRTL", "DSHR", "W2BN", "RAL2", "YURI", "TSUN", "TSXP")


def _ad_load():
    try:
        with open(AD_JSON, "r", encoding="utf-8", errors="replace") as f:
            j = json.load(f)
        ads = j.get("ads", []) if isinstance(j, dict) else []
        if not isinstance(ads, list):
            ads = []
        return ads
    except Exception:
        return []


def _ad_file_info(name):
    path = os.path.join(AD_FILES_DIR, os.path.basename(name or ""))
    info = {"filename": name, "exists": os.path.isfile(path), "size": 0,
            "width": None, "height": None}
    if info["exists"]:
        try:
            info["size"] = os.path.getsize(path)
            with open(path, "rb") as f:
                head = f.read(64)
            if head[:4] in (b"SMK2", b"SMK4") and len(head) >= 12:
                info["width"] = struct.unpack_from("<I", head, 4)[0]
                info["height"] = struct.unpack_from("<I", head, 8)[0]
        except OSError:
            pass
    return info


def cmd_ad_get(_args):
    ads = _ad_load()
    entries = []
    for a in ads:
        if not isinstance(a, dict):
            continue
        fn = a.get("filename", "")
        row = dict(a)
        row.update(_ad_file_info(fn))
        entries.append(row)
    return out({"ok": True, "path": AD_JSON, "ads": entries,
                "clients": list(AD_CLIENTS),
                "custom": any((a.get("filename") or "").startswith("custom-ad.")
                              for a in ads if isinstance(a, dict)),
                "note": "Diablo II 横幅必须是 468x60 的 Smacker(.smk) 文件；"
                        "Warcraft III 支持 .png/.mng，其他游戏支持 .pcx/.smk。"})


def _restart_pvpgn():
    if os.path.exists("/etc/init.d/pvpgn"):
        try:
            subprocess.run(["/etc/init.d/pvpgn", "restart"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        except Exception:
            pass


def _ad_write_json(ads):
    os.makedirs(os.path.dirname(AD_JSON), exist_ok=True)
    if os.path.isfile(AD_JSON):
        try:
            shutil.copyfile(AD_JSON, AD_JSON + ".pvpgn.bak")
        except OSError:
            pass
    tmp = AD_JSON + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ads": ads}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, AD_JSON)


def cmd_ad_set(args):
    src = args.get("file") or ""
    if not src or not os.path.isfile(src):
        die("缺少上传的横幅文件")
    name = os.path.basename((args.get("filename") or "custom-ad.smk").strip())
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext not in ("smk", "pcx", "png", "mng", "avi"):
        die("不支持的横幅格式: .%s（Diablo II 需要 .smk 或 .avi；W3 支持 .png/.mng）" % ext)
    try:
        size = os.path.getsize(src)
    except OSError as e:
        die("读取上传文件失败: %s" % e)
    if size <= 0:
        die("上传文件为空")
    if size > 16 * 1024 * 1024:
        die("横幅文件太大（最大 16MB）")
    with open(src, "rb") as f:
        head = f.read(64)
    url = (args.get("url") or "").strip()
    if url and not re.match(r"^https?://", url, re.I):
        die("广告链接必须以 http:// 或 https:// 开头")
    client = (args.get("client") or "NULL").strip().upper()
    if client not in AD_CLIENTS:
        die("不支持的客户端类型: %s" % client)
    if ext == "avi":
        if client in ("W3XP", "WAR3"):
            die("Warcraft III 不使用 SMK，请上传 .png 或 .mng")
        if head[:4] != b"RIFF" or head[8:12] != b"AVI ":
            die("不是有效的 AVI 文件（需要 RIFF/AVI 头）")
        exe = "/usr/bin/avi2smk"
        if not os.path.isfile(exe) or not os.access(exe, os.X_OK):
            die("系统未安装 avi2smk（请安装 avi2smk 包）")
        tmpdir = tempfile.mkdtemp(prefix="pvpgn-avi-", dir="/tmp")
        try:
            inp = os.path.join(tmpdir, "input.avi")
            shutil.copyfile(src, inp)
            try:
                r = subprocess.run([exe, "input.avi"], cwd=tmpdir,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=180)
            except subprocess.TimeoutExpired:
                die("AVI 转换 SMK 超时（文件过大或帧数太多）")
            except Exception as e:
                die("运行 avi2smk 失败: %s" % e)
            outsmk = os.path.join(tmpdir, "output.smk")
            if r.returncode != 0 or not os.path.isfile(outsmk):
                err = (r.stderr or b"").decode("utf-8", "replace").strip()
                if len(err) > 300:
                    err = err[-300:]
                die("AVI 转换 SMK 失败%s" % ((": " + err) if err else "（请确认 AVI 为 24 位未压缩 rawvideo）"))
            with open(outsmk, "rb") as f:
                sh = f.read(64)
            if sh[:4] not in (b"SMK2", b"SMK4"):
                die("转换结果不是有效的 Smacker 文件")
            width, height = struct.unpack_from("<II", sh, 4)
            if width != 468 or height != 60:
                die("转换得到的 SMK 尺寸为 %dx%d，Diablo II 横幅必须是 468x60；"
                    "请先把 AVI 做成 468x60（可用 ffmpeg 缩放/补边）" % (width, height))
            target_name = "custom-ad.smk"
            target = os.path.join(AD_FILES_DIR, target_name)
            os.makedirs(AD_FILES_DIR, exist_ok=True)
            try:
                shutil.copyfile(outsmk, target)
                os.chmod(target, 0o644)
            except OSError as e:
                die("保存转换后的 SMK 失败: %s" % e)
            size = os.path.getsize(target)
            _ad_write_json([{"filename": target_name, "url": url,
                             "client": client, "lang": "NULL"}])
            _restart_pvpgn()
            return out({"ok": True, "filename": target_name, "size": size,
                        "width": width, "height": height, "url": url,
                        "client": client, "converted_from": "avi",
                        "restarted": True})
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    width = height = None
    if ext == "smk":
        if head[:4] not in (b"SMK2", b"SMK4"):
            die("不是有效的 Smacker (.smk) 文件")
        if len(head) >= 12:
            width, height = struct.unpack_from("<II", head, 4)
        if width != 468 or height != 60:
            die("SMK 横幅尺寸为 %sx%s，Diablo II 频道顶部横幅必须是 468x60"
                % (width, height))
    if ext == "smk" and client in ("W3XP", "WAR3"):
        die("Warcraft III 不能使用 .smk，请上传 .png 或 .mng")
    if ext == "pcx" and client in ("D2DV", "D2XP"):
        die("Diablo II 只支持 SMK(.smk/.avi)，不能使用 .pcx")
    if ext in ("png", "mng") and client not in ("NULL", "W3XP", "WAR3"):
        die("PNG/MNG 只适用于 Warcraft III；Diablo II 请上传 .smk 或 .avi")
    os.makedirs(AD_FILES_DIR, exist_ok=True)
    target_name = "custom-ad." + ext
    target = os.path.join(AD_FILES_DIR, target_name)
    try:
        shutil.copyfile(src, target)
        os.chmod(target, 0o644)
    except OSError as e:
        die("保存横幅失败: %s" % e)
    _ad_write_json([{"filename": target_name, "url": url,
                     "client": client, "lang": "NULL"}])
    _restart_pvpgn()
    return out({"ok": True, "filename": target_name, "size": size,
                "width": width, "height": height, "url": url,
                "client": client, "restarted": True})


def cmd_ad_clear(_args):
    _ad_write_json(AD_DEFAULT["ads"])
    for ext in ("smk", "pcx", "png", "mng"):
        p = os.path.join(AD_FILES_DIR, "custom-ad." + ext)
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    _restart_pvpgn()
    return out({"ok": True, "restored_default": True, "restarted": True})


def parse_args(argv):
    # supports --key value and --flag (boolean true)
    args = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            k = a[2:]
            if "=" in k:
                k, v = k.split("=", 1)
                args[k] = v
                i += 1
            elif i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                args[k] = argv[i + 1]
                i += 2
            else:
                args[k] = "1"
                i += 1
        else:
            i += 1
    return args


def main():
    if len(sys.argv) < 2:
        die("usage: pvpgn-admin.py <command> [options]")
    cmd = sys.argv[1]
    args = parse_args(sys.argv[2:])
    table = {
        "render": cmd_render,
        "status": cmd_status,
        "service": cmd_service,
        "accounts": cmd_accounts_list,
        "account-create": cmd_account_create,
        "account-setpass": cmd_account_setpass,
        "account-setadmin": cmd_account_setadmin,
        "account-setlock": cmd_account_setlock,
        "account-delete": cmd_account_delete,
        "chars": cmd_chars_list,
        "char-create": cmd_char_create,
        "char-delete": cmd_char_delete,
        "char-update": cmd_char_update,
        "logs": cmd_logs,
        "logs-clear": cmd_logs_clear,
        "games": cmd_games,
        "d2-linux-script": cmd_d2_linux_script,
        "server-status": cmd_server_status,
        "motd-get": cmd_motd_get,
        "motd-set": cmd_motd_set,
        "ad-get": cmd_ad_get,
        "ad-set": cmd_ad_set,
        "ad-clear": cmd_ad_clear,
    }
    fn = table.get(cmd)
    if not fn:
        die("unknown command: %s" % cmd)
    return fn(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        die("内部错误: %s" % e)
