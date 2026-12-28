#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PvPGN helper for OpenWrt/LuCI.

Manages the plain-file account storage, Diablo II closed-realm character
files, and renders the PvPGN config files from /etc/config/pvpgn.
"""
import base64
import errno
import fcntl
import glob
import io
import json
import os
import posixpath
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import random
import zlib

try:
    from d2items import (ITEM_STATS, ITEM_CONSEC, ITEM_INFO, ITEM_EQUIP, ITEM_BELT_SLOTS,
                         SET_ITEMS, UNIQUE_ITEMS, SET_BY_ID, UNIQUE_BY_ID)
except ImportError:
    ITEM_STATS, ITEM_CONSEC, ITEM_INFO, ITEM_EQUIP, ITEM_BELT_SLOTS = {}, {}, {}, {}, {}
    SET_ITEMS, UNIQUE_ITEMS, SET_BY_ID, UNIQUE_BY_ID = [], [], {}, {}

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


_UCI_CACHE = {}


def uci(key, default=""):
    if key in _UCI_CACHE:
        return _UCI_CACHE[key]
    try:
        v = subprocess.check_output(["uci", "-q", "get", "pvpgn.main." + key],
                                    stderr=subprocess.DEVNULL)
        v = v.decode("utf-8", "replace").strip()
        val = v if v != "" else default
    except Exception:
        val = default
    _UCI_CACHE[key] = val
    return val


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


def _atomic_write(path, data, mode=0o644, sync=True):
    """Atomically replace a file using a unique temp file in the same directory."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".%s." % os.path.basename(path), dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if sync:
                os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _safe_account_name(name):
    a = (name or "").strip().lower()
    if not a or len(a) > 64:
        return None
    if "/" in a or "\\" in a or ".." in a or "\x00" in a:
        return None
    if not re.match(r"^[a-z0-9_.\[\]-]+$", a):
        return None
    return a


def _safe_char_name(name):
    n = (name or "").strip()
    if not CHAR_NAME_RE.match(n):
        return None
    return n


def _acquire_admin_lock():
    if os.environ.get("PVPGN_ADMIN_LOCK_HELD") == "1":
        return None
    try:
        flags = (os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) |
                 getattr(os, "O_NOFOLLOW", 0))
        fd = os.open("/tmp/pvpgn-admin.lock", flags, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    except Exception:
        return None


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
    s = str(s).replace("\r", " ").replace("\n", " ")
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
    lines = []
    for k in keys:
        if k in attrs and attrs[k] is not None:
            lines.append('"%s"="%s"\n' % (esc(k), esc(str(attrs[k]))))
    _atomic_write(path, "".join(lines), 0o600)


def account_path(name):
    """Find an account file by username (case-insensitive)."""
    name = (name or "").strip()
    if not name:
        return None
    if os.path.sep in name or "\\" in name or ".." in name or "\x00" in name:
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
    cdir = account_chars_dir(u)
    chars = 0
    if cdir and os.path.isdir(cdir):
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
        return subprocess.call(["pidof", "bnetd"],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL) == 0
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
    if not was or not os.path.exists("/etc/init.d/pvpgn"):
        return
    for _attempt in range(3):
        try:
            subprocess.run(["/etc/init.d/pvpgn", "start"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
        except Exception:
            pass
        for _ in range(25):
            if _pvpgn_pids():
                break
            time.sleep(0.2)
        else:
            time.sleep(0.3)
            continue
        break
    if (os.path.exists("/etc/init.d/d2gs-pvpgn") and
            uci_bool("d2gs_native_enabled", True)):
        try:
            subprocess.run(["/etc/init.d/d2gs-pvpgn", "start"],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
        except Exception:
            pass


def cmd_accounts_list(args):
    items = [account_public(a) for a in all_accounts()]
    items.sort(key=lambda x: x["username"].lower())
    try:
        page = int(args.get("page") or 1)
    except (ValueError, TypeError):
        page = 1
    try:
        per_page = int(args.get("per_page") or 50)
    except (ValueError, TypeError):
        per_page = 50
    if page < 1:
        page = 1
    per_page = max(10, min(200, per_page))
    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages
    start = (page - 1) * per_page
    return out({"ok": True,
                "accounts": items[start:start + per_page],
                "total": total, "page": page, "pages": pages,
                "per_page": per_page})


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
        email = str(args["email"]).strip()
        if len(email) > 128 or any(ord(c) < 32 for c in email):
            die("邮箱格式不合法")
        attrs[K_EMAIL] = email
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
        reason = str(args.get("reason") or "locked by admin").replace("\r", " ").replace("\n", " ").strip()
        if len(reason) > 128:
            reason = reason[:128]
        attrs["BNET\\auth\\lockreason"] = reason or "locked by admin"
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
    cdir = account_chars_dir(uname) if _safe_account_name(uname) else None
    if cdir and os.path.isdir(cdir):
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
    a = _safe_account_name(account)
    if not a:
        return None
    return os.path.join(CHARINFO_DIR, a)


def list_chars(account=None):
    res = []
    if account:
        acct = _safe_account_name(account)
        if not acct:
            return res
        accounts = [acct]
    else:
        accounts = []
        for a in all_accounts():
            acct = _safe_account_name(a["username"])
            if acct:
                accounts.append(acct)
    seen = set()
    for acct in accounts:
        if acct in seen:
            continue
        seen.add(acct)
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
            cname = _safe_char_name(info.get("name"))
            if not cname:
                continue
            info["file"] = os.path.basename(fp)
            info["account"] = acct
            info.update(inspect_save(os.path.join(CHARSAVE_DIR, cname.lower()), info))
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
    _atomic_write(path, data, 0o644)


def _char_paths(account, name):
    a = _safe_account_name(account)
    n = _safe_char_name(name)
    if not a or not n:
        raise ValueError("invalid account/character name")
    n = n.lower()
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
    if not _safe_account_name(account):
        die("账号名不合法")
    if not _safe_char_name(name):
        die("角色名不合法")
    info_path, save_path = _char_paths(account, name)
    if not os.path.isfile(info_path):
        die("角色不存在: %s" % name)
    data = _read_exact(info_path)
    info = parse_charinfo(data)
    if not info:
        die("角色信息文件损坏: %s" % info_path)
    if (info.get("name") or "").lower() != name.strip().lower():
        die("角色信息与文件名不一致: %s" % name)
    return info_path, save_path, data, info


def _d2_bits_get(buf, bitpos, nbits):
    if bitpos < 0 or nbits < 0 or bitpos + nbits > len(buf) * 8:
        raise ValueError("bit read out of range")
    v = 0
    for i in range(nbits):
        p = bitpos + i
        if buf[p >> 3] & (1 << (p & 7)):
            v |= 1 << i
    return v


def _d2_bits_set(buf, bitpos, nbits, value):
    if bitpos < 0 or nbits < 0 or bitpos + nbits > len(buf) * 8:
        raise ValueError("bit write out of range")
    for i in range(nbits):
        p = bitpos + i
        mask = 1 << (p & 7)
        if (value >> i) & 1:
            buf[p >> 3] |= mask
        else:
            buf[p >> 3] &= (~mask) & 0xff


class _D2BitReader:
    def __init__(self, buf, bitpos):
        self.buf = buf
        self.bitpos = bitpos

    def read(self, nbits):
        v = _d2_bits_get(self.buf, self.bitpos, nbits)
        self.bitpos += nbits
        return v

    def read_string(self):
        out = bytearray()
        while True:
            c = self.read(7)
            if c == 0:
                break
            out.append(c & 0x7f)
            if len(out) > 512:
                raise ValueError("item string too long")
        return out.decode("latin1", "replace")


def _d2_read_prop_list(buf, br):
    for _ in range(4096):
        eid = br.read(9)
        if eid == 0x1ff:
            return
        consec = ITEM_CONSEC.get(eid, 1)
        for sid in range(eid, eid + consec):
            pbits, vbits, _add = ITEM_STATS.get(sid, [0, 0, 0])
            br.read(pbits)
            br.read(vbits)
    raise ValueError("too many item properties")


def _d2_item_parse(buf, pos):
    if pos < 0 or pos + 14 > len(buf) or buf[pos:pos + 2] != b"JM":
        raise ValueError("not an item at %d" % pos)
    base = pos * 8

    def gb(off, n):
        return _d2_bits_get(buf, base + off, n)

    simple = gb(37, 1)
    loc = gb(58, 3)
    eq = gb(61, 4)
    col = gb(65, 4)
    row = gb(69, 4)
    stored = gb(73, 3)
    code = struct.pack("<L", gb(76, 32)).decode("latin1", "replace").strip("\x00 ").strip()
    is_sock = gb(27, 1)
    meta = ITEM_INFO.get(code, ["misc", "", 0, 1, 1, code])
    item = {
        "pos": pos, "simple": bool(simple), "loc": loc, "eq": eq,
        "col": col, "row": row, "stored": stored, "code": code,
        "name": meta[5] or code, "base_name": meta[5] or code, "kind": meta[0], "type": meta[1],
        "stackable": meta[2], "width": meta[3] or 1, "height": meta[4] or 1,
        "is_socketed": bool(is_sock), "quality": 0, "nsock": 0, "socket_count": 0,
        "ethereal": bool(gb(38, 1)),
        "set_id": None, "unique_id": None,
        "children": [], "len": 14,
    }
    if code[:1] == "r" and code[1:].isdigit():
        item["rune_no"] = int(code[1:])
        nm = item["name"]
        if nm.lower().endswith(" rune"):
            nm = nm[:-5]
        item["name"] = "%d# %s" % (item["rune_no"], nm)
    if simple:
        return item

    item["uid"] = gb(111, 32)
    item["ilvl"] = gb(143, 7)
    quality = gb(150, 4)
    item["quality"] = quality
    br = _D2BitReader(buf, base + 154)
    if br.read(1):
        br.read(3)
    if br.read(1):
        br.read(11)
    if quality in (1, 3):
        br.read(3)
    elif quality == 4:
        br.read(11); br.read(11)
    elif quality == 5:
        set_id = br.read(12)
        item["set_id"] = set_id
        if set_id in SET_BY_ID:
            item["name"] = SET_BY_ID[set_id][1]
    elif quality in (6, 8):
        br.read(8); br.read(8)
        for _ in range(3):
            if br.read(1):
                br.read(11)
            if br.read(1):
                br.read(11)
    elif quality == 7:
        unique_id = br.read(12)
        item["unique_id"] = unique_id
        if unique_id in UNIQUE_BY_ID:
            item["name"] = UNIQUE_BY_ID[unique_id][1]
    is_rw = bool(gb(42, 1))
    if is_rw:
        br.read(12); br.read(4)
    if gb(40, 1):
        br.read_string()
    if item["type"] == "book":
        br.read(5)
    br.read(1)
    if item["kind"] == "armor":
        br.read(11)
    if item["kind"] in ("armor", "weapons"):
        maxdur = br.read(8)
        if maxdur > 0:
            br.read(8); br.read(1)
    if item["stackable"]:
        br.read(9)
    item["_pre_socket_abs"] = br.bitpos
    if is_sock:
        item["_sock_field_abs"] = br.bitpos
        item["socket_count"] = br.read(4)
    set_props = 0
    if quality == 5:
        set_props = br.read(5)
    _d2_read_prop_list(buf, br)
    if quality == 5:
        if set_props >= 1:
            _d2_read_prop_list(buf, br)
        if set_props >= 3:
            _d2_read_prop_list(buf, br)
    if is_rw:
        _d2_read_prop_list(buf, br)
    total_bits = br.bitpos - base
    item["_used_bits"] = total_bits
    length = (total_bits + 7) // 8
    nsock = gb(108, 3)
    item["nsock"] = nsock
    p = pos + length
    children = []
    for _ in range(nsock):
        child = _d2_item_parse(buf, p)
        children.append(child)
        p += child["len"]
    item["children"] = children
    item["len"] = p - pos
    return item


def _d2_find_item_list(buf):
    if len(buf) < 0x300 or _d2_version(buf) < 0x5C:
        return None
    try:
        if buf[0x2FD:0x2FF] == b"gf":
            if _d2_version(buf) > 0x5E:
                _ids, end = _parse_modern_stats(buf)
            else:
                _ids, end = _parse_flag_stats(buf, 0x2FD, False)
        else:
            end = 0x2FF
    except Exception:
        end = 0x2FF
    limit = min(len(buf) - 4, end + 800)
    for off in range(end, limit):
        if buf[off:off + 2] != b"JM":
            continue
        cnt = struct.unpack_from("<H", buf, off + 2)[0]
        if cnt > 4096:
            continue
        try:
            p = off + 4
            roots = []
            for _ in range(cnt):
                it = _d2_item_parse(buf, p)
                roots.append(it)
                p += it["len"]
            if p <= len(buf) - 2 and buf[p:p + 2] == b"JM":
                return {"offset": off, "count": cnt, "items_start": off + 4,
                        "items_end": p, "roots": roots}
        except Exception:
            continue
    return None


def _d2_item_where(it):
    if it["loc"] == 1:
        return "equipment"
    if it["loc"] == 0:
        return {1: "inventory", 2: "inventory", 4: "cube", 5: "stash"}.get(it["stored"], "stored%d" % it["stored"])
    if it["loc"] == 2:
        return "belt"
    if it["loc"] == 6:
        return "socket"
    return "loc%d" % it["loc"]


def _d2_item_grid(li):
    used = set()
    for it in li["roots"]:
        if it["loc"] == 0 and it["stored"] in (1, 5):
            for dx in range(it["width"]):
                for dy in range(it["height"]):
                    used.add((it["stored"], it["col"] + dx, it["row"] + dy))
    return used


def _d2_free_cell(used, page, cols, rows, w=1, h=1):
    for y in range(rows):
        for x in range(cols):
            ok = True
            for dx in range(w):
                for dy in range(h):
                    if (page, x + dx, y + dy) in used:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                return x, y
    return None


def _d2_rune_item(code, page, x, y):
    b = bytearray(14)
    b[0:2] = b"JM"
    _d2_bits_set(b, 20, 1, 1)       # identified
    _d2_bits_set(b, 37, 1, 1)       # simple / compact
    _d2_bits_set(b, 48, 8, 101)     # 1.14d item version
    _d2_bits_set(b, 58, 3, 0)       # stored
    _d2_bits_set(b, 61, 4, 0)
    _d2_bits_set(b, 65, 4, x)
    _d2_bits_set(b, 69, 4, y)
    _d2_bits_set(b, 73, 3, page)
    _d2_bits_set(b, 76, 32, int.from_bytes(code.encode("ascii").ljust(4, b" ")[:4], "little"))
    _d2_bits_set(b, 108, 3, 0)
    return bytes(b)


def _equip_supported(code):
    meta = ITEM_INFO.get(code)
    if not meta:
        return False
    if meta[0] in ("armor", "weapons"):
        return meta[1] != "tpot"
    return meta[0] == "misc" and meta[1] in ("ring", "amul")


class _D2BitWriter:
    def __init__(self, buf, bitpos):
        self.buf = buf
        self.bitpos = bitpos

    def put(self, value, nbits):
        while ((self.bitpos + nbits + 7) // 8) > len(self.buf):
            self.buf.append(0)
        for i in range(nbits):
            p = self.bitpos + i
            mask = 1 << (p & 7)
            if (value >> i) & 1:
                self.buf[p >> 3] |= mask
            else:
                self.buf[p >> 3] &= (~mask) & 0xff
        self.bitpos += nbits


def _d2_make_equipment(code, page, x, y, quality="normal", ethereal=False, uid=None, ilvl=None,
                       sockets=0, set_id=None, unique_id=None, magic=False):
    meta = ITEM_INFO.get(code)
    if not meta or not _equip_supported(code):
        raise ValueError("unsupported equipment code: %s" % code)
    kind, typ, stackable, width, height, name = meta
    eq = ITEM_EQUIP.get(code, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    dur, nodur, minac, maxac, mindam, maxdam = eq[:6]
    maxsock = eq[9] if len(eq) > 9 else 0
    quality = (quality or "normal").lower()
    if magic and quality == "normal":
        quality = "magic"
    qnum = {"normal": 2, "socketed": 2, "magic": 4, "set": 5, "unique": 7}.get(quality)
    if not qnum:
        raise ValueError("unsupported quality: %s" % quality)
    if quality == "set":
        row = SET_BY_ID.get(set_id)
        if not row or row[3] != code:
            raise ValueError("invalid set_id for base %s" % code)
    elif quality == "unique":
        row = UNIQUE_BY_ID.get(unique_id)
        if not row or row[2] != code:
            raise ValueError("invalid unique_id for base %s" % code)
    try:
        sockets = int(sockets or 0)
    except (TypeError, ValueError):
        sockets = 0
    if maxsock <= 0:
        sockets = 0
    elif sockets > maxsock:
        sockets = maxsock
    b = bytearray(220)
    b[0:2] = b"JM"
    _d2_bits_set(b, 20, 1, 1)       # identified
    _d2_bits_set(b, 27, 1, 1 if sockets > 0 else 0)
    _d2_bits_set(b, 37, 1, 0)       # extended item
    _d2_bits_set(b, 48, 8, 101)     # 1.14d item version
    _d2_bits_set(b, 58, 3, 0)       # stored
    _d2_bits_set(b, 61, 4, 0)
    _d2_bits_set(b, 65, 4, x)
    _d2_bits_set(b, 69, 4, y)
    _d2_bits_set(b, 73, 3, page)
    _d2_bits_set(b, 76, 32, int.from_bytes(code.encode("ascii").ljust(4, b" ")[:4], "little"))
    _d2_bits_set(b, 108, 3, 0)
    if ethereal:
        _d2_bits_set(b, 38, 1, 1)
    bw = _D2BitWriter(b, 111)
    uid = uid if uid else random.getrandbits(32) or 1
    bw.put(uid & 0xffffffff, 32)
    if ilvl is None:
        ilvl = 99 if qnum != 2 else 1
    bw.put(max(1, min(99, ilvl)), 7)
    bw.put(qnum, 4)
    bw.put(0, 1)                    # icon select absent
    bw.put(0, 1)                    # class affix absent
    if qnum == 4:
        bw.put(0, 11)               # magic prefix id (0 = none)
        bw.put(0, 11)               # magic suffix id (0 = none)
    elif qnum == 5:
        bw.put(set_id & 0xfff, 12)
    elif qnum == 7:
        bw.put(unique_id & 0xfff, 12)
    # rw / personalized / tome fields are absent for generated gear
    bw.put(0, 1)                    # unknown bit before defense
    if kind == "armor":
        defv = maxac if maxac else minac
        if defv < 0:
            defv = 0
        if defv > 2037:
            defv = 2037
        bw.put((defv + 10) & 0x7ff, 11)
    if kind in ("armor", "weapons"):
        md = 0 if nodur else min(255, max(0, dur))
        bw.put(md, 8)
        if md > 0:
            bw.put(md, 8)
            bw.put(0, 1)
    if stackable:
        bw.put(1, 9)
    if sockets > 0:
        bw.put(sockets, 4)
    if qnum == 5:
        bw.put(0, 5)                # set_properties: no extra lists
    if qnum in (4, 5, 7):
        mods = [(127, 2), (0, 25), (2, 25), (3, 25), (7, 100), (9, 100),
                (39, 50), (41, 50), (43, 50), (45, 50)]
        if kind == "armor":
            mods.append((16, 200))
        elif kind == "weapons":
            mods.extend([(21, 30), (22, 60)])
        for eid, value in mods:
            pbits, vbits, add = ITEM_STATS.get(eid, [0, 0, 0])
            if not vbits:
                continue
            bw.put(eid, 9)
            if pbits:
                bw.put(0, pbits)
            bw.put((value + add) & ((1 << vbits) - 1), vbits)
    bw.put(0x1ff, 9)                # end of property list
    length = (bw.bitpos + 7) // 8
    return bytes(b[:length])


def _d2_backup_and_write(info_path, info_data, save_path, old_save, new_save):
    now = int(time.time())
    # Never leave D2_INIT set on a real save: it makes the game refuse the join with 0x9.
    new_save = bytearray(new_save)
    if len(new_save) >= 0x2FF and new_save[0x2FD:0x2FF] == b"gf":
        st = struct.unpack_from("<H", new_save, 0x24)[0]
        if st & D2_INIT:
            struct.pack_into("<H", new_save, 0x24, st & ~D2_INIT)
            _recompute_d2s_header(new_save)
    info2 = bytearray(info_data)
    if len(info2) >= 184:
        ist = struct.unpack_from("<I", info2, 180)[0]
        if ist & D2_INIT:
            ist &= ~D2_INIT
            struct.pack_into("<I", info2, 180, ist)
            info2[138] = (ist | 0x80) & 0xff
    struct.pack_into("<I", info2, 12, now)
    _write_file_mode(info_path, bytes(info2))
    try:
        bdir = os.path.join(DATA_DIR, "bak", "charsave")
        os.makedirs(bdir, exist_ok=True)
        with open(os.path.join(bdir, os.path.basename(save_path) + ".%d.bak" % now), "wb") as f:
            f.write(old_save)
    except OSError:
        pass
    _write_file_mode(save_path, bytes(new_save))


def cmd_char_items(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    _info_path, save_path, _data, _info = _load_char(account, name)
    if not os.path.isfile(save_path):
        die("角色存档文件不存在: %s" % save_path)
    buf = _read_exact(save_path)
    li = _d2_find_item_list(buf)
    if not li:
        return out({"ok": True, "supported": False, "items": [], "count": 0})
    items = []
    belt_items = []
    equipped_belt = None
    belt_slots = 0
    for idx, it in enumerate(li["roots"]):
        eq = ITEM_EQUIP.get(it["code"], [])
        max_sockets = 0
        if it["kind"] in ("armor", "weapons") and _equip_supported(it["code"]) and len(eq) > 9:
            max_sockets = eq[9]
        items.append({
            "index": idx, "code": it["code"], "name": it["name"],
            "base_name": it.get("base_name", it["name"]),
            "kind": it["kind"], "type": it["type"], "simple": it["simple"],
            "quality": it["quality"], "location": _d2_item_where(it),
            "stored": it["stored"], "equipment_slot": it["eq"],
            "x": it["col"], "y": it["row"], "socketed": it["nsock"],
            "socket_count": it.get("socket_count", 0),
            "max_sockets": max_sockets,
            "ethereal": it.get("ethereal", False),
            "set_id": it.get("set_id"), "unique_id": it.get("unique_id"),
            "rune_no": it.get("rune_no", 0), "length": it["len"],
        })
        if it["loc"] == 1 and it["type"] == "belt":
            equipped_belt = {"code": it["code"], "name": it["name"]}
            belt_slots = ITEM_BELT_SLOTS.get(it["code"], 0)
        if it["loc"] == 2:
            belt_items.append({"index": idx, "slot": it["col"], "code": it["code"], "name": it["name"]})
    belt_items.sort(key=lambda x: x["slot"])
    used = _d2_item_grid(li)
    inv_free = _d2_free_cell(used, 1, 10, 4)
    stash_free = _d2_free_cell(used, 5, 6, 8)
    return out({"ok": True, "supported": True, "items": items,
                "count": len(items), "inventory_free": inv_free is not None,
                "stash_free": stash_free is not None,
                "inventory_cells": 10 * 4, "stash_cells": 6 * 8,
                "belt": {"equipped": equipped_belt, "slots": belt_slots, "items": belt_items},
                "version": _d2_version(buf), "size": len(buf)})


def cmd_char_item_delete(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    info_path, save_path, info_data, _info = _load_char(account, name)
    buf = _read_exact(save_path)
    li = _d2_find_item_list(buf)
    if not li:
        die("该存档不支持物品编辑")
    try:
        idx = int(args.get("index", ""))
    except ValueError:
        die("物品序号必须是整数")
    if idx < 0 or idx >= len(li["roots"]):
        die("物品序号超出范围")
    it = li["roots"][idx]
    start, length = it["pos"], it["len"]
    newbuf = bytearray(buf[:start] + buf[start + length:])
    struct.pack_into("<H", newbuf, li["offset"] + 2, li["count"] - 1)
    _recompute_d2s_header(newbuf)
    _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
    return out({"ok": True, "deleted": {"index": idx, "code": it["code"], "name": it["name"],
                                         "location": _d2_item_where(it)},
                "count": li["count"] - 1})


def cmd_char_item_move(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    dest = (args.get("dest") or "").strip().lower()
    if dest not in ("inventory", "stash"):
        die("目标位置只能是 inventory 或 stash")
    info_path, save_path, info_data, info = _load_char(account, name)
    buf = _read_exact(save_path)
    li = _d2_find_item_list(buf)
    if not li:
        die("该存档不支持物品编辑")
    try:
        idx = int(args.get("index", ""))
    except ValueError:
        die("物品序号必须是整数")
    if idx < 0 or idx >= len(li["roots"]):
        die("物品序号超出范围")
    it = li["roots"][idx]
    page = 1 if dest == "inventory" else 5
    cols, rows = (10, 4) if dest == "inventory" else (6, 8)
    used = _d2_item_grid(li)
    # Remove the item's own cells before searching, so it can also be moved within the same page.
    if it["loc"] == 0 and it["stored"] in (1, 5):
        for dx in range(it["width"]):
            for dy in range(it["height"]):
                used.discard((it["stored"], it["col"] + dx, it["row"] + dy))
    pos = _d2_free_cell(used, page, cols, rows, it["width"], it["height"])
    if pos is None:
        die("目标%s空间不足" % ("背包" if dest == "inventory" else "仓库"))
    x, y = pos
    newbuf = bytearray(buf)
    base = it["pos"] * 8
    _d2_bits_set(newbuf, base + 58, 3, 0)
    _d2_bits_set(newbuf, base + 61, 4, 0)
    _d2_bits_set(newbuf, base + 65, 4, x)
    _d2_bits_set(newbuf, base + 69, 4, y)
    _d2_bits_set(newbuf, base + 73, 3, page)
    _recompute_d2s_header(newbuf)
    _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
    return out({"ok": True, "index": idx, "code": it["code"], "name": it["name"],
                "dest": dest, "x": x, "y": y})


def _parse_rune_list(spec):
    spec = (spec or "").strip().lower()
    if not spec or spec in ("all", "*"):
        return list(range(1, 34))
    nums = set()
    for part in re.split(r"[,;\s]+", spec):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                lo, hi = int(a), int(b)
                if lo > hi:
                    lo, hi = hi, lo
                for n in range(max(1, lo), min(33, hi) + 1):
                    nums.add(n)
        elif part.isdigit():
            n = int(part)
            if 1 <= n <= 33:
                nums.add(n)
    return sorted(nums)


def cmd_runes_add(args):
    raw_accounts = (args.get("accounts") or "").strip()
    all_acc = args.get("all_accounts") in ("1", "true", "yes", "on") or raw_accounts in ("*", "all")
    if all_acc:
        accounts = [a["username"].lower() for a in all_accounts()]
    else:
        accounts = [x.strip().lower() for x in re.split(r"[,;\s]+", raw_accounts) if x.strip()]
    if not accounts:
        die("请指定账号，或选择全部账号")
    runes = _parse_rune_list(args.get("runes", "all"))
    if not runes:
        die("没有有效的神符编号（1~33）")
    try:
        qty = int(args.get("qty", "1") or 1)
    except ValueError:
        qty = 1
    qty = max(1, min(99, qty))
    dest = (args.get("dest") or "inventory").strip().lower()
    if dest not in ("inventory", "stash"):
        die("目标位置只能是 inventory 或 stash")
    page = 1 if dest == "inventory" else 5
    want_chars = set()
    for x in re.split(r"[,;\s]+", (args.get("characters") or "").strip().lower()):
        if x:
            want_chars.add(x)
    results = []
    total_added = 0
    for acct in accounts:
        if not account_path(acct):
            results.append({"account": acct, "error": "账号不存在"})
            continue
        chars = list_chars(acct)
        if want_chars:
            chars = [c for c in chars if c["name"].lower() in want_chars]
        if not chars:
            results.append({"account": acct, "error": "没有可修改的角色"})
            continue
        for c in chars:
            info_path, save_path = _char_paths(acct, c["name"])
            try:
                info_data = _read_exact(info_path)
                info = parse_charinfo(info_data)
                if not info or not os.path.isfile(save_path):
                    continue
                buf = _read_exact(save_path)
                li = _d2_find_item_list(buf)
                if not li:
                    results.append({"account": acct, "name": c["name"], "added": 0,
                                    "skipped": len(runes) * qty, "error": "存档不支持物品编辑"})
                    continue
                cols, rows = (10, 4) if dest == "inventory" else (6, 8)
                used = _d2_item_grid(li)
                new_items = bytearray()
                added = 0
                skipped = 0
                for rn in runes:
                    code = "r%02d" % rn
                    for _ in range(qty):
                        pos = _d2_free_cell(used, page, cols, rows, 1, 1)
                        if pos is None:
                            skipped += 1
                            continue
                        x, y = pos
                        used.add((page, x, y))
                        new_items += _d2_rune_item(code, page, x, y)
                        added += 1
                if added:
                    newbuf = bytearray(buf)
                    ins = li["items_end"]
                    newbuf[ins:ins] = new_items
                    struct.pack_into("<H", newbuf, li["offset"] + 2, li["count"] + added)
                    _recompute_d2s_header(newbuf)
                    _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
                    total_added += added
                results.append({"account": acct, "name": c["name"], "added": added,
                                "skipped": skipped, "dest": dest})
            except Exception as e:
                results.append({"account": acct, "name": c["name"], "added": 0,
                                "skipped": len(runes) * qty, "error": str(e)})
    return out({"ok": True, "total_added": total_added, "qty": qty,
                "runes": runes, "dest": dest, "results": results})


def cmd_equip_catalog(args):
    items = []
    for code, meta in ITEM_INFO.items():
        if not _equip_supported(code):
            continue
        eq = ITEM_EQUIP.get(code, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        items.append({
            "code": code, "name": meta[5] or code, "kind": meta[0], "type": meta[1],
            "width": meta[3] or 1, "height": meta[4] or 1,
            "durability": eq[0], "nodurability": eq[1],
            "minac": eq[2], "maxac": eq[3], "mindam": eq[4], "maxdam": eq[5],
            "levelreq": eq[6], "reqstr": eq[7], "reqdex": eq[8],
            "gemsockets": eq[9] if len(eq) > 9 else 0,
        })
    items.sort(key=lambda x: (x["kind"], x["type"], x["name"].lower(), x["code"]))

    def _entry(row, is_set):
        code = row[3] if is_set else row[2]
        meta = ITEM_INFO[code]
        eq = ITEM_EQUIP.get(code, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        e = {"id": row[0], "name": row[1], "code": code, "base_name": meta[5] or code,
             "kind": meta[0], "type": meta[1], "width": meta[3] or 1, "height": meta[4] or 1,
             "levelreq": row[4], "level": row[5] if len(row) > 5 else 0,
             "gemsockets": eq[9] if len(eq) > 9 else 0}
        if is_set:
            e["set"] = row[2]
        return e
    sets = [_entry(r, True) for r in SET_ITEMS]
    uniques = [_entry(r, False) for r in UNIQUE_ITEMS]
    sets.sort(key=lambda x: (x["set"].lower(), x["name"].lower(), x["id"]))
    uniques.sort(key=lambda x: (x["name"].lower(), x["id"]))
    return out({"ok": True, "items": items, "count": len(items),
                "sets": sets, "set_count": len(sets),
                "uniques": uniques, "unique_count": len(uniques)})


def cmd_equip_add(args):
    code = (args.get("code") or "").strip().lower()
    if not _equip_supported(code):
        die("不支持的装备代码: %s" % (code or "(空)"))
    raw_accounts = (args.get("accounts") or "").strip()
    all_acc = args.get("all_accounts") in ("1", "true", "yes", "on") or raw_accounts in ("*", "all")
    if all_acc:
        accounts = [a["username"].lower() for a in all_accounts()]
    else:
        accounts = [x.strip().lower() for x in re.split(r"[,;\s]+", raw_accounts) if x.strip()]
    if not accounts:
        die("请指定账号，或选择全部账号")
    try:
        qty = int(args.get("qty", "1") or 1)
    except ValueError:
        qty = 1
    qty = max(1, min(99, qty))
    dest = (args.get("dest") or "inventory").strip().lower()
    if dest not in ("inventory", "stash"):
        die("目标位置只能是 inventory 或 stash")
    page = 1 if dest == "inventory" else 5
    quality = (args.get("quality") or "normal").strip().lower()
    if args.get("magic") in ("1", "true", "yes", "on") and quality == "normal":
        quality = "magic"
    if quality not in ("normal", "socketed", "magic", "set", "unique"):
        die("不支持的装备类别: %s" % quality)
    ethereal = args.get("ethereal") in ("1", "true", "yes", "on")
    meta = ITEM_INFO[code]
    eq = ITEM_EQUIP.get(code, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    maxsock = eq[9] if len(eq) > 9 else 0
    try:
        sockets = int(args.get("sockets", "0") or 0)
    except ValueError:
        sockets = 0
    if maxsock <= 0:
        sockets = 0
    else:
        sockets = max(0, min(maxsock, sockets))
    set_id = unique_id = None
    item_name = meta[5] or code
    if quality == "set":
        try:
            set_id = int(args.get("set_id", ""))
        except (TypeError, ValueError):
            die("套装装备需要 set_id")
        row = SET_BY_ID.get(set_id)
        if not row or row[3] != code:
            die("无效的套装编号")
        item_name = row[1]
    elif quality == "unique":
        try:
            unique_id = int(args.get("unique_id", ""))
        except (TypeError, ValueError):
            die("暗金装备需要 unique_id")
        row = UNIQUE_BY_ID.get(unique_id)
        if not row or row[2] != code:
            die("无效的暗金编号")
        item_name = row[1]
    width, height = meta[3] or 1, meta[4] or 1
    want_chars = set()
    for x in re.split(r"[,;\s]+", (args.get("characters") or "").strip().lower()):
        if x:
            want_chars.add(x)
    results = []
    total_added = 0
    for acct in accounts:
        if not account_path(acct):
            results.append({"account": acct, "error": "账号不存在"})
            continue
        chars = list_chars(acct)
        if want_chars:
            chars = [c for c in chars if c["name"].lower() in want_chars]
        if not chars:
            results.append({"account": acct, "error": "没有可修改的角色"})
            continue
        for c in chars:
            info_path, save_path = _char_paths(acct, c["name"])
            try:
                info_data = _read_exact(info_path)
                if not os.path.isfile(save_path):
                    continue
                buf = _read_exact(save_path)
                li = _d2_find_item_list(buf)
                if not li:
                    results.append({"account": acct, "name": c["name"], "added": 0,
                                    "skipped": qty, "error": "存档不支持物品编辑"})
                    continue
                cols, rows = (10, 4) if dest == "inventory" else (6, 8)
                used = _d2_item_grid(li)
                new_items = bytearray()
                added = 0
                skipped = 0
                for _ in range(qty):
                    pos = _d2_free_cell(used, page, cols, rows, width, height)
                    if pos is None:
                        skipped += 1
                        continue
                    x, y = pos
                    for dx in range(width):
                        for dy in range(height):
                            used.add((page, x + dx, y + dy))
                    new_items += _d2_make_equipment(
                        code, page, x, y, quality=quality, ethereal=ethereal,
                        sockets=sockets, set_id=set_id, unique_id=unique_id)
                    added += 1
                if added:
                    newbuf = bytearray(buf)
                    ins = li["items_end"]
                    newbuf[ins:ins] = new_items
                    struct.pack_into("<H", newbuf, li["offset"] + 2, li["count"] + added)
                    _recompute_d2s_header(newbuf)
                    _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
                    total_added += added
                results.append({"account": acct, "name": c["name"], "added": added,
                                "skipped": skipped, "dest": dest, "code": code,
                                "item_name": item_name, "quality": quality,
                                "sockets": sockets})
            except Exception as e:
                results.append({"account": acct, "name": c["name"], "added": 0,
                                "skipped": qty, "error": str(e)})
    return out({"ok": True, "total_added": total_added, "qty": qty, "code": code,
                "item_name": item_name, "quality": quality, "sockets": sockets,
                "ethereal": ethereal, "dest": dest, "results": results})


def _d2_apply_sockets(buf, it, target):
    if it["is_socketed"]:
        newbuf = bytearray(buf)
        _d2_bits_set(newbuf, it["_sock_field_abs"], 4, target)
        _recompute_d2s_header(newbuf)
        return newbuf
    pos = it["pos"]
    old_len = it["len"]
    rel = it["_pre_socket_abs"] - pos * 8
    used = it["_used_bits"]
    old = buf[pos:pos + old_len]
    new_len = (used + 4 + 7) // 8
    nb = bytearray(new_len)
    for i in range(used):
        bit = _d2_bits_get(old, i, 1)
        dst = i if i < rel else i + 4
        _d2_bits_set(nb, dst, 1, bit)
    _d2_bits_set(nb, rel, 4, target)
    _d2_bits_set(nb, 27, 1, 1)
    newbuf = bytearray(buf[:pos] + bytes(nb) + buf[pos + old_len:])
    _recompute_d2s_header(newbuf)
    return newbuf


def cmd_char_item_socket(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    info_path, save_path, info_data, _info = _load_char(account, name)
    buf = _read_exact(save_path)
    li = _d2_find_item_list(buf)
    if not li:
        die("该存档不支持物品编辑")
    try:
        idx = int(args.get("index", ""))
    except ValueError:
        die("物品序号必须是整数")
    if idx < 0 or idx >= len(li["roots"]):
        die("物品序号超出范围")
    it = li["roots"][idx]
    if it["kind"] not in ("armor", "weapons"):
        die("只有头盔/护甲/盾牌/武器等装备可以打孔")
    eq = ITEM_EQUIP.get(it["code"], [0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    maxsock = eq[9] if len(eq) > 9 else 0
    if maxsock <= 0:
        die("该装备基础类型不支持打孔")
    try:
        target = int(args.get("sockets", "1") or 1)
    except ValueError:
        die("孔数必须是整数")
    target = max(1, min(maxsock, target))
    if it.get("nsock", 0) > 0:
        die("该装备已镶嵌物品，无法修改孔数")
    newbuf = bytearray(buf)
    changed = False
    if it["is_socketed"]:
        if it.get("socket_count", 0) != target:
            newbuf = _d2_apply_sockets(buf, it, target)
            changed = True
    else:
        newbuf = _d2_apply_sockets(buf, it, target)
        changed = True
    if changed:
        _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
    return out({"ok": True, "index": idx, "code": it["code"], "name": it["name"],
                "sockets": target, "max_sockets": maxsock, "dest": _d2_item_where(it)})


def _potion_supported(code):
    meta = ITEM_INFO.get(code)
    return bool(meta and meta[0] == "misc" and meta[1] in ("hpot", "mpot", "rpot", "spot", "apot", "wpot")
                and (meta[3] or 1) == 1 and (meta[4] or 1) == 1)


def _d2_make_belt_potion(code, slot):
    b = bytearray(14)
    b[0:2] = b"JM"
    _d2_bits_set(b, 20, 1, 1)       # identified
    _d2_bits_set(b, 37, 1, 1)       # simple / compact
    _d2_bits_set(b, 39, 1, 1)       # simple-item flag present on real potions
    _d2_bits_set(b, 48, 8, 101)     # 1.14d item version
    _d2_bits_set(b, 58, 3, 2)       # loc = TUCKED (belt)
    _d2_bits_set(b, 61, 4, 0)
    _d2_bits_set(b, 65, 4, slot & 0xf)
    _d2_bits_set(b, 69, 4, 0)
    _d2_bits_set(b, 73, 3, 0)
    _d2_bits_set(b, 76, 32, int.from_bytes(code.encode("ascii").ljust(4, b" ")[:4], "little"))
    _d2_bits_set(b, 108, 3, 0)
    return bytes(b)


def cmd_belt_edit(args):
    account = (args.get("account") or "").strip().lower()
    name = (args.get("name") or "").strip()
    mode = (args.get("mode") or "fill").strip().lower()
    code = (args.get("code") or "rvl").strip().lower()
    if mode not in ("fill", "clear"):
        die("模式只能是 fill 或 clear")
    if mode == "fill" and not _potion_supported(code):
        die("不支持的药水代码: %s" % code)
    info_path, save_path, info_data, _info = _load_char(account, name)
    buf = _read_exact(save_path)
    li = _d2_find_item_list(buf)
    if not li:
        die("该存档不支持物品编辑")
    belt_slots = 0
    for it in li["roots"]:
        if it["loc"] == 1 and it["type"] == "belt":
            belt_slots = ITEM_BELT_SLOTS.get(it["code"], 0)
            break
    if belt_slots <= 0:
        die("角色没有装备可用的腰带")
    old_belt = [it for it in li["roots"] if it["loc"] == 2]
    newbuf = bytearray(buf)
    if old_belt:
        for it in sorted(old_belt, key=lambda x: x["pos"], reverse=True):
            del newbuf[it["pos"]:it["pos"] + it["len"]]
    count = li["count"] - len(old_belt)
    struct.pack_into("<H", newbuf, li["offset"] + 2, count)
    added = 0
    if mode == "fill":
        li2 = _d2_find_item_list(newbuf)
        if not li2:
            die("移除旧腰带物品后无法定位物品列表")
        new_items = b"".join(_d2_make_belt_potion(code, slot) for slot in range(belt_slots))
        ins = li2["items_end"]
        newbuf[ins:ins] = new_items
        struct.pack_into("<H", newbuf, li2["offset"] + 2, count + belt_slots)
        added = belt_slots
    _recompute_d2s_header(newbuf)
    _d2_backup_and_write(info_path, info_data, save_path, buf, newbuf)
    return out({"ok": True, "mode": mode, "code": code, "belt_slots": belt_slots,
                "cleared": len(old_belt), "added": added,
                "potion_name": (ITEM_INFO.get(code) or ["", "", "", 1, 1, code])[5]})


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
    # D2_INIT (bit 0) means "character has never been played". The engine clears it on
    # first entry and refuses a join with 0x9 if it is set on a real (non-stub) save.
    # charinfo often keeps the old bit, so never copy it back from charinfo.
    if not (legacy_stub or modern_stub):
        status &= ~D2_INIT
    else:
        off_st = 0x24 if ver >= 0x5C else 0x18
        if len(save_orig) >= off_st + 2:
            old_st = struct.unpack_from("<H", save_orig, off_st)[0]
            status = (status & ~D2_INIT) | (old_st & D2_INIT)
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
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o644
    _atomic_write(path, "".join(out_lines), mode, sync=False)


def q(s):
    s = str(s).replace("\r", " ").replace("\n", " ")
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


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
    maxconn = max(32, intopt("max_connections", 600))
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
    _conf_set(bnetd, "hide_pass_games", "false")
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
        _conf_set(d2cs, "hide_pass_games", "false")
        _conf_set(d2cs, "gamelist_showall", "1")
        _conf_set(d2cs, "maxgamelist", "100")
        _conf_set(d2cs, "motd", q(_d2cs_motd_clean(uci("d2cs_motd", D2CS_MOTD_DEFAULT))))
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
        try:
            rmode = os.stat(realm_file).st_mode & 0o777
        except OSError:
            rmode = 0o644
        _atomic_write(realm_file, "".join(kept), rmode, sync=False)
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
                "d2gs_native_max_games": int(uci("d2gs_native_max_games", "64") or 64),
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
    max_games = max(1, min(64, _int("d2gs_native_max_games", 64)))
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
    tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "d2-gateway.py")
    try:
        with open(tpl, "r", encoding="utf-8") as f:
            script = f.read()
    except OSError as e:
        sys.stderr.write("无法读取网关脚本模板 %s: %s\n" % (tpl, e))
        return 1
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


_D2GS_GAMES_CACHE = "/tmp/pvpgn-d2gs-games-cache.json"
_D2GS_LOG_INIT_TAIL = 8 * 1024 * 1024


def _d2gs_state_new():
    return {"games": {}, "acct": {}, "char": {}}


def _d2gs_state_reset(state):
    state["games"] = {}
    state["acct"] = {}
    state["char"] = {}


def _d2gs_apply_line(state, line):
    if "starting Redivivus server:" in line or "HOST EXITING" in line:
        _d2gs_state_reset(state)
        return
    m = re.search(r'rd_game_create\("([^"]*)"\).*-> ok id=(\d+)', line)
    if m:
        name, gid = m.group(1), m.group(2)
        old = state["games"].get(gid) or {}
        state["games"][gid] = {"name": name, "players": old.get("players", [])}
        return
    m = re.search(r'game closed id=(\d+)', line)
    if m:
        gid = m.group(1)
        state["games"].pop(gid, None)
        for key in list(state["acct"]):
            if str(state["acct"][key].get("gameid", "")) == gid:
                state["acct"].pop(key, None)
        for key in list(state["char"]):
            if str(state["char"][key].get("gameid", "")) == gid:
                state["char"].pop(key, None)
        return
    m = re.search(r'player enter game=(\d+) ([^/\s]+)/(\S+) level=(\d+)', line)
    if m:
        gid, acct, char = m.group(1), m.group(2), m.group(3)
        g = state["games"].setdefault(gid, {"name": "", "players": []})
        pair = [acct, char]
        if pair not in g["players"]:
            g["players"].append(pair)
        state["acct"][acct] = {"gameid": gid, "char": char}
        state["char"][char] = {"gameid": gid, "acct": acct}
        return
    m = re.search(r'player leave game=(\d+) ([^/\s]+)/(\S+) level=(\d+)', line)
    if m:
        gid, acct, char = m.group(1), m.group(2), m.group(3)
        g = state["games"].get(gid)
        if g:
            try:
                g["players"].remove([acct, char])
            except ValueError:
                pass
        if str(state["acct"].get(acct, {}).get("gameid", "")) == gid:
            state["acct"].pop(acct, None)
        if str(state["char"].get(char, {}).get("gameid", "")) == gid:
            state["char"].pop(char, None)


def _parse_d2gs_games_log(path):
    """Reconstruct native D2GS rooms/players from d2gs.log.

    server.dat is maintained by bnetd and never sees native D2GS rooms, so
    Games=0 and [USERS] has no gameid even while rooms are running.  d2gs.log
    records rd_game_create(..., id=N), player enter/leave and game closed;
    use an incremental /tmp cache so the 3s status poll only reads new lines.
    """
    empty = {"games": [], "by_acct": {}, "count": 0}
    if not path:
        return empty
    try:
        st = os.stat(path)
    except OSError:
        return empty
    cache = {}
    try:
        with open(_D2GS_GAMES_CACHE, "r", encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    valid = (cache.get("path") == path and cache.get("dev") == st.st_dev
             and cache.get("ino") == st.st_ino
             and isinstance(cache.get("offset"), int)
             and 0 <= cache.get("offset", -1) <= st.st_size
             and isinstance(cache.get("state"), dict))
    if valid:
        state = cache["state"]
        state.setdefault("games", {})
        state.setdefault("acct", {})
        state.setdefault("char", {})
        offset = cache["offset"]
    else:
        state = _d2gs_state_new()
        offset = 0
        if st.st_size > _D2GS_LOG_INIT_TAIL:
            offset = st.st_size - _D2GS_LOG_INIT_TAIL
            try:
                with open(path, "rb") as f:
                    f.seek(offset)
                    b = f.read(65536)
                nl = b.find(b"\n")
                if nl >= 0:
                    offset += nl + 1
            except OSError:
                offset = 0
    changed = not valid
    if st.st_size > offset:
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                raw = f.read(st.st_size - offset)
        except OSError:
            raw = b""
        nl = raw.rfind(b"\n")
        if nl >= 0:
            chunk = raw[:nl + 1]
            for line in chunk.decode("utf-8", "replace").splitlines():
                _d2gs_apply_line(state, line)
            offset += len(chunk)
            changed = True
    if changed:
        try:
            tmp = "%s.tmp.%d" % (_D2GS_GAMES_CACHE, os.getpid())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"path": path, "dev": st.st_dev, "ino": st.st_ino,
                           "offset": offset, "state": state}, f)
            os.replace(tmp, _D2GS_GAMES_CACHE)
        except Exception:
            pass
    games = []
    for gid, g in (state.get("games") or {}).items():
        try:
            sort_id = int(gid)
        except Exception:
            sort_id = 0
        players = []
        for pair in (g.get("players") or []):
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                players.append({"account": pair[0], "char": pair[1]})
        games.append({"id": str(gid), "name": g.get("name") or "",
                      "players": players, "_sort": sort_id})
    games.sort(key=lambda x: (x["_sort"], x["name"]))
    for g in games:
        g.pop("_sort", None)
    by_acct = {}
    for acct, info in (state.get("acct") or {}).items():
        if isinstance(info, dict) and info.get("gameid") is not None:
            by_acct[acct] = str(info.get("gameid"))
    return {"games": games, "by_acct": by_acct, "count": len(games)}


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
    d2gs_log = nd.get("log") or os.path.join(DATA_DIR, "d2gs.log")
    d2rooms = _parse_d2gs_games_log(d2gs_log)
    if d2rooms.get("games"):
        existing = status.get("games") or []
        seen = set()
        for g in existing:
            seen.add((str(g.get("id", "")), str(g.get("name", ""))))
        user_tag = {}
        for u in (status.get("users") or []):
            acct = (u.get("username") or "").lower()
            if acct and u.get("clienttag"):
                user_tag[acct] = u.get("clienttag")
        for g in d2rooms["games"]:
            key = (str(g.get("id", "")), str(g.get("name", "")))
            if key in seen:
                continue
            tag = ""
            for pl in (g.get("players") or []):
                tag = user_tag.get((pl.get("account") or "").lower(), "")
                if tag:
                    break
            g["clienttag"] = tag or "D2XP"
            existing.append(g)
            seen.add(key)
        status["games"] = existing
        status["games_count"] = len(existing)
        by_acct = {str(k).lower(): str(v) for k, v in (d2rooms.get("by_acct") or {}).items()}
        for u in (status.get("users") or []):
            acct = (u.get("username") or "").lower()
            gid = by_acct.get(acct)
            if gid and not u.get("gameid"):
                u["gameid"] = gid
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
    if d2rooms.get("count"):
        d2gs_games_current = d2rooms["count"]
    if d2gs_games_max is None and nd.get("max_games") is not None:
        d2gs_games_max = nd.get("max_games")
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

D2CS_MOTD_DEFAULT = "歡迎來到暗黑破壞神2戰網！祝大家遊戲愉快！"
D2CS_MOTD_MAX = 511
S2T_B85 = "c-kFWXR@<Av)sCK&N=4<w!y~O#(?o+zB8f!-6dQ-Z`CPE9?f+3jD#3foxh-{t;=7~&{FX)XrnOu3%YbG{RI==U;lzBH8+33jOX{iU@lMZFEBrsf5DFO)?cuviT@WIX<+{aHl?b6!A<Y2zrfex=`RQ+6aEEXgu}le(Ng*EQ$iU3eaezpf1jFUn}44cpE7@+9t|#kpOySNf1fpS#`D0_;O}!&@BR0=|Am>quq>tPU)bP5{1-NLeEbXBn0kNV=r0`qg_FN<@fRMYxA_Y#>CgW{PY?EA_|#qW7X~yjo<GXv{-Qi(^M6r+vi-lPLCNATYX2pJzo<*8@?T_AF7+2(DAoRp-jx0P#Y34TfANTN_Fp`v-Tp70@GScmPbuU7#S6-e{^BL2%YX5TGLOG_{r59I+rMA$FWyn+{TJ^kmHLYhlsf;#N6HNTVw=+6zxe$3E&hGGIQRa(W9&wM-z{aXf8RZ2%YVu0@3;C(wtva%FEN(=Uvi-I^DjA4+W$*Vlr^#~%9Z{Sqq+Z=Tqu|MORkg~{rwDk`tNt3T<`C9qFns<vnW;g`x(#o-|tMR(%;W`mMIld=1Hl9G6|(GlyNB?Q8q*Agt8|}n~E(dv!h&tGJDEJlsQtaMHz$XQO2-`lwFuyDEFg$hw^R8*C;=r{E+e!L?_DMbabWs1H&2ReJzzJ|IwO9`3SoT<-bx7sF0><o(g%&AE{6xZ%u_76)IF1lY6GZRHHf-W}0|ZaB*;`;OTl!g$Lh5Dm?j-rb0x;Iu%p=K2b5pnJ*O!91f^h=2uL`CYx<sZ1bl=MKhRDaYdhmiaR_WR6OHxq~eteZ7RA{yi@T-`63k~?i&9e+CM7QwGvUOLzOI*MpP+NX-wrJl_pf4QfW%%CzV!IvZ-{Y(w<5eDi5i2rE-o+A1XJf^rcFLO3DAaCo27@QloN;%087dRB2PWMP-M|ZK~9%yr=S<%15dcsWPW(K$V4>rLU~1I;P5os&}fKsM@E>ovKf&cvMYO<w4a2Ren@84ppj}pA)KDR7+7cqS}FKSE@NwyHhQsdWvch3TLV}wCPg4N%bDp`!sN<KG4UO>Z`x6v20{|r23A{i%>smaZmNLuBTM@sUA^1r1ys!8H!fa$W!#7MuD$yYLuzrQKL%RE;VY@xKg7|jWIP^NE+1WQ<SF02*nmPHWX#3v89GjjRQp`YMdyVP{X1qM-7LfIW>L~Y^j;1W{#Q}YG$cfz`RV&BIX5Z)-WAYvn}J8nj>{8)EskvM9q~9%=o6okeV-T8~?YCm(={w$V7c<bfZ>U?jE(w2~eX}mnKDO^{Jhq){uq`YHg`Eq1K7U0ktk_c6iIB{*qcgwI0-NQR_wR4vhk8cWGLpcArK)Y7b~~p!Se@IckrnyQcP-Ix)4UG%QeiM#Bkpnrf}6Gp5OjI#ZgYs57VWoH{#db*OXFvqPN#pAU8GSpKNnrv8Gu9U8Bw+ojQyx;+}csN1LUfx1Jzrl~uou}9q*O={FNXnX1|Y2Z<BN~0O|<}|EOZ$%@AdTZ)$sJEe^MZFyjCe-i#%d3B+(SZ6F8WyR4rD=-#4!%d~yEHNmH=35I@6+f@{eVU;4Kmn0X>g`imIiMc`!q0Bt<xZ($%BSxnx<*^ps@)b(b&k|(d0#=J5Ad(Hahz>+0rya(+$l=G`-TSLsK(r)6}O~ou*Hk6>0jVS(T;<%?30p(5y?dt)|WRL)$UULR$GWZ_;)_^C7J(G@sBaPxC2li!`6nc0=<yZ7rHFXl=$z+B|5!qRosJIod91k*Dp776sZ)XwjkVh!zLhB($(-RiVY1Hs*Py<(d{QZC<pv)3!<rkJe3E__P|(azyJ6EyuKN(9*EaY1O9nhgN;sIJ7p%Hf_dIHUo#YE^Tj`_GtTHC#LO-wjpf;+QziY>9|k3B4x}crcUNy-z{mkqMeV`m3D#JMcRF6m(VVxy-oWx?Je48Xy2lJmG%zp2U2g)eoy-&9SU@q)1gS#fet0IzjUzZ{G@|T=OG==WV>`6(y>m*5A9<*<;Y6YDNojwP6fJ@=v1UjjZP)Hn&+KPQ#yHMAL-=NIU?&p=O0-<U2bGO=~5-@MVEkVo9vkED_yd5?$BjT=N?@Q>76cPI*0#aFR6d*mp5H@bRE<6OxFWl1G?ID{gIO<_ejp1+!r|uau4LJ$bFKtCf6dz=7LAgnH-0lFS!?T5`A>ZHU1lNKXj{;8_}&wZcMiZxj))|=~kdyk#0RHC3G|E^`zUJMnk$CY30(*r`wxu0p06#`^t1p_YB>4bkEYgOZPI}XLPU7y+HQ`-7j=E4jZ~3=zgO6kIeVQOY_wuFQa$!@fy&pNZyeAA$cQu_~cFK*&=UBj~96sy$9r7=@pXqpx2kYFZmbpe)O)=BTKInJ#zFq(qm1JFPWqGwV}t3UMqU+$v5Kzy*u=9>2V`JLoY*=CBII-iE_v{$T@nB=oQd&La!b@=k!X`J5TQ(y)7)7^mgfeqaaP6Ed_ZpEnHBd;7mc2K3NJ{6g(&x$t|H^MxP}G2MS(fdc04H0*5}v^G=@&1rdEl6vXry(kDX&n?4?yQ|t5kGa;YQG<)><QM9Enr;Q4Q1<t=HY>{cM!Zt-~3cD1ZDeQ5vOyQWKC4~zlEee+uZ77V%v}dLti!6#$7*r|Fh&hPjEN^oZw<+$B>A2!2nf~fqBhypG4~kv-HYonkw?uJB@teLKHoNQFmHvyqebjRFUD9_&-vgOO>wBWFN8gB&4<%_zo|NP$X;adtWJSLM7hd#hviXkuj$FvlFX3FmsT3FAoJw=P%Bc+J&z#C~!QoVn^ERjQoOyDpz&W2&GcL3^6-n^rRLsRCr+!?lak|Q-6sJ3!E^zw6#UiI)oLzG|;QW%)A1<Ca9dho?>4>utr(@3EIsN6V$C(3X48@sqC(c~B7;xsw`3Gkl&MY|Na^cL`3akldk6bi?C(e&JYjM%z?3oJ{&R#e-<E)7?J`NYm)8+h@b1Tl*Ik)4&j&lbtbU63Jdc^rQ7Zc8#9%;a)k1B4t*x}-fi)QWWTq<y>$R(3ek4sH1d0ZND>ByxKmu_6TaLMA5%cVP)-duWdxy>Dq%OgDv+4MQfH<vB$`dqfTe&+I-8(A)2xH;kSjk^g~Cfqr5Wy;kmSC-s<ab?Br2UphI$Z=)EEo0f~_05$%t?pdSbGOIUC3i1e-EgnT)h#zuT-|dw&D8_<%<Pf7H?E$zv*)T|FLEuzjVaeA+;+J(<=&QSGj0sIHs?;lwFP$~t}VG{#w+f0xwhtRm1`UB7~_^3W3KJEyW-lOn-13w+-Y)s&NYkcCbq=&CAaEaUvuZj^$j<tT;FnQ$aROi6K*`Xo8yMh?KU^w-1WE-aL2%g+>W>rb9=_kFZWDY5^g=Y`Qy%mTPg01xs~Sbom&}h8;Tq^U2f&MXLBp$-i+Hh?#;PvEIDo$xN885+!}DZ#9f!$74Gf0V|)hOG3(Oe&Xaou?idYk?gZS8xnppq+@1Z;dUAKcUDFt^xpLuNhkG0D*SP=W{)GEo?oWA;;l9O#0{3s+4|q_;x5|Sq5BfY9;<D#~nZ5Af%7Zr#SCU)v@TjE<4_`da@bJyk6%PZRjCeHWX^}@yp4@p9^LWmqFHcWAO0af$T;*|@#~q$tc--Zw8TWXa<8hxSB_0oWQszm9Cug4I|8Hxy-Q>vA0nc1rcX{UXDd1Vi){^Hbc0!(KFg3T_EMF=-U-7Za^EGegJU92Q0?$vpH+G8;HqURAY4ak@`zJ4Qe5~?f!KXYgHhfy}V$0hhFZO)4d2!^;h!-c`4tQbnvCfM#@4LLX@@C14JKHWVXME1`a>aJQ%P-qyUZr@`<5ixQPhJ)IH0D)_w?|%;`8?%Sh0hOORe8JQRgKRlUN!h^#!bHDc-7|9hgSpMdb}EP-dNsz+VU#lONZAh-Zgo>W~;>O4ew99-m=}}^^OleUhmne^7_E1kk?1HXS_b~@xg10PibD;e0uQaK)VfZVzwRLB)om`=Euh!Z&Pe<c$?;p$J-2F7QDU7X~w%WA5XlS^D*Y#lFxJAnc5!NfE-`E+wrBzyEC7Dyt}fs;hn=rhxaj`x_rp-Wx$6#A3Q!3`F!C+iO&;0m^uV}nDgn##|hg@K2F(=__$>I!N(P!k9@M(GO#Y&TRz?S9I<6q<jj^Cn>0Us?y?p0dBJu|Zf~|Nw$pss@O90X9bcDxIr6o|*O(oT9rJ<zu~TGc$4-@<5j!1r7VLD{aoCx#b7p7Fj?0eEZh_r2yD4@v`pvN0m;Q#`F%PoruK8AC_sQ;$-PiwZ-51}Ae5>)T$G0utHheqt&EngIZyw*w1-D2wm+xhcH+*07ea!bAe~jhB{)@dOhjaGU>~+}NN;=Elj^hb?dr2Alf!{WJM~-srojBOAXK`3!&*tdDj~x3JKNkEO@x$i#gdZ<XjO8t<BR>L38GFdTm>-d(%KV7=+vdlYlN~=2eihkI^S8%-N78NfW3g?1X8HNyXP)07KMNfH_*rE0@;poYS@5&Wp~KG#|I+-da&X~iofBhe@Ndb_rlgwuY;hFvv&})m&kjccKfC-hus!~|{Ot2@#;**mhy1GX=g6-Kzsz{bza78koD})B;P;DPOOChvTJiVCuQdk;er-5>@N3J#m|x~bTjSS(zb5L)i9tAV?D5OuB*pI(CwC4i{C;v!<M*C}I>#3d8e%@_L5t&ngEl8C4tgA?IT%RFq%-8m<G@t-%t3&3g+Ga;xBU5W7;~8B--N>~e{US-`4_V3hT<oOMUE>R4f*@#Xu?s#(SjqFqot%Rj#iS+akS>>$I(ViTM_NpG$7HQe`k&kk~WE)_;=^XlJtlpo09{_J4u_w3z9O=qNJAmtxC${Z=HWP{*M3cf$xmJQ~sX#o8qr8sRJidF^x<zlT^aLwxkSfM^b%BHzhrn^p&H$q+KbNB>lwPJWY0AN&lpHkW5PQ7s-^R)RN3Vie<^nB;S$DTna<Ud=M=p6HDIMzfwpfo0d{tvKc8&C7YG3FWIRSuaaF#ek|F8<Soe_rPz_|Ns4L7T2eGVXDOQ5ixgwYUZrrCTwn5g$r;9(<VI3VB=1WhFNLNQBQfnpZYm{DGNF{-QVOM<qOc<6x|By!K1gLM<)@UtQVykZluAV^8>zgcnv%*}>Tjt8Qcp|eBQ;|zN%bq$xzru0E~I{w>P6}&sa~b}k*Xv0yi{GO+fuzrZ7kKh)N@kxq!vjnEA_L~8d85stuOUhYHMkvq-N{=BDJ%6U8!AkzLc85iKKp&dMJ&ybhgqMOXn$#iL^V?m`dB0h9m8&G+gQ2q;ZpGB8|JWJ!yo}`AV}Ttx%e6={BW#lg?S1p0s|_YDi}-t)_I!(rQV2E3H_%6=}buy_5D^ItOV7(lLJx>Gq`Ck?usgj`aG{b){F6-V@VEdXe<c($Di`BYj^6MHviaypzFD#u*tbWptFmO2#7@tYuV}!9~W#a+Q%M14l+{8Mrd4%HS@On+$vzCNeC^_$I@$497C;$ao{efs8UTJju8qLt92&8J=Zal;J~$o(w-S3}uv;aal$M85!82j21E)$taSMEn_3Y_}^ue$k@#OWPFwJLdKSi*D~~Fyp^#LW_&!Eq-BzkNn0ipnHW`}OpGy*X;Y>PnYQpTm%_G8w=x}Qw<^=2OlLA3$#f^Px-3RAJIHJ=vx_XdGEZrHDD$+;XEJZed?E9;EMl1_GPh+>ki|<D9a$`7VaakL%d;$9S-xazo{8)X$WL|$S*2uil~r0cv8)ENoyck^>yxY|vUX)PlT9G2P<FPgBH7(#Wn#~=PRXtz>$I$Avd+u$E9<^&ELjg^y_5A&w#G7+ZCln8+2v&I$R?EaQ?@HvzhzgDO<i_l*-T}7l+8@GTiM+4iDehd!I6Dd4r|#r<j|LWUydW$Z{%>3y(@=??B8;@%RZ1pT@EQZE#;7t{Z9^gIoNWDFx|+}ApGQ5kW)#HbvZe5bj7O6@g}Fc9KT{2pG2&coC;!H<<yW<UQS!FYI1srWr@`mYc1B|->mf(+Yvh}=Ze^MIp@W0i2W41Ew(H6OwKv6=VDu8@5K(qKFGN!_EqecoXsI-o&&u%<h+pcOD<V)cXFx9wJw*QTnlpP%k?OiP@Jk<V!5y6lE~eXYg^p1Tqoi_<T@4CSY~qj$aOAGQ?4Jm*W?<DYe0<uPOd+3SK_4Pwic%=_pvw!xuwK8idz-uB=?y(mfRh2Y`HDOIm_)VZd-0!al3M>i|feU$aCdx=<Z_9joU!(w%pTlU&`H=hcEXC>xJB7IhMqm$>Sy7TppfyJMo_4+45M3=g8wIkF-3@R1s$9Jj&vI<x$73B>qv}6?wiTc*#4Kpf5o|-nM)kEYo6c>gMnam-6^XxROUA;adEHgd6em5^lxMNVt=5AmLv8qJ#(Wa}plKpGbHTza*h0<^&FH@lz6>#V<>Ek+&=1Rs5NRj`$-9UGaMo-o)=qco%;tp(n4qgb(ozyD$D+!lwkr@{(5|;amKvgn{^D2|wajB@D%1OBjj&lrR?G==qA@k}wg!E8$Px6NysdhZ3d5_aw@Qf0rmLZ(pLEJab|`cK$=6g7`Oyit_16RFY>#qOt@niA;$K5>>^tJyA`bDT(Uhe<W(i$2^<z>PplS|0hvfUTKLs@;ph@m8XgA$#X7IUp@<o2J$rcLwPnN8p+3&Xe`fzL=$;#B$~?8Xqd@!Ezw+_eKDWWr-@q1)2Lm^%V=23D=VfqcpBcVe2nK#UNwpK@@k6d5S~+sj$+>5=p?U_m_8v$B(mk*k?1ThGdA@%YOfNSC`VqVCa%1z65ZtWmFSLzQR~Uu)Z`%_OCn!hSBakTGTE8>UnF|V$7l%TWi)@}<w_LF%jk*ZwUsEA*G!_XydsGbd6|5F@>)rpl9w-WTHZy8Gx8owZ0bLhI4AFs#CdsNBsN=XCUH^TABjuy_9QOLdoFS1-_DGy^4UmSllMX5y1W(=H{@-eO?kg0Zv9*3xGnFy#2pE$5_jcoN!*jSVK*E5E%89!Cy9shUQ0ZZ_g3Pu1Z9aQ5=<qYO0bl8CV^p`OK_HWA%Ri2l)$j8By38&mf$M!MuLjOTM61?x-av+i1!j0%?Amd5+5Zn%1;t@B{ubUBsMQpLE^J~@)BPpEJ=Kok5TK$$K>V8rz7$0-y0X-#k7&JC!d?drv9$PzI+}Mn~gn^Z$`c~`I<fE$#*D8UcM9g-sHQH?^{e?mlPyPOHz_#Dal@vwInA=wvz1RH<I5+eq;H4<u{SvMN=D1Ihs0Z%8Ua|KQt9_davn>reB(_YC6$$P1A2p*ERjobWhW+rY%iBHEnD9rkSi}@|sy`KG4ig3lq&auwBjg*qL#n`G#hGnm=ncrMZu0)0)d`wxETtW@l8LYxc;qqh?Q<A86Lr;zYA&%}q7?(!xq}WzCf|SJy(KxhBpX&9$^x*IZlk2hDZ0@Y7sRi^g-J`G@AV)GKQ4t~mqp()?O;ffmb}uV`_k`5FpY&5yLu*ZdXhhUOzJSelP9KWP4||7H`MZdzz-v8jbfl9v`|THI)<pz%*jTP^Rjbkp)dOLr}gwG?UjtYu>{KOcJUX*ty4Tq_xIQ(7?#QPs*&2Q{tCv~O$Wpre9T)7o{lTGaMIt0f)2v|821QL8m=6}4K|POR024t%XPb!05Z|HdC3Rn_#CZcb|rZ49(#W;a@EYww`79<9x+>5z@ZoB&s?7qni{dP@fft&epu()vUj8?8^ZZ^kq2eziW=map}N_8VGX>Y$|cl@3C!ueEP!eai<&>pN|~wZ7-b_?Rwwp!K5^I$A$zKdp63hsJJeH>LHn_6+Yu`)2m4ZS!=rz0<m@!@V~0+F5AhuC0nTJncH#cxb1m4PRSNZM<}_)Q0K9J#7Tq?`z{DZA%*=UamG`?Had<j#Ap1>*%Mgoh~-o+Dmb%E%V-$v~|?}Ra++=SlYg8Z?Bz{cKX^WYQLbJvi3LHscLVlotpL*+G(P&)b3n|b?utmE81P@DAev&`)}>;(b#JD04t@vjE)Q18&NZ>y|)f}+B0jh(4JZAP<ycsKid0gr>^~*4pQ3pbd=M+ucL|%939#^?CNNu!~ZO!0iW+WZt8fZ<2L6V9Zz&T)$v)Eo{ld%c6IFNa;xLJ&QCi2!Zf1eM9nT8|8!N*NlNE^ouqXc=_I3zg-)`%O6#PrtCvpZy6WlVqO*cdE4sStw4tl5PMf-X>D19xq|=)&b2>Fsp-w$rx;lO6!dQG=wRG0kX{58E&I6sTb+y!aQCE4LmvmXud0Cg{@?tRSI*)Y`={(U@TNf!^{B&{BWkZ)uU7d8DM=`DIg3J<K_h4Ru^<KB;dC|SAYezQ=-Q;vX&`qAsRoxVHH`2{a_qJ}Xy7zSB>b|Mlyl&^ZE$Duw+mh~Tx;4hNZa2Dn=yt1nGrQBBr`x^m%etHDF3_E?`<?Fly7%=^;#Hu>v>vK@%;+(t$E+S2dd%sesmHt?x_T_=VW7vN9!7dB>EWx#vK~S`R`hVuV^t4pJ=XN_(_>u^dp$PvaL{8@53U|tdhqnv*27zm3qAUJG*gDrOuh6pQ9Ds<sZLexvR=PxSM-uoXQijKI%_?Z)Y<4Mqs~@OS#@@5*VWnUwW-cQPc3zhda9{&(o;hnOP#Jdwx0Uxob@zN=c1>fI#)dzyQ9~eI<B57>fH1+Qs=Ixjyj%Rrs_P@>^;ZV%R`-~S_aL?o2&EI(_WoGPiFR`C*v8aX_cKwPlhhmlM(;b^IM%nPgiw*da~6Vai^`iX}y-!&8U@DH>;<Ynghz}tD9GAs%}BABXx^v4b?5F)l#>tCtux)o<eo2Y8BM2=_RjjU9E+>4YiDaQ>~u5Ewu*fw)N_&+fl2dZdYyN-%~rMZeOi~x&yU->JHVi)E%jHQ+KRZtgfl~O5Lg226?8|Q{A~*cXbzP8*NLqF6yq-a@1X`byatx)<)f}S|+2Np6lxF)$-ImsP$0ysMcBClb(%_rPf+qTd#q-XSL1vqPB^;s%`W;YERU4)!wOlQ+u!OU2T(*r}jzRhuUp*eYH*Xo@yKYFSSixZ#Dbh4fJd<KYDJeYwDk<8>y30H`cR>GTY{(ZlbnP_0w}%Zz(-b^_EuqrniiqhkDDZ{nJ}c&l$bt)qF8;1wH5VR#f|?x00TVdMm4w*IPyHSZ`Imr1VzPvze{yd8W69UMhNP>iMj<mY$D#YwM+_w~k)Ydh6=NAoujV(_3H9SG^7NY;er>Gh8D*J9-=I`JuOoo<qG&^?cCVOfL<+&Go#{+d|KCy)E@}(%VWM!?@PVKyMqp82eT)E4}UXVshE*d9AmDUdDPm>ZPT(lU_c0v-Fba&DM)ic-E^KU-WX(+f}a<y_x-Q&|JNmDDxup^>){*Ve#~8G?;B~H28Y;_4d@OL3pWSu7r->U+T}*o2$Q2Z=wEDy_Nba^_J?d)!V4QQE#pOR=tb*JAD|-p8G@f4-`DqKdN_9|D+FFeM>z{eOo;<KC5?B|DvA3zv?4a-%-z1-&OCd{!Kj-d)LQKeNP{0^&jfp)c4gho=^3B^<V0R>c7<s)DP7AssB+gQa{v3O8rQ^ullh*D(ag-PW?n5CG~&$$muhso~O^WKC=4E=p&=gtomJj=JZk2XI>w9eHPSj>9eShzCKI(XzR1AkBL4j`snDhs*i&{Yx=nAvyN{=pAGc~`fTcBq0g2+X8LTa-_vJDA7g!X^|97xPai9N_Vsbp=RhC6K8N~v>T{&NVI1ot(&t1Up+2Yj`08_}k3^rQ_(Oe~;#c%(%5D^zB`E3Bl)bJ`Q}Cufx9U&zY3uW%&!@f&<4a$CeO2{!($`&Ip1uMN%lgi0Sl4$>KQ(<1^t00ULc@-}pBl9E{n9X_@3($JeFysK>-(eOMBkByRShZ{_!`tSGy_{dI}I)xb~SJ{Z0o13;aWc({cQDf)3C3fpN4x4n;P00&NMt|=xUVGIM#1UzXy#f`aNn?)$d88ntm;fI{LLWYU}r`QBS`Y{g(B6)o7|;M`K&R24Sh+n|{snu92r-Poqe`5B=`+>uVI~_o>lGzb}mp(OV;94>UUK*BCeY4K)h&8)@9vZ>&+G->=4oCDGXE`KejW#E2|ulGeDWNk-$mCRvTMn&dR@Xp+~sr-|u)r<xQsK4?<X*wUn|@m!ON#(Om_ZoJT>rtw9Sy2eXQ8XC_uX=?n?q@{7BNn2xAlg__tBwdXIO-#ybO^h(ZIM8oSlcC0mCL{e8G#Tr+uE|8dhTVW)HCbY~(Zo<2oU<m5CLd%fntYLtHA!HuC%-hzZRJ-)x}m=kGHLy_U@kJh5i&XbjgcDbZ;F(szZudi{mqf?>u-V7R)0&Rjom_~sJ{nN#{SXw8mSD@7E)!T1EeZQ&yeaMZ9)#nw2+FBX(ByDIz)Pp^ca~gaz|w5$c4yUkn6$RiLy^*KFD>D36b-WiIBS?o5tmiY!lffvMuCZ$hMKYB5M!|$R3a{A$vq_fNX%AhkOS4BJy(-7RVn^xFdf<!A1U#!Ug#+ig}p(OEHW555*J;gMXgIA~)73R#2>>Xd0(AN)42ED4VPF7iAyqHYyI<32F(NC)8sU=jfQut%FVh#V$HU6np5D{<D`+9HC>-hUgf;F*-FA`{>kBe52DqF@))>i$`=?DDKc{qhxS8C|c-rQQV@_L%o1bAH@$k1Jozz3{iZdGeRkg&KM=*GePN#&J?8sIy02>=*&^7qq9KCC|RPOptC}$jLsU>B03vXV|2DCwb9w3)Iw*E_6?l_UkuI>r3E@CG&bm1|8noxC>e!k)D7|lr9C=Vlyc}eD4ASblv3#2P%^pPQ8Q5<%0|fpWs|j!lF9V>uX>#qN)L42D4VF@Kg}PM0(3%@4P%71vBW4}&@rXHqLZL(kbfxs&`qI~pqobPiEakvHo94qd~|bYuh7k-JVm#F@&w%?%2jkrDBaL4qg+O}f^rGnD#~?qYbZJB)=~PP+dwNow~6u#-4-erbj{)#v<}K4x?NN)bbF{Z(e0yRqdP#=#12t4mJzC3bjN6A(Vd`Tkf&&ws2M7Gbmyq1(OsZ&M|X+J0o@fEM|9VykI>zqGC+5WipgS!Y7OT0R54r!R7@5}G);~tRJ!O|Xc)VVvZ=rs6_ecs<p|v?Dh9_v%~)Ji&gkAyHo4qU*`w>BxkUGYiqYnyWvcN+<%I4Fl@z*fRE+Wf?Hsxvv^wa9sG95|RLAJXs2Q9usz$ll;ihgsG>7P=P<f-5Mq_|p2GtvSSycDv<xt(Bmq)#dUIA4Xy&|e7^h#)c(JP}8qgO$7j$Rej4th0I^XS!4eW7RGEDyaVT1WIu{U7L=`bX$>P|c!e>c2#<hw1^nK58a*fLZ~)A?hJ|Bh)SQ#;6&_32KIMirN&t8ER|v=4cqk1!`&ZmZ<g7TcKwB*QlM*+o0y4w?*4%+o3i>Z;x6Fy#s27>xj1TH?OvdwNNXeXQOWPoKZFkFQ^$+SJYPMIjBF;b5RY@yP;-g&Hf*w=b>&Y^FZCi`luJtd!lJrUZ|U_->CP{3s5(8`=EY7FZ}n0_9E1c{um7#y)WtpKSABp`G<B2{S@kT^iBOU=x5N}p`V30sroszPUz=RHTD9UHS~*UIOvzqn4(`sV}yPM?Kk>Wbc|08tuy*{G#=<TP>a!TqH#dKg~kQ_HX0T5J80a{@1pTUzlXNL?4!{`e}Lu&{UMq&^hapU(I2B}R87z{{!=s;=+DqJs^)06(O;mMMSqEA5&adKE%euD860y&q|x7^Wh^^1jW%=s?9o4<)kWXb|BC(ztrhwf+8^|7G|lsj))@T@+D73OEu-H->xI6HmWTcgEtB;ftsnXx+J@zU_7;6}VjERYwD0J@&^DgN;f>)5gA|4q1{n-(46+!WF(_bo!JvfU6@xN{4w>Q%T?_{p-Y_uZJBDV~!=QuV1A_*JJ_cP3pBVHod|^<-@XeVQh5-g63_rLWF$^&{VHm0T4h~}s_ZWULurN$8xMKLju!~U&gFQxR47M0$Fj!-h#o&xl4i^WbJO+1+3K(24Dq>j2sDwd+Q5k~|MimTR7*%nxFsfnj!>EqI7o!FS5k^f6VvJfC8q79^HH?h-EJjB53L_)Cf>9sCDn=&F9!5h9TNoMf9gM~p_A#1ZxWH(N;SQrECdU7PvBCE-zG3vl*l2!X(!e;6$rR%P#sS7fOpHSbW8+-Lc!Y5u<2l9$Ok9kQm>A;;6JxY6u`y|4Vt%$Txnp9`0!+S`RxwF1-C|m#>>bl4rc+GKJ*a`{1ONUfDZ%WBSsJr1W@SV^W^2qgm|Zc?Vcx}jf_V?~Ip$-`XPECXKVi|vGK)nAi!T-~mSrqFEazAru&iQv#IlCv3ClW`7M5KsZ7j!Fp0QkDdBJjq<rB*Y>nB!etY27Vuzq8e#X7*Mi1i1nJk}vr1*{{iN?6BORj~eI)y6u(`iS)pt1dPvtQy#)vFc!x!K#K$7ON&UIjmaP7?3+Q1*}Hc6tNm&Q^G31ri|4Zn+jGpY^qp!*wnC^VN>UC8k>d`jHQXy0h<<9J8armMc8z(a<J)Q^}(ix)f<~WRz5ZZv5bZx)&*=vSQ`yvtc{)t*2X@?+UT5NZB)&%u4A*n`hm?7>kT$5tf$zlu^wZy!FrF)R>C4SJFL&x?6JOJbHLi@G%5So8o(2_1}enXBzVQPjg5n?p>we{L@#W6*aX=2v5B!AU=v|G#5RTP2-_UCV{8l9POvRuyTEpe?FsuKc6ID$*l)32VZXz6i~Szk4fY3Y_t+n?dth&<E$l7qV(e{fZS2q3p0U4Rd&S;}aj`dIJnUWU7TDjgO|ZXX`^DbF)<iw9{b6qs@v(nmSHu2=eFytDc4h1X>~h$Duxnr+Vwc4}!mf#Zj9ni4FLrJ06YK`q|FG-gkiu?+LmImd4jJtFIApP#;gG{_ibEc|H4X*rPB;{?d*e{TzKTN`yB7`>?0z^@v0va|WTbI070BYyz%In0iCuz23;PldhO~@>5t+xKi+u%$9`-dH`q*z^U2wR-y5ew!<=}9K<>KJOy5aDEWq#&ic{qGvJ#b9JGE*k%iDM7e3&$y}H;zkK0ghu>9~?WdLY!W(A{<+=VjSnNzBsmFB{=qB{a{UDr*Is>Hh^{58Tme8XK}p2&cW)#Hl!8U1sw0Ni#T3kmvG#`F2g#*uE4TkS8+<iuE83@uH%$}-M}$`-Nf++yM<E|b{nS#><&(brHfM@b`Pf-Y$L-w2e3@k5T`Nh5l)6>jMEPG1gAIbDNX~}GgyXYj*|m>fs<ih;$&D>u(Gh%I3=)6L2|ISungl4))Mv})*ki&)&cer)(+=9&P|-FI1g~H;oQfii^~R=7cL)Mi@1((E#umNIo#YE?lG<t+`qU^aZhmF;Qqt)4KIc330@jk7hVQeA71wFmcYy58p6xNNy96^$-*oC!|_VE2k^>ps_-gsy6~!SI`C?6D)8!X+VC2<FX1)e)Zw+@wBWVjT;X-#OyG6lJmB@<*zo#r7Vrje4)BJ!W#EnA%;1f2U%@kiP1F?58Qu(z18)w;s9L}s!dv1#g13Te6s~bM_6=@#cw5{)@OE&^@b<WE;T>=@nI7S$;GN(aofh08JR8mn-Wl!}-UY77;tF>F&w*>Sxp4dNZg36z9qt;Q2X_bW0rv>chdYP&gu8+F`mZu?xKnrmTvN{vZbnZC*VHqD+k+S5Zv4NvmEa|~HR1hmKjD#r`^F=Un}bINw=5o6+`4$=a5wfmZgo5gxOMO-;#S6^gj*VqGVU2XDsX>zRB>D3QNzu{qmJ7Zj|OfAxry5zj}~qg9&Ox~cyw@^;nBtIfkzK!l^=cFOLz=$H^`>`5gsGlo_Lu0=kb{QnT_$7;uhmE!+n6q9QPg`3*3iznED%4E8JZ?O#OFwm`!!WV~hJ1kKLbH%D|BB5g2(Ef;FZK1RFeF2#kY|z=U`R_IM8w9N?D`9Pzp!IKeL>u;3RE*zmUq&UhJ%nd&3B!apH!;2Sg-{sF-aeh0xF{t|%)e~#b*e~Q4z`-|WS-$cFeHcH-jj}Zj$T?8NaHv}P`83Yl0qbJ5Qi{K0Yhaf><@PF_ld{TI}@JZv@#m6|$@yX)Z#wUm83ZFcl#!|qugHI9f2R<b{XZV!yT;o&0)5E8Vmx-<6Y2#DJGr^~Ur;AS$&kH^+JRN-6c$M+#;8nq=i{~4k9^Pks`go1-8Q^8mhImcz8R2DAjqw`bGr>EB&lImcJ~O;5eCBu?gazIie3p0__7z?qeAak{_-yb_<Fmyp#%G6@kB_Op!7*ht$Va@5&J*5dY~gJb+IS!EIpb|`E_es{T=6zI&YxMYk11mjpBvr=|Bj%Bk6F+rJ`V&_d`wA=a+7R`@PKfS&_?(~7$CF|eh~Ty!~ZN_gfXHVqAViQchwNB5xo#uh~9{7L>{69(HC(Q(GPJAaRzZ6aT)OtixlDyVjtfYz7>4i_%`u<{p&ZrKYTk#Quy|er19+|$>2LglErt4B!}-BNgm%Zk^;UfBt?8@NJ{t~kd*PgATfY8k}AF)k{Z5mB*wXpWP-$CPLUW)12x01@t1Y*YyR!q_;v8>;@3mth2ItB)Bgim3bLI"
_S2T_MAP = None


def _s2t(text):
    """Convert common Simplified Chinese characters to Traditional Chinese (zhTW client font)."""
    global _S2T_MAP
    if _S2T_MAP is None:
        raw = zlib.decompress(base64.b85decode(S2T_B85.encode("ascii"))).decode("utf-8")
        _S2T_MAP = {raw[i]: raw[i + 1] for i in range(0, len(raw), 2)}
    return "".join(_S2T_MAP.get(ch, ch) for ch in str(text or ""))


def _d2cs_motd_clean(text):
    text = str(text or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = "".join(ch for ch in text if ch >= " " and ord(ch) != 127)
    return text.strip()


def _uci_set(key, value):
    subprocess.check_call(["uci", "set", "pvpgn.main.%s=%s" % (key, value)])
    subprocess.check_call(["uci", "commit", "pvpgn"])
    _UCI_CACHE.clear()


def _write_d2cs_motd_conf(text):
    path = os.path.join(CONF_DIR, "d2cs.conf")
    if os.path.isfile(path):
        _conf_set(path, "motd", q(text))
    try:
        pids = subprocess.check_output(["pidof", "d2cs"]).decode().split()
        for pid in pids:
            os.kill(int(pid), signal.SIGHUP)
        return len(pids) > 0
    except Exception:
        return False


def cmd_d2motd_get(_args):
    text = _d2cs_motd_clean(uci("d2cs_motd", D2CS_MOTD_DEFAULT))
    return out({"ok": True, "text": text, "bytes": len(text.encode("utf-8")),
                "max_bytes": D2CS_MOTD_MAX})


def cmd_d2motd_set(args):
    src = args.get("file") or ""
    if not src or not os.path.isfile(src):
        die("缺少临时内容文件")
    try:
        with open(src, "rb") as f:
            data = f.read(65537)
    except OSError as e:
        die("读取临时文件失败: %s" % e)
    if b"\x00" in data:
        die("内容包含非法空字节")
    try:
        raw = data.decode("utf-8")
    except UnicodeDecodeError:
        die("内容不是有效的 UTF-8 文本")
    text = _d2cs_motd_clean(raw)
    conv = (args.get("convert") or "1").strip().lower() not in ("0", "false", "no", "off")
    if conv:
        text = _s2t(text)
    if not text:
        die("每日消息不能为空")
    if len(text.encode("utf-8")) > D2CS_MOTD_MAX:
        die("每日消息太长（最多 %d 字节 UTF-8，当前 %d 字节）" % (D2CS_MOTD_MAX, len(text.encode("utf-8"))))
    try:
        _uci_set("d2cs_motd", text)
    except Exception as e:
        die("保存配置失败: %s" % e)
    reloaded = _write_d2cs_motd_conf(text)
    return out({"ok": True, "text": text, "bytes": len(text.encode("utf-8")),
                "max_bytes": D2CS_MOTD_MAX, "reloaded": reloaded, "converted": conv})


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
    _atomic_write(path, text, 0o644)
    return out({"ok": True, "lang": lang, "path": path, "bytes": len(data)})


AD_JSON = "/etc/pvpgn/ad.json"
AD_FILES_DIR = FILES_DIR
AD_DEFAULT = {
    "ads": [
        {"filename": "ad000001.png", "url": "http://pvpgn.pro", "client": "W3XP", "lang": "NULL"},
        {"filename": "ad000002.mng", "url": "http://pvpgn.pro", "client": "W3XP", "lang": "NULL"},
        {"filename": "ad000001.smk", "url": "http://pvpgn.pro", "client": "NULL", "lang": "NULL"},
        {"filename": "ad000002.smk", "url": "http://pvpgn.pro", "client": "NULL", "lang": "NULL"},
    ]
}
# Diablo II 客户端只可靠地下载 12 字符的 adNNNNNN.smk 文件名（默认 ad000001.smk）；
# 使用 "custom-ad.smk" 时客户端不会请求文件（bnetd 日志无 file_send）。
# 另外自定义横幅保留 ad.json 前面的 W3 条目，使 SMK 的广告 id 为 3（与默认配置一致）。
# Diablo II 客户端每次切换频道/从游戏返回频道会轮换请求两个 SMK 广告
# （默认 ad000001.smk 和 ad000002.smk）；只配置一个条目时第二次请求会返回相同
# ad id，客户端不重绘，表现为登录时有 logo、进出游戏后 logo 消失。
AD_CUSTOM_SMKS = ("ad000001.smk", "ad000002.smk")
AD_CUSTOM_SMK = AD_CUSTOM_SMKS[0]
AD_DEFAULT_URL = "http://pvpgn.pro"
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


def _ad_smk_backup_path(name):
    return os.path.join(AD_FILES_DIR, name + ".default")


def _ad_backup_smk_if_needed():
    for name in AD_CUSTOM_SMKS:
        bp = _ad_smk_backup_path(name)
        if os.path.isfile(bp):
            continue
        src = os.path.join(AD_FILES_DIR, name)
        if os.path.isfile(src):
            try:
                shutil.copyfile(src, bp)
                os.chmod(bp, 0o644)
            except OSError:
                pass


def _ad_ads_with_w3(url, client):
    ads = [dict(a) for a in AD_DEFAULT["ads"]
           if (a.get("client") or "") in ("W3XP", "WAR3")]
    for name in AD_CUSTOM_SMKS:
        ads.append({"filename": name, "url": url,
                    "client": client, "lang": "NULL"})
    return ads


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
    custom = any(os.path.isfile(_ad_smk_backup_path(n))
                 for n in AD_CUSTOM_SMKS) or any(
        (a.get("filename") or "").startswith("custom-ad.")
        for a in ads if isinstance(a, dict))
    return out({"ok": True, "path": AD_JSON, "ads": entries,
                "clients": list(AD_CLIENTS),
                "custom": custom,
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
    if os.path.exists("/etc/init.d/d2gs-pvpgn"):
        try:
            subprocess.run(["/etc/init.d/d2gs-pvpgn", "restart"],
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
    body = json.dumps({"ads": ads}, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(AD_JSON, body, 0o644)


def _ffmpeg_bin():
    for cand in ("/usr/bin/ffmpeg", "/usr/bin/ffmpeg-rkrga"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _convert_avi_to_smk(src, tmpdir):
    exe = "/usr/bin/avi2smk"
    if not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        raise RuntimeError("系统未安装 avi2smk（请安装 avi2smk 包）")
    ff = _ffmpeg_bin()
    if not ff:
        raise RuntimeError("系统未安装 ffmpeg（请安装 ffmpeg 包）")
    inp = os.path.join(tmpdir, "input.avi")
    gif = os.path.join(tmpdir, "palette.gif")
    raw = os.path.join(tmpdir, "raw.avi")
    shutil.copyfile(src, inp)
    # avi2smk 只接受 24bit 未压缩 RGB、最多 256 色的 AVI；先经 GIF 归一化：
    # 任意 AVI 编码 -> 468x60/10fps/<=256 色 GIF -> rawvideo rgb24 AVI -> SMK。
    vf = ("fps=10,scale=468:60:force_original_aspect_ratio=decrease,"
          "pad=468:60:(ow-iw)/2:(oh-ih)/2:color=black,format=rgb24")
    cmds = [
        [ff, "-v", "error", "-y", "-i", inp, "-an", "-vf", vf, "-f", "gif", gif],
        [ff, "-v", "error", "-y", "-i", gif, "-an", "-c:v", "rawvideo",
         "-pix_fmt", "rgb24", "-f", "avi", raw],
    ]
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        except subprocess.TimeoutExpired:
            raise RuntimeError("ffmpeg 预处理超时")
        if r.returncode != 0 or not os.path.isfile(cmd[-1]) or os.path.getsize(cmd[-1]) == 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            if len(err) > 300:
                err = err[-300:]
            raise RuntimeError("ffmpeg 预处理失败%s" %
                               ((": " + err) if err else "（退出码 %d）" % r.returncode))
    outsmk = os.path.join(tmpdir, "output.smk")
    try:
        r = subprocess.run([exe, "raw.avi"], cwd=tmpdir,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    except subprocess.TimeoutExpired:
        raise RuntimeError("avi2smk 转换超时（帧数太多）")
    if r.returncode != 0 or not os.path.isfile(outsmk):
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if len(err) > 300:
            err = err[-300:]
        if not err:
            err = (r.stdout or b"").decode("utf-8", "replace").strip()[-300:]
        raise RuntimeError("avi2smk 转换失败%s" %
                           ((": " + err) if err else "（退出码 %d）" % r.returncode))
    return outsmk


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
    url = str(args.get("url") or "").strip()
    if not url:
        # 空 URL 会让 Diablo II 点击横幅时卡死；默认用 PvPGN 默认链接兜底。
        url = AD_DEFAULT_URL
    if (not re.match(r"^https?://", url, re.I) or len(url) > 512 or
            any(ord(c) < 32 or ord(c) == 127 for c in url)):
        die("广告链接必须以 http:// 或 https:// 开头，且不含控制字符（最多 512 字节）")
    client = (args.get("client") or "NULL").strip().upper()
    if client not in AD_CLIENTS:
        die("不支持的客户端类型: %s" % client)
    # D2 客户端实际上报的 clienttag 可能是 D2DV 或 D2XP；SMK 用 NULL 才能两者都命中，
    # 也避免点击横幅时 AdBannerList.find(clienttag, lang, id) 找不到而卡死。
    if ext in ("smk", "avi") and client in ("D2XP", "D2DV"):
        client = "NULL"
    if ext == "avi":
        if client in ("W3XP", "WAR3"):
            die("Warcraft III 不使用 SMK，请上传 .png 或 .mng")
        if head[:4] != b"RIFF" or head[8:12] != b"AVI ":
            die("不是有效的 AVI 文件（需要 RIFF/AVI 头）")
        tmpdir = tempfile.mkdtemp(prefix="pvpgn-avi-", dir="/tmp")
        try:
            try:
                outsmk = _convert_avi_to_smk(src, tmpdir)
            except RuntimeError as e:
                die("AVI 转换 SMK 失败: %s" % e)
            with open(outsmk, "rb") as f:
                sh = f.read(64)
            if sh[:4] not in (b"SMK2", b"SMK4"):
                die("转换结果不是有效的 Smacker 文件")
            width, height = struct.unpack_from("<II", sh, 4)
            if width != 468 or height != 60:
                die("转换得到的 SMK 尺寸为 %dx%d，Diablo II 横幅必须是 468x60"
                    % (width, height))
            os.makedirs(AD_FILES_DIR, exist_ok=True)
            _ad_backup_smk_if_needed()
            try:
                for name in AD_CUSTOM_SMKS:
                    target = os.path.join(AD_FILES_DIR, name)
                    shutil.copyfile(outsmk, target)
                    os.chmod(target, 0o644)
            except OSError as e:
                die("保存转换后的 SMK 失败: %s" % e)
            size = os.path.getsize(os.path.join(AD_FILES_DIR, AD_CUSTOM_SMK))
            _ad_write_json(_ad_ads_with_w3(url, client))
            _restart_pvpgn()
            return out({"ok": True, "filename": AD_CUSTOM_SMK, "size": size,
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
    if ext == "smk":
        # 同时写入 ad000001.smk 和 ad000002.smk：D2 回频道时会轮换请求两个广告
        target_name = AD_CUSTOM_SMK
        _ad_backup_smk_if_needed()
        targets = [os.path.join(AD_FILES_DIR, n) for n in AD_CUSTOM_SMKS]
        ads = _ad_ads_with_w3(url, client)
    else:
        target_name = "custom-ad." + ext
        ads = [{"filename": target_name, "url": url,
                "client": client, "lang": "NULL"}]
        targets = [os.path.join(AD_FILES_DIR, target_name)]
    try:
        for target in targets:
            shutil.copyfile(src, target)
            os.chmod(target, 0o644)
    except OSError as e:
        die("保存横幅失败: %s" % e)
    _ad_write_json(ads)
    _restart_pvpgn()
    return out({"ok": True, "filename": target_name, "size": size,
                "width": width, "height": height, "url": url,
                "client": client, "restarted": True})


def cmd_ad_clear(_args):
    for name in AD_CUSTOM_SMKS:
        bp = _ad_smk_backup_path(name)
        smk = os.path.join(AD_FILES_DIR, name)
        if os.path.isfile(bp):
            try:
                shutil.copyfile(bp, smk)
                os.chmod(smk, 0o644)
                os.remove(bp)
            except OSError:
                pass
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



# ---------------------------------------------------------------------------
# server data backup / migration (accounts, characters, saves, ladders, clans)
# ---------------------------------------------------------------------------

BACKUP_FORMAT = "pvpgn-backup-v1"
BACKUP_DATA_DIRS = ("users", "charinfo", "charsave", "ladders",
                    "clans", "teams", "bnmail")
BACKUP_WORK_DIR = "/tmp/pvpgn-backups"
BACKUP_MAX_MEMBERS = 200000
BACKUP_MAX_TOTAL_BYTES = 256 * 1024 * 1024
BACKUP_PATH_COMP_RE = re.compile(r"^[A-Za-z0-9_.\-\[\]]+$")


class _BackupError(Exception):
    pass


def _backup_fail(msg):
    raise _BackupError(msg)


def _backup_count_tree(path):
    files = 0
    size = 0
    if not os.path.isdir(path):
        return files, size
    for root, dirs, names in os.walk(path):
        dirs.sort()
        for fn in sorted(names):
            fp = os.path.join(root, fn)
            if os.path.islink(fp) or not os.path.isfile(fp):
                continue
            files += 1
            try:
                size += os.path.getsize(fp)
            except OSError:
                pass
    return files, size


def _backup_dir_stats(base):
    dirs = {}
    for d in BACKUP_DATA_DIRS:
        p = os.path.join(base, d)
        files, size = _backup_count_tree(p)
        dirs[d] = {"files": files, "bytes": size, "exists": os.path.isdir(p)}
    charinfo_accts = 0
    cbase = os.path.join(base, "charinfo")
    if os.path.isdir(cbase):
        try:
            for n in os.listdir(cbase):
                if os.path.isdir(os.path.join(cbase, n)):
                    charinfo_accts += 1
        except OSError:
            pass
    return {
        "dirs": dirs,
        "accounts": dirs["users"]["files"],
        "charinfo_accounts": charinfo_accts,
        "characters": dirs["charinfo"]["files"],
        "charsaves": dirs["charsave"]["files"],
        "ladders": dirs["ladders"]["files"],
        "total_bytes": sum(v["bytes"] for v in dirs.values()),
    }


def cmd_backup_info(_args):
    ensure_dirs()
    st = _backup_dir_stats(DATA_DIR)
    return out({
        "ok": True,
        "format": BACKUP_FORMAT,
        "accounts": st["accounts"],
        "charinfo_accounts": st["charinfo_accounts"],
        "characters": st["characters"],
        "charsaves": st["charsaves"],
        "ladders": st["ladders"],
        "total_bytes": st["total_bytes"],
        "dirs": [{"name": n,
                  "files": st["dirs"][n]["files"],
                  "bytes": st["dirs"][n]["bytes"],
                  "exists": st["dirs"][n]["exists"]}
                 for n in BACKUP_DATA_DIRS],
        "note": "包含账号、角色 charinfo/charsave、天梯、公会/战队/邮件数据；不包含配置、MPQ、日志和备份文件。",
    })


def _backup_cleanup_workdir():
    try:
        if not os.path.isdir(BACKUP_WORK_DIR):
            return
        files = [os.path.join(BACKUP_WORK_DIR, n)
                 for n in os.listdir(BACKUP_WORK_DIR)
                 if os.path.isfile(os.path.join(BACKUP_WORK_DIR, n))]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        # Keep the newest few and delete anything older than 24 hours.
        now = time.time()
        for i, fp in enumerate(files):
            try:
                if i >= 4 or (now - os.path.getmtime(fp)) > 86400:
                    os.remove(fp)
            except OSError:
                pass
    except Exception:
        pass


def cmd_backup_export(args):
    ensure_dirs()
    ts = int(time.time())
    default_name = time.strftime("pvpgn-backup-%Y%m%d-%H%M%S", time.localtime(ts)) + ".tar.gz"
    fname = os.path.basename(str(args.get("filename") or default_name))
    if not re.match(r"^[A-Za-z0-9_.-]+$", fname):
        fname = default_name
    outpath = args.get("file") or os.path.join(BACKUP_WORK_DIR, fname)
    outpath = os.path.abspath(outpath)
    outdir = os.path.dirname(outpath)
    try:
        os.makedirs(outdir, mode=0o700, exist_ok=True)
    except OSError as e:
        return out({"ok": False, "error": "无法创建备份目录: %s" % e}, 1)
    st = _backup_dir_stats(DATA_DIR)
    manifest = {
        "format": BACKUP_FORMAT,
        "created_at": ts,
        "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
        "accounts": st["accounts"],
        "charinfo_accounts": st["charinfo_accounts"],
        "characters": st["characters"],
        "charsaves": st["charsaves"],
        "ladders": st["ladders"],
        "dirs": [n for n in BACKUP_DATA_DIRS if st["dirs"][n]["exists"]],
        "note": "PvPGN player data backup; contains account password hashes, keep private.",
    }
    fd, tmppath = tempfile.mkstemp(prefix=".pvpgn-backup-", suffix=".tar.gz", dir=outdir)
    os.close(fd)
    try:
        with tarfile.open(tmppath, "w:gz", compresslevel=6) as tf:
            mdata = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            ti = tarfile.TarInfo("manifest.json")
            ti.size = len(mdata)
            ti.mtime = ts
            ti.mode = 0o600
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = "root"
            tf.addfile(ti, io.BytesIO(mdata))
            for d in BACKUP_DATA_DIRS:
                base = os.path.join(DATA_DIR, d)
                if not os.path.isdir(base):
                    continue
                for root, dirs, names in os.walk(base):
                    dirs.sort()
                    for fn in sorted(names):
                        fp = os.path.join(root, fn)
                        if os.path.islink(fp) or not os.path.isfile(fp):
                            continue
                        rel = os.path.relpath(fp, DATA_DIR).replace(os.sep, "/")
                        parts = rel.split("/")
                        if not parts or parts[0] not in BACKUP_DATA_DIRS:
                            continue
                        if any(not BACKUP_PATH_COMP_RE.match(p) for p in parts):
                            continue
                        try:
                            stt = os.stat(fp)
                        except OSError:
                            continue
                        ti = tarfile.TarInfo(rel)
                        ti.size = stt.st_size
                        ti.mtime = int(stt.st_mtime)
                        ti.mode = 0o600 if d == "users" else 0o644
                        ti.uid = ti.gid = 0
                        ti.uname = ti.gname = "root"
                        with open(fp, "rb") as src:
                            tf.addfile(ti, src)
        os.chmod(tmppath, 0o600)
        os.replace(tmppath, outpath)
        try:
            os.chmod(outpath, 0o600)
        except OSError:
            pass
        _backup_cleanup_workdir()
    except Exception as e:
        try:
            os.remove(tmppath)
        except OSError:
            pass
        return out({"ok": False, "error": "导出备份失败: %s" % e}, 1)
    return out({
        "ok": True,
        "file": outpath,
        "filename": fname,
        "size": os.path.getsize(outpath),
        "created_at": ts,
        "accounts": st["accounts"],
        "charinfo_accounts": st["charinfo_accounts"],
        "characters": st["characters"],
        "charsaves": st["charsaves"],
        "ladders": st["ladders"],
        "format": BACKUP_FORMAT,
    })


def _extract_backup_archive(tar_path, staging):
    if not tar_path or not os.path.isfile(tar_path):
        _backup_fail("备份文件不存在")
    if os.path.getsize(tar_path) <= 0:
        _backup_fail("备份文件为空")
    members = []
    total = 0
    manifest_raw = None
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            for m in tf.getmembers():
                raw = m.name
                if not raw:
                    continue
                if raw.startswith("/") or "\\" in raw or "\x00" in raw:
                    _backup_fail("备份包含非法路径: %s" % raw)
                norm = posixpath.normpath(raw)
                if norm in (".", ""):
                    continue
                parts = norm.split("/")
                if any(p in ("", ".", "..") for p in parts):
                    _backup_fail("备份包含非法路径: %s" % raw)
                if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
                    _backup_fail("备份包含不支持的条目类型: %s" % raw)
                if m.isdir():
                    if parts[0] not in BACKUP_DATA_DIRS:
                        _backup_fail("备份包含未知目录: %s" % raw)
                    continue
                if not m.isfile():
                    _backup_fail("备份包含不支持的条目: %s" % raw)
                if norm == "manifest.json":
                    if manifest_raw is not None:
                        _backup_fail("备份包含重复的 manifest.json")
                    fh = tf.extractfile(m)
                    if fh is None:
                        _backup_fail("无法读取备份 manifest.json")
                    manifest_raw = fh.read(1024 * 1024)
                    continue
                if parts[0] not in BACKUP_DATA_DIRS:
                    _backup_fail("备份包含未知数据目录: %s" % raw)
                if len(parts) < 2:
                    _backup_fail("备份包含无效文件路径: %s" % raw)
                for comp in parts:
                    if len(comp) > 128 or not BACKUP_PATH_COMP_RE.match(comp):
                        _backup_fail("备份包含不安全文件名: %s" % raw)
                if m.size < 0:
                    _backup_fail("备份文件大小无效: %s" % raw)
                if len(members) + 1 > BACKUP_MAX_MEMBERS:
                    _backup_fail("备份文件数量过多")
                total += m.size
                if total > BACKUP_MAX_TOTAL_BYTES:
                    _backup_fail("备份解压后体积过大")
                members.append((norm, m))
            if manifest_raw is None:
                _backup_fail("不是有效的 PvPGN 备份文件：缺少 manifest.json")
            try:
                manifest = json.loads(manifest_raw.decode("utf-8", "replace"))
            except Exception as e:
                _backup_fail("备份 manifest.json 解析失败: %s" % e)
            if not isinstance(manifest, dict):
                _backup_fail("备份 manifest.json 格式无效")
            if manifest.get("format") != BACKUP_FORMAT:
                _backup_fail("不支持的备份格式: %s" % manifest.get("format", "unknown"))
            os.makedirs(staging, mode=0o700, exist_ok=True)
            for norm, m in members:
                dest = os.path.join(staging, *norm.split("/"))
                destdir = os.path.dirname(dest)
                os.makedirs(destdir, mode=0o755, exist_ok=True)
                fh = tf.extractfile(m)
                if fh is None:
                    _backup_fail("读取备份文件失败: %s" % norm)
                with open(dest, "wb") as f:
                    shutil.copyfileobj(fh, f)
                    f.flush()
                os.chmod(dest, 0o600 if norm.startswith("users/") else 0o644)
            return manifest
    except tarfile.TarError as e:
        _backup_fail("无法读取备份压缩包: %s" % e)
    except OSError as e:
        _backup_fail("解压备份失败: %s" % e)


def _copy_import_file(src, dst, mode):
    d = os.path.dirname(dst)
    os.makedirs(d, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pvpgn-import-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f, open(src, "rb") as inp:
            shutil.copyfileobj(inp, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _existing_char_names():
    names = set()
    if os.path.isdir(CHARSAVE_DIR):
        try:
            for fn in os.listdir(CHARSAVE_DIR):
                if os.path.isfile(os.path.join(CHARSAVE_DIR, fn)):
                    names.add(fn.lower())
        except OSError:
            pass
    if os.path.isdir(CHARINFO_DIR):
        for root, dirs, files in os.walk(CHARINFO_DIR):
            for fn in files:
                names.add(fn.lower())
    return names


def _apply_merge(staging, _stats):
    res = {
        "imported": {"accounts": 0, "characters": 0, "charsaves": 0, "ladders": 0, "other": 0},
        "skipped": {"accounts": 0, "characters": 0, "charsaves": 0, "ladders": 0, "other": 0,
                    "account_names": [], "character_names": []},
        "uid_remapped": [],
        "imported_account_names": [],
    }
    existing_names = set()
    used_uids = set()
    maxuid = 0
    for a in all_accounts():
        existing_names.add(a["username"].lower())
        if a["uid"] > 0:
            used_uids.add(a["uid"])
            if a["uid"] > maxuid:
                maxuid = a["uid"]
    existing_chars = _existing_char_names()
    existing_charsaves = set()
    if os.path.isdir(CHARSAVE_DIR):
        try:
            for fn in os.listdir(CHARSAVE_DIR):
                if os.path.isfile(os.path.join(CHARSAVE_DIR, fn)):
                    existing_charsaves.add(fn.lower())
        except OSError:
            pass

    imported_accounts = {}  # lowercase -> bool imported
    charinfo_owners = {}    # lowercase char -> True if imported charinfo belongs to imported account
    stage_users = os.path.join(staging, "users")
    # Pre-scan UIDs so newly assigned UIDs never collide with a later-imported
    # account and avoid cascading renumbering.
    if os.path.isdir(stage_users):
        for fn in os.listdir(stage_users):
            fp = os.path.join(stage_users, fn)
            if os.path.islink(fp) or not os.path.isfile(fp):
                continue
            a, _ = read_account_file(fp)
            if not a:
                continue
            try:
                u = int(a.get(K_UID, "0"))
            except (ValueError, TypeError):
                u = 0
            if u > maxuid:
                maxuid = u
    if os.path.isdir(stage_users):
        for fn in sorted(os.listdir(stage_users)):
            fp = os.path.join(stage_users, fn)
            if os.path.islink(fp) or not os.path.isfile(fp):
                continue
            attrs, order = read_account_file(fp)
            if not attrs:
                res["skipped"]["accounts"] += 1
                continue
            username = attrs.get(K_USER, "") or fn
            low = username.lower()
            if not _safe_account_name(username):
                res["skipped"]["accounts"] += 1
                continue
            if low in imported_accounts:
                res["skipped"]["accounts"] += 1
                continue
            if low in existing_names or account_path(username):
                res["skipped"]["accounts"] += 1
                if len(res["skipped"]["account_names"]) < 100:
                    res["skipped"]["account_names"].append(username)
                imported_accounts[low] = False
                continue
            uid = 0
            try:
                uid = int(attrs.get(K_UID, "0"))
            except (ValueError, TypeError):
                uid = 0
            if uid <= 0 or uid in used_uids:
                newuid = maxuid + 1
                while newuid in used_uids:
                    newuid += 1
                olduid = attrs.get(K_UID, "")
                attrs[K_UID] = str(newuid)
                maxuid = newuid
                used_uids.add(newuid)
                res["uid_remapped"].append({"username": username, "old_uid": olduid, "new_uid": newuid})
                uid = newuid
            else:
                used_uids.add(uid)
                if uid > maxuid:
                    maxuid = uid
            target = os.path.join(USERS_DIR, fn)
            if os.path.exists(target):
                res["skipped"]["accounts"] += 1
                if len(res["skipped"]["account_names"]) < 100:
                    res["skipped"]["account_names"].append(username)
                imported_accounts[low] = False
                continue
            write_account_file(target, attrs, order)
            imported_accounts[low] = True
            existing_names.add(low)
            res["imported"]["accounts"] += 1
            if len(res["imported_account_names"]) < 100:
                res["imported_account_names"].append(username)

    # Characters: charinfo/<account>/<char>, charsave/<char>
    stage_charinfo = os.path.join(staging, "charinfo")
    if os.path.isdir(stage_charinfo):
        for acctdir in sorted(os.listdir(stage_charinfo)):
            adir = os.path.join(stage_charinfo, acctdir)
            if not os.path.isdir(adir) or os.path.islink(adir):
                continue
            acct_low = acctdir.lower()
            allow_account = bool(imported_accounts.get(acct_low, False))
            if not allow_account:
                for fn in os.listdir(adir):
                    if os.path.isfile(os.path.join(adir, fn)):
                        res["skipped"]["characters"] += 1
                continue
            for fn in sorted(os.listdir(adir)):
                src = os.path.join(adir, fn)
                if os.path.islink(src) or not os.path.isfile(src):
                    continue
                low = fn.lower()
                if low in existing_chars:
                    res["skipped"]["characters"] += 1
                    if len(res["skipped"]["character_names"]) < 100:
                        res["skipped"]["character_names"].append(fn)
                    continue
                target = os.path.join(CHARINFO_DIR, acctdir, fn)
                if os.path.exists(target):
                    res["skipped"]["characters"] += 1
                    continue
                _copy_import_file(src, target, 0o644)
                existing_chars.add(low)
                charinfo_owners[low] = True
                res["imported"]["characters"] += 1

    stage_charsave = os.path.join(staging, "charsave")
    if os.path.isdir(stage_charsave):
        for fn in sorted(os.listdir(stage_charsave)):
            src = os.path.join(stage_charsave, fn)
            if os.path.islink(src) or not os.path.isfile(src):
                continue
            low = fn.lower()
            if low in existing_charsaves or not charinfo_owners.get(low, False):
                res["skipped"]["charsaves"] += 1
                continue
            target = os.path.join(CHARSAVE_DIR, fn)
            if os.path.exists(target):
                res["skipped"]["charsaves"] += 1
                continue
            _copy_import_file(src, target, 0o644)
            existing_charsaves.add(low)
            res["imported"]["charsaves"] += 1

    for d in ("ladders", "clans", "teams", "bnmail"):
        base = os.path.join(staging, d)
        target_base = os.path.join(DATA_DIR, d)
        if not os.path.isdir(base):
            continue
        for root, dirs, names in os.walk(base):
            dirs.sort()
            for fn in sorted(names):
                src = os.path.join(root, fn)
                if os.path.islink(src) or not os.path.isfile(src):
                    continue
                rel = os.path.relpath(src, base)
                target = os.path.join(target_base, rel)
                if os.path.exists(target):
                    key = "ladders" if d == "ladders" else "other"
                    res["skipped"][key] += 1
                    continue
                _copy_import_file(src, target, 0o644)
                key = "ladders" if d == "ladders" else "other"
                res["imported"][key] += 1
    return res


def _apply_replace(staging, stats):
    for d in BACKUP_DATA_DIRS:
        target = os.path.join(DATA_DIR, d)
        src = os.path.join(staging, d)
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.makedirs(target, mode=0o755, exist_ok=True)
        if os.path.isdir(src):
            for root, dirs, names in os.walk(src):
                dirs.sort()
                for fn in sorted(names):
                    sp = os.path.join(root, fn)
                    if os.path.islink(sp) or not os.path.isfile(sp):
                        continue
                    rel = os.path.relpath(sp, src)
                    dp = os.path.join(target, rel)
                    _copy_import_file(sp, dp, 0o600 if d == "users" else 0o644)
    res = {
        "imported": {
            "accounts": stats["accounts"],
            "characters": stats["characters"],
            "charsaves": stats["charsaves"],
            "ladders": stats["ladders"],
            "other": sum(stats["dirs"][d]["files"] for d in ("clans", "teams", "bnmail")),
        },
        "skipped": {"accounts": 0, "characters": 0, "charsaves": 0, "ladders": 0, "other": 0,
                    "account_names": [], "character_names": []},
        "uid_remapped": [],
        "imported_account_names": [],
    }
    return res


def _backup_make_pre_import():
    ensure_dirs()
    base = os.path.join(DATA_DIR, "bak")
    os.makedirs(base, mode=0o755, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    dest = os.path.join(base, "pre-import-" + stamp)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(base, "pre-import-%s-%d" % (stamp, n))
        n += 1
    os.makedirs(dest, mode=0o700, exist_ok=True)
    for d in BACKUP_DATA_DIRS:
        src = os.path.join(DATA_DIR, d)
        dst = os.path.join(dest, d)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            os.makedirs(dst, mode=0o755, exist_ok=True)
    return dest


def _backup_restore_pre_import(pre_dir):
    for d in BACKUP_DATA_DIRS:
        src = os.path.join(pre_dir, d)
        target = os.path.join(DATA_DIR, d)
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.makedirs(target, mode=0o755, exist_ok=True)
        if os.path.isdir(src):
            for root, dirs, names in os.walk(src):
                dirs.sort()
                for fn in sorted(names):
                    sp = os.path.join(root, fn)
                    if os.path.islink(sp) or not os.path.isfile(sp):
                        continue
                    rel = os.path.relpath(sp, src)
                    _copy_import_file(sp, os.path.join(target, rel),
                                      0o600 if d == "users" else 0o644)


def _pid_of(name):
    try:
        v = subprocess.check_output(["pidof", name],
                                    stderr=subprocess.DEVNULL).decode().split()
        return [int(x) for x in v if x.isdigit()]
    except Exception:
        return []


def _service_any_pids():
    return any(_pid_of(n) for n in ("bnetd", "d2cs", "d2dbs", "d2gs-pvpgn"))


def _stop_all_services():
    for script in ("/etc/init.d/d2gs-pvpgn", "/etc/init.d/pvpgn"):
        if os.path.exists(script):
            try:
                subprocess.run([script, "stop"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=25)
            except Exception:
                pass
    for _ in range(60):
        if not _service_any_pids():
            return True
        time.sleep(0.2)
    for name in ("d2gs-pvpgn", "bnetd", "d2cs", "d2dbs"):
        try:
            subprocess.call(["killall", "-9", name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    time.sleep(0.5)
    return not _service_any_pids()


def _start_all_services():
    for script in ("/etc/init.d/pvpgn", "/etc/init.d/d2gs-pvpgn"):
        if not os.path.exists(script):
            continue
        for _ in range(3):
            try:
                subprocess.run([script, "start"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=25)
            except Exception:
                pass
            time.sleep(0.7)
            if script.endswith("pvpgn") and not script.endswith("d2gs-pvpgn"):
                if _pid_of("bnetd"):
                    break
            elif _pid_of("d2gs-pvpgn"):
                break
    time.sleep(1.5)
    return {
        "bnetd": bool(_pid_of("bnetd")),
        "d2cs": bool(_pid_of("d2cs")),
        "d2dbs": bool(_pid_of("d2dbs")),
        "d2gs_pvpgn": bool(_pid_of("d2gs-pvpgn")),
    }


def cmd_backup_import(args):
    mode = (args.get("mode") or "merge").strip().lower()
    if mode not in ("merge", "replace"):
        return out({"ok": False, "error": "无效的导入模式: %s" % mode}, 1)
    tar_path = args.get("file") or ""
    dry_run = str(args.get("dry_run") or "").lower() in ("1", "true", "yes", "on")
    staging = tempfile.mkdtemp(prefix="pvpgn-import-", dir="/tmp")
    stopped = False
    pre_backup = None
    err = None
    result = None
    manifest = None
    stats = None
    services = None
    try:
        try:
            manifest = _extract_backup_archive(tar_path, staging)
        except _BackupError as e:
            return out({"ok": False, "error": str(e)}, 1)
        stats = _backup_dir_stats(staging)
        if dry_run:
            return out({
                "ok": True,
                "dry_run": True,
                "mode": mode,
                "manifest": manifest,
                "archive": {
                    "accounts": stats["accounts"],
                    "characters": stats["characters"],
                    "charsaves": stats["charsaves"],
                    "ladders": stats["ladders"],
                    "dirs": stats["dirs"],
                },
            })
        stopped = _stop_all_services()
        if not stopped:
            _backup_fail("无法停止 PvPGN/D2GS 服务，已取消导入")
        try:
            pre_backup = _backup_make_pre_import()
        except Exception as e:
            _backup_fail("创建导入前备份失败: %s" % e)
        try:
            if mode == "replace":
                result = _apply_replace(staging, stats)
            else:
                result = _apply_merge(staging, stats)
        except Exception as e:
            err = "导入失败: %s" % e
            if pre_backup:
                try:
                    _backup_restore_pre_import(pre_backup)
                except Exception as re:
                    err += "；回滚到导入前数据也失败: %s" % re
    except _BackupError as e:
        err = str(e)
    except Exception as e:
        err = "导入失败: %s" % e
    finally:
        if stopped:
            services = _start_all_services()
        try:
            shutil.rmtree(staging, ignore_errors=True)
        except Exception:
            pass
    if err:
        return out({"ok": False, "error": err, "pre_backup": pre_backup,
                    "services": services}, 1)
    result.update({
        "ok": True,
        "dry_run": False,
        "mode": mode,
        "manifest": manifest,
        "archive": {
            "accounts": stats["accounts"],
            "characters": stats["characters"],
            "charsaves": stats["charsaves"],
            "ladders": stats["ladders"],
        },
        "pre_backup": pre_backup,
        "services": services,
    })
    return out(result)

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
        "char-items": cmd_char_items,
        "char-item-delete": cmd_char_item_delete,
        "char-item-move": cmd_char_item_move,
        "char-item-socket": cmd_char_item_socket,
        "belt-edit": cmd_belt_edit,
        "runes-add": cmd_runes_add,
        "equip-catalog": cmd_equip_catalog,
        "equip-add": cmd_equip_add,
        "logs": cmd_logs,
        "logs-clear": cmd_logs_clear,
        "games": cmd_games,
        "d2-linux-script": cmd_d2_linux_script,
        "d2-gateway-script": cmd_d2_linux_script,
        "server-status": cmd_server_status,
        "motd-get": cmd_motd_get,
        "motd-set": cmd_motd_set,
        "d2motd-get": cmd_d2motd_get,
        "d2motd-set": cmd_d2motd_set,
        "ad-get": cmd_ad_get,
        "ad-set": cmd_ad_set,
        "ad-clear": cmd_ad_clear,
        "backup-info": cmd_backup_info,
        "backup-export": cmd_backup_export,
        "backup-import": cmd_backup_import,
    }
    fn = table.get(cmd)
    if not fn:
        die("unknown command: %s" % cmd)
    mutating = {
        "render", "service", "account-create", "account-setpass",
        "account-setadmin", "account-setlock", "account-delete",
        "char-create", "char-delete", "char-update", "char-item-delete",
        "char-item-move", "char-item-socket", "belt-edit", "runes-add",
        "equip-add", "d2motd-set", "motd-set", "ad-set", "ad-clear",
        "logs-clear", "backup-import",
    }
    lock_fd = _acquire_admin_lock() if cmd in mutating else None
    if lock_fd is not None:
        # init scripts call "pvpgn-admin.py render" in a child process.  Without
        # this marker that child blocks on the same flock while this process
        # waits for the init script -> stop/start and account edits deadlock.
        os.environ["PVPGN_ADMIN_LOCK_HELD"] = "1"
    try:
        return fn(args)
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        die("内部错误: %s" % e)
