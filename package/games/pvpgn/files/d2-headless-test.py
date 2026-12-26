#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Headless Diablo II 1.14d clients for testing PvPGN + d2gs-pvpgn.

The program speaks the real client protocols, with no GUI and no Wine:

  1. Battle.net (BNCS): handshake, account login (creates a temporary
     account if it does not exist), realm list.
  2. Realm (MCP / d2cs): start-up, character list, create a character if
     needed, character logon, create one game, join it.
  3. Game server (D2GS): compressed-stream greeting, GAMELOGON (0x68),
     JOIN_ACT (0x6b), then stays in the game and simulates normal client
     state: heartbeat (0x0b), ping (0x6d), walking, and in-game chat.

It starts several accounts together (default: 4), all in the same room,
and verifies that every client loaded the act, received its player GUID
and spawn point, saw all players in the roster and received all chat
lines.  Exit status is 0 only when the whole test passed.

Examples:
  d2-headless-test.py --host 10.80.1.125 --accounts 4 --duration 20
  d2-headless-test.py --host 127.0.0.1 --accounts 4 --game-event
  d2-headless-test.py --host 10.80.1.125 --accounts 4 --delete-chars

Only temporary test accounts/chars are used.  The default password is
kept short because Diablo II Battle.net passwords are limited to 12 chars.
"""

import argparse
import hashlib
import json
import os
import socket
import struct
import sys
import threading
import time


# ---------------------------------------------------------------------------
# Battle.net protocol helpers
# ---------------------------------------------------------------------------

SID_ENTERCHAT = 0x0a
SID_JOINCHANNEL = 0x0c
SID_CHATCOMMAND = 0x0e
SID_CHATEVENT = 0x0f
SID_PING = 0x25
SID_LOGONRESPONSE2 = 0x3a
SID_CREATEACCOUNT2 = 0x3d
SID_LOGONREALMEX = 0x3e
SID_QUERYREALMS2 = 0x40
SID_AUTH_INFO = 0x50
SID_AUTH_CHECK = 0x51

# Realm (MCP) packets
MCP_STARTUP = 0x01
MCP_CHARCREATE = 0x02
MCP_CREATEGAME = 0x03
MCP_JOINGAME = 0x04
MCP_GAMELIST = 0x05
MCP_GAMEINFO = 0x06
MCP_CHARLOGON = 0x07
MCP_CHARDELETE = 0x0a
MCP_LADDER = 0x11
MCP_MOTD = 0x12
MCP_CANCELGAMECREATE = 0x13
MCP_CREATEQUEUE = 0x14
MCP_CHARRANK = 0x16
MCP_CHARLIST = 0x17
MCP_CHARUPGRADE = 0x18
MCP_CHARLIST2 = 0x19

D2_CHARCLASS_NAMES = ["Amazon", "Sorceress", "Necromancer", "Paladin",
                      "Barbarian", "Druid", "Assassin"]

CREATEGAME_STATUS = {
    0x00: "ok",
    0x01: "failed",
    0x1e: "invalid game name",
    0x1f: "game name already exists",
    0x20: "realm server down",
    0x32: "not available",
}


class ProtoError(RuntimeError):
    pass


def _rol(value, count):
    count %= 32
    return ((value << count) | (value >> (32 - count))) & 0xffffffff


def xsha1(data):
    """Battle.net's broken SHA-1 (little-endian words, ROL(1, x) schedule)."""
    state = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0]
    for offset in range(0, len(data), 64):
        words = list(struct.unpack("<16I", data[offset:offset + 64].ljust(64, b"\0")))
        for i in range(16, 80):
            words.append(_rol(1, (words[i - 16] ^ words[i - 8] ^ words[i - 14] ^ words[i - 3]) & 31))
        a, b, c, d, e = state
        for i in range(80):
            if i < 20:
                f, k = (b & c) | ((~b & 0xffffffff) & d), 0x5a827999
            elif i < 40:
                f, k = b ^ c ^ d, 0x6ed9eba1
            elif i < 60:
                f, k = (b & c) | b & d | c & d, 0x8f1bbcdc
            else:
                f, k = b ^ c ^ d, 0xca62c1d6
            a, b, c, d, e = (_rol(a, 5) + f + e + k + words[i]) & 0xffffffff, a, _rol(b, 30), c, d
        state = [(x + y) & 0xffffffff for x, y in zip(state, (a, b, c, d, e))]
    return state


def password_hash(password):
    return struct.pack("<5I", *xsha1(password.lower().encode("latin-1")))


def tag(text):
    return text.encode("ascii")[::-1]


def cstring(text):
    if isinstance(text, str):
        text = text.encode("latin-1")
    return text + b"\0"


def split_one(data):
    """Split off one NUL-terminated string; return (text, remaining bytes)."""
    end = data.index(b"\0")
    return data[:end].decode("latin-1", "replace"), data[end + 1:]


def split_cstrings(data, count):
    strings = []
    rest = data
    for _ in range(count):
        text, rest = split_one(rest)
        strings.append(text)
    return strings, rest


class BnetClient(object):
    """Minimal D2 1.14d Battle.net client (BNCS framing: ff id len payload)."""

    def __init__(self, host, port, product="D2XP", timeout=10.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.timeout = timeout
        self.product = product
        self.buffer = b""
        self.client_token = 0x1234abcd
        self.server_token = None
        self.sock.sendall(b"\x01")

    def send(self, packet_id, payload=b""):
        self.sock.sendall(struct.pack("<BBH", 0xff, packet_id, len(payload) + 4) + payload)

    def _fill(self, count, deadline):
        while len(self.buffer) < count:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ProtoError("timed out waiting for Battle.net data")
            self.sock.settimeout(remaining)
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                raise ProtoError("Battle.net socket error: %s" % exc)
            if not data:
                raise ProtoError("Battle.net server closed the connection")
            self.buffer += data

    def recv(self, timeout=None):
        deadline = time.time() + (self.timeout if timeout is None else timeout)
        while True:
            self._fill(4, deadline)
            marker, packet_id, length = struct.unpack("<BBH", self.buffer[:4])
            if marker != 0xff or length < 4:
                raise ProtoError("bad Battle.net packet header %r" % self.buffer[:4])
            self._fill(length, deadline)
            payload, self.buffer = self.buffer[4:length], self.buffer[length:]
            if packet_id == SID_PING:
                self.send(SID_PING, payload)
                continue
            return packet_id, payload

    def expect(self, packet_id, timeout=None):
        deadline = time.time() + (self.timeout if timeout is None else timeout)
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ProtoError("timed out waiting for Battle.net packet 0x%02x" % packet_id)
            got, payload = self.recv(remaining)
            if got == packet_id:
                return payload

    def handshake(self):
        self.send(SID_AUTH_INFO, struct.pack("<I", 0) + tag("IX86") + tag(self.product)
                  + struct.pack("<I", 0xd3) + tag("enUS")
                  + struct.pack("<IiII", 0, 0, 0x409, 0x409)
                  + b"USA\0United States\0")
        payload = self.expect(SID_AUTH_INFO)
        _logon_type, self.server_token = struct.unpack("<II", payload[:8])
        key = struct.pack("<4I", 13, 1, 12345, 0) + b"\0" * 20
        self.send(SID_AUTH_CHECK, struct.pack("<IIIII", self.client_token, 0x01010101,
                                              0x12345678, 1, 0)
                  + key + b"starcraft.exe 01/01/00 00:00:00 1000000\0tester\0")
        payload = self.expect(SID_AUTH_CHECK)
        return struct.unpack("<I", payload[:4])[0]

    def create_account(self, username, password):
        self.send(SID_CREATEACCOUNT2, password_hash(password)
                  + username.encode("latin-1") + b"\0")
        return struct.unpack("<I", self.expect(SID_CREATEACCOUNT2)[:4])[0]

    def login(self, username, password):
        tokens = struct.pack("<II", self.client_token, self.server_token)
        proof = struct.pack("<5I", *xsha1(tokens + password_hash(password)))
        self.send(SID_LOGONRESPONSE2, tokens + proof
                  + username.encode("latin-1") + b"\0")
        return struct.unpack("<I", self.expect(SID_LOGONRESPONSE2)[:4])[0]

    def query_realms(self):
        self.send(SID_QUERYREALMS2)
        reply = self.expect(SID_QUERYREALMS2)
        _unknown, count = struct.unpack("<II", reply[:8])
        rest = reply[8:]
        realms = []
        for _ in range(count):
            if len(rest) < 4:
                break
            rest = rest[4:]
            name, rest = split_one(rest)
            desc, rest = split_one(rest)
            realms.append((name, desc))
        return realms

    def realm_logon(self, realm):
        self.send(SID_LOGONREALMEX, struct.pack("<I", 1) + bytes(20) + cstring(realm))
        reply = self.expect(SID_LOGONREALMEX)
        if len(reply) < 72:
            return None
        port = struct.unpack(">H", reply[20:22])[0]
        if port == 0:
            return None
        # What the D2 client passes to MCP_STARTUP: handover cookie without
        # the address/port block that PvPGN inserted.
        return port, reply[:16] + reply[24:72] + reply[72:]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Realm / MCP client
# ---------------------------------------------------------------------------

class RealmClient(object):
    """Diablo II realm client (d2cs), framing is <length u16><type u8>."""

    def __init__(self, host, port, timeout=10.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.sendall(b"\x01")
        self.timeout = timeout
        self.buffer = b""

    def send(self, packet_type, payload=b""):
        self.sock.sendall(struct.pack("<HB", len(payload) + 3, packet_type) + payload)

    def _fill(self, count, deadline):
        while len(self.buffer) < count:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ProtoError("timed out waiting for realm data")
            self.sock.settimeout(remaining)
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                raise ProtoError("realm socket error: %s" % exc)
            if not data:
                raise ProtoError("realm server closed the connection")
            self.buffer += data

    def recv(self, timeout=None):
        deadline = time.time() + (self.timeout if timeout is None else timeout)
        self._fill(3, deadline)
        length, packet_type = struct.unpack("<HB", self.buffer[:3])
        if length < 3 or length > 0x8000:
            raise ProtoError("bad realm packet length %u" % length)
        self._fill(length, deadline)
        payload = self.buffer[3:length]
        self.buffer = self.buffer[length:]
        return packet_type, payload

    def expect(self, packet_type, timeout=None):
        deadline = time.time() + (self.timeout if timeout is None else timeout)
        skipped = []
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise ProtoError("timed out waiting for realm packet 0x%02x (saw %s)"
                                 % (packet_type, [hex(x) for x in skipped[-4:]]))
            got, payload = self.recv(remaining)
            if got == packet_type:
                return payload
            skipped.append(got)

    def startup(self, startup_data):
        self.send(MCP_STARTUP, startup_data)
        return struct.unpack("<I", self.expect(MCP_STARTUP)[:4])[0]

    def characters(self, wanted=8, with_expiry=True):
        packet_type = MCP_CHARLIST2 if with_expiry else MCP_CHARLIST
        self.send(packet_type, struct.pack("<HH", wanted, 0))
        reply = self.expect(packet_type)
        _maxchar, count, _zero, _count2 = struct.unpack("<HHHH", reply[:8])
        rest = reply[8:]
        result = []
        for _ in range(count):
            if with_expiry:
                rest = rest[4:]
            name, rest = split_one(rest)
            portrait, rest = split_one(rest)
            result.append((name, portrait))
        return count, result

    def create_character(self, name, character_class=1, status=0x20):
        self.send(MCP_CHARCREATE, struct.pack("<HHH", character_class, 0, status)
                  + cstring(name))
        return struct.unpack("<I", self.expect(MCP_CHARCREATE)[:4])[0]

    def logon_character(self, name):
        self.send(MCP_CHARLOGON, cstring(name))
        return struct.unpack("<I", self.expect(MCP_CHARLOGON)[:4])[0]

    def delete_character(self, name):
        self.send(MCP_CHARDELETE, struct.pack("<H", 0) + cstring(name))
        return struct.unpack("<I", self.expect(MCP_CHARDELETE)[2:6])[0]

    def create_game(self, name, password="", description="", seqno=2, flags=0,
                    level_difference=0, players=8):
        self.send(MCP_CREATEGAME, struct.pack("<HIBBB", seqno, flags, 1,
                                              level_difference, players)
                  + cstring(name) + cstring(password) + cstring(description))

    def create_game_reply(self, timeout=None):
        reply = self.expect(MCP_CREATEGAME, timeout)
        seqno, game_id, _zero, status = struct.unpack("<HHHI", reply[:10])
        return seqno, game_id, status

    def join_game(self, name, password="", seqno=3):
        self.send(MCP_JOINGAME, struct.pack("<H", seqno) + cstring(name)
                  + cstring(password))

    def join_game_reply(self, timeout=None):
        reply = self.expect(MCP_JOINGAME, timeout)
        _seqno, game_id, _zero, address, token, status = struct.unpack("<HHHIII", reply[:18])
        return game_id, address, token, status

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# D2GS compressed stream decompressor
# ---------------------------------------------------------------------------

HUFF_LENGTHS = [
    1, 4, 6, 7, 7, 6, 7, 7, 7, 8, 7, 8, 8, 7, 9, 8, 8, 8, 7, 6, 6, 7, 8, 8, 8, 9, 9, 10, 10, 8, 7, 8, 8, 10, 10, 10, 10, 9, 10, 10, 9, 10, 10, 10, 10, 10, 10, 11, 9, 9, 10, 10, 10, 10, 10, 10, 10, 10, 10, 9, 10, 10, 10, 10, 9, 10, 10, 9, 10, 9, 10, 10, 10, 10, 10, 10, 9, 9, 10, 11, 9, 8, 9, 10, 11, 9, 9, 10, 9, 10, 10, 10, 11, 10, 10, 10, 10, 10, 9, 9, 9, 10, 10, 7, 7, 7, 10, 9, 8, 7, 10, 10, 10, 11, 10, 10, 10, 10, 10, 10, 10, 10, 10, 11, 10, 10, 10, 10, 7, 10, 10, 10, 11, 11, 11, 11, 11, 10, 10, 11, 11, 11, 11, 10, 9, 11, 11, 10, 11, 9, 9, 9, 10, 11, 11, 11, 11, 11, 11, 11, 10, 11, 10, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 11, 10, 11, 10, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 10, 11, 10, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 11, 10, 11, 11, 11, 11, 11, 11, 6
]
SCMD_FIXED_SIZES = {
    0: 1, 1: 8, 2: 1, 3: 12, 4: 1, 5: 1, 6: 1, 7: 6, 8: 6, 9: 11, 10: 6, 11: 6, 12: 9, 13: 13, 14: 12, 15: 16, 16: 16, 17: 8, 18: 26, 19: 14, 20: 18, 21: 11, 24: 15, 25: 2, 26: 2, 27: 3, 28: 5, 29: 3, 30: 4, 31: 6, 32: 10, 33: 12, 34: 12, 35: 13, 36: 90, 37: 90, 39: 40, 40: 103, 41: 97, 42: 15, 44: 8, 63: 8, 64: 13, 66: 6, 69: 13, 71: 11, 72: 11, 76: 16, 77: 17, 78: 7, 79: 1, 80: 15, 81: 14, 82: 42, 83: 10, 84: 3, 87: 14, 88: 7, 89: 26, 90: 40, 92: 5, 93: 6, 94: 38, 95: 5, 96: 7, 97: 2, 98: 7, 99: 21, 101: 7, 102: 7, 103: 16, 104: 21, 105: 12, 106: 12, 107: 16, 108: 16, 109: 10, 110: 1, 111: 1, 112: 1, 113: 1, 114: 1, 115: 32, 116: 10, 117: 13, 118: 6, 119: 2, 120: 21, 121: 6, 122: 13, 123: 8, 124: 6, 125: 18, 126: 5, 127: 10, 128: 4, 129: 20, 130: 29, 137: 2, 138: 6, 139: 6, 140: 11, 141: 7, 142: 10, 143: 33, 144: 13, 145: 26, 146: 6, 147: 8, 149: 13, 150: 9, 151: 1, 152: 7, 153: 16, 154: 17, 155: 7, 158: 7, 159: 8, 160: 10, 161: 7, 162: 8, 163: 24, 164: 3, 165: 8, 167: 7, 169: 7, 171: 7
}


def _build_huffman(lengths):
    counts = [0] * 16
    for length in lengths:
        counts[length] += 1
    offsets = [0] * 16
    for length in range(15, 0, -1):
        offsets[length] = offsets[0]
        offsets[0] += counts[length]
    symbols = [0] * 256
    for symbol in range(256):
        length = lengths[symbol]
        symbols[offsets[length]] = symbol
        offsets[length] += 1
    next_code = [0] * 256
    for i in range(1, 256):
        prev = symbols[i - 1]
        cur = symbols[i]
        next_code[cur] = (next_code[prev] + 1) >> (lengths[prev] - lengths[cur])
    table = {}
    for symbol in range(256):
        table[(lengths[symbol], next_code[symbol])] = symbol
    return table


HUFF_DECODE = _build_huffman(HUFF_LENGTHS)


def decompress_packet(data, max_out=8192):
    """Decode one Fog/D2 Huffman frame (MSB-first canonical codes)."""
    out = bytearray()
    code = 0
    length = 0
    bit = 0
    total_bits = len(data) * 8
    while len(out) < max_out and bit < total_bits:
        code = (code << 1) | ((data[bit // 8] >> (7 - (bit & 7))) & 1)
        bit += 1
        length += 1
        symbol = HUFF_DECODE.get((length, code))
        if symbol is not None:
            out.append(symbol)
            code = 0
            length = 0
        elif length >= 15:
            raise ProtoError("invalid D2GS Huffman code")
    return bytes(out)


# ---------------------------------------------------------------------------
# D2GS game client
# ---------------------------------------------------------------------------

class D2GSClient(object):
    """D2GS game client: compressed S->C frames, raw C->S packets."""

    def __init__(self, host, port, char_name, timeout=5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(0.05)
        self.sock.setblocking(False)
        self.rx = b""
        self.rx_frames = 0
        self.rx_packets = 0
        self.tx_packets = 0
        self.rx_bytes = 0
        self.char_name = char_name
        self.closed = False
        self.state = {
            "newgame": None,
            "act_ready": False,
            "unit_guid": None,
            "spawn": None,
            "peers": {},
            "chats": [],
            "move_updates": 0,
            "position_updates": 0,
            "pongs": 0,
            "counts": {},
            "unknown": [],
        }
        self._greeting = b""
        self._read_greeting()

    def _read_greeting(self):
        deadline = time.time() + 2.0
        while time.time() < deadline:
            try:
                data = self.sock.recv(64)
            except BlockingIOError:
                time.sleep(0.02)
                continue
            except OSError:
                data = b""
            if not data:
                if self._greeting:
                    break
                raise ProtoError("D2GS closed before greeting")
            self._greeting += data
            if len(self._greeting) >= 2:
                break
        if len(self._greeting) < 2 or self._greeting[:2] != b"\xaf\x01":
            raise ProtoError("unexpected D2GS greeting %r" % self._greeting[:8])
        if len(self._greeting) > 2:
            self.rx = self._greeting[2:]

    def send_raw(self, data):
        if self.closed:
            raise ProtoError("D2GS socket is closed")
        view = memoryview(data)
        sent = 0
        deadline = time.time() + 2.0
        while sent < len(data):
            try:
                sent += self.sock.send(view[sent:])
            except BlockingIOError:
                if time.time() > deadline:
                    raise ProtoError("D2GS send timeout")
                time.sleep(0.01)
            except OSError as exc:
                self.closed = True
                raise ProtoError("D2GS send error: %s" % exc)
        if os.environ.get("D2HLT_TX"):
            with open(os.environ["D2HLT_TX"], "a") as _dbg:
                _dbg.write("%s %.3f %s\n" % (self.char_name, time.time(), bytes(data).hex()))
        self.tx_packets += 1

    def gamelogon(self, game_hash, game_id, char_class, language=0, version=0x0e):
        name = self.char_name.encode("latin-1", "replace")[:15].ljust(16, b"\0")
        pkt = (bytes([0x68])
               + struct.pack("<IHBI", game_hash & 0xffffffff, game_id & 0xffff,
                             char_class & 0xff, version)
               + bytes(8) + bytes([language & 0xff]) + name)
        assert len(pkt) == 37
        self.send_raw(pkt)

    def join_act(self):
        self.send_raw(b"\x6b")

    def leave_game(self):
        try:
            self.send_raw(b"\x69")
        except ProtoError:
            pass

    def keepalive(self):
        self.send_raw(b"\x0b")

    def ping(self, seq):
        # D2CltSysHeartbeatStrc is 13 bytes: opcode, tick, delay, warden.
        # (The server packet-size table expects 13; sending only 9 would
        # leave 4 bytes of the next packet stuck in the parser.)
        self.send_raw(struct.pack("<Biii", 0x6d, int(time.time()) & 0x7fffffff,
                                  0, 0))

    def walk_to(self, x, y, run=False):
        self.send_raw(struct.pack("<BHH", 0x03 if run else 0x01, x & 0xffff, y & 0xffff))

    def chat(self, text, target=""):
        raw = text.encode("latin-1", "replace")[:255]
        target_raw = target.encode("latin-1", "replace")[:15]
        # The 1.14d server's packet-size parser expects three NUL-terminated
        # strings after the 3-byte header (message, target, extra).  The
        # game handler itself reads message and target; target empty means
        # broadcast.  The third empty string keeps the stream parser in sync.
        self.send_raw(bytes([0x15, 0x00, 0x00]) + raw + b"\0" + target_raw
                      + b"\0\0")

    def poll(self, timeout=0.05):
        if self.closed:
            return
        deadline = time.time() + timeout
        while True:
            try:
                data = self.sock.recv(65536)
            except BlockingIOError:
                break
            except OSError:
                self.closed = True
                return
            if not data:
                self.closed = True
                return
            self.rx += data
            self.rx_bytes += len(data)
            if time.time() >= deadline and len(self.rx) < 160:
                break
            if len(data) < 65536:
                break
        self._parse_frames()

    def _parse_frames(self):
        while len(self.rx) >= 1:
            first = self.rx[0]
            if first < 0xf0:
                size, header = first, 1
            else:
                if len(self.rx) < 2:
                    return
                size = self.rx[1] + ((first & 0x0f) << 8)
                header = 2
            if size <= header or size > 0x3000:
                self.closed = True
                raise ProtoError("bad D2GS frame size %u" % size)
            if len(self.rx) < size:
                return
            payload = self.rx[header:size]
            self.rx = self.rx[size:]
            self.rx_frames += 1
            try:
                plain = decompress_packet(payload)
            except ProtoError:
                self.closed = True
                raise
            self._handle_frame(plain)

    def _handle_frame(self, data):
        if os.environ.get("D2HLT_DUMP"):
            with open(os.environ["D2HLT_DUMP"], "a") as _dbg:
                _dbg.write("%s %.3f %s\n" % (self.char_name, time.time(), data.hex()))
        counts = self.state["counts"]
        off = 0
        broke = False
        while off < len(data):
            op = data[off]
            counts[op] = counts.get(op, 0) + 1
            size = self._packet_size(data, off, op)
            if size is None:
                if op not in self.state["unknown"] and len(self.state["unknown"]) < 12:
                    self.state["unknown"].append(op)
                broke = True
                break
            if size <= 0 or off + size > len(data):
                broke = True
                break
            self._handle_packet(data, off, op, size)
            off += size
            self.rx_packets += 1
        if broke:
            # Complex variable-size packets (0xAA/0xAC/0x9D...) can stop the
            # sequential walk; recover the events we care about by scanning.
            self._scan_events(data)

    def _packet_size(self, data, off, op):
        if op == 0x5b:
            if off + 3 > len(data):
                return None
            length = struct.unpack_from("<H", data, off + 1)[0]
            return length if length >= 0x24 else None
        if op == 0x26:
            # 10-byte fixed header, then NUL-terminated name + message.
            if off + 12 > len(data):
                return None
            n0 = data.find(b"\0", off + 10)
            if n0 < 0:
                return None
            n1 = data.find(b"\0", n0 + 1)
            if n1 < 0:
                return None
            return (n1 - off) + 1
        if op == 0x16:
            if off + 2 > len(data):
                return None
            return 2 + 9 * data[off + 1]
        if op == 0x94:
            if off + 2 > len(data):
                return None
            return (data[off + 1] + 2) * 3
        if op == 0x3e:
            if off + 2 > len(data):
                return None
            return data[off + 1]
        return SCMD_FIXED_SIZES.get(op)

    def _handle_packet(self, data, off, op, size):
        st = self.state
        if op in (0x0d, 0x0e, 0x0f) and size >= 6:
            st["position_updates"] += 1
        if op == 0x01 and size >= 8:
            difficulty = data[off + 1]
            arena = struct.unpack_from("<I", data, off + 2)[0]
            expansion = data[off + 6]
            ladder = data[off + 7]
            st["newgame"] = (difficulty, expansion, ladder, arena)
        elif op == 0x02 or op == 0x04:
            st["act_ready"] = True
        elif op == 0x0b and size >= 6:
            unit_type = data[off + 1]
            guid = struct.unpack_from("<I", data, off + 2)[0]
            if unit_type == 0 and guid != 0xffffffff:
                st["unit_guid"] = guid
        elif op == 0x15 and size >= 11:
            unit_type = data[off + 1]
            guid = struct.unpack_from("<I", data, off + 2)[0]
            x, y = struct.unpack_from("<HH", data, off + 6)
            if unit_type == 0 and guid != 0xffffffff:
                if st["unit_guid"] is None:
                    st["unit_guid"] = guid
                if guid == st["unit_guid"] and x and y:
                    st["spawn"] = (x, y)
        elif op == 0x59 and size >= 26:
            guid = struct.unpack_from("<I", data, off + 1)[0]
            name = data[off + 6:off + 22].split(b"\0")[0].decode("latin-1", "replace")
            if name.lower() == self.char_name.lower():
                st["unit_guid"] = guid
        elif op == 0x5b and size >= 0x24:
            guid = struct.unpack_from("<I", data, off + 3)[0]
            name = data[off + 8:off + 24].split(b"\0")[0].decode("latin-1", "replace")
            if name:
                st["peers"][name.lower()] = guid
        elif op == 0x5a and size >= 0x28:
            name = data[off + 8:off + 24].split(b"\0")[0].decode("latin-1", "replace")
            if name:
                st.setdefault("system_names", set()).add(name.lower())
        elif op == 0x26:
            msg_type = data[off + 1]
            n0 = data.find(b"\0", off + 10)
            name = data[off + 10:n0].decode("latin-1", "replace") if n0 >= 0 else ""
            if n0 >= 0:
                n1 = data.find(b"\0", n0 + 1)
                end = n1 if n1 >= 0 else off + size
                text = data[n0 + 1:end].decode("latin-1", "replace")
            else:
                text = ""
            if msg_type == 0x01:
                st["chats"].append((name, text))
            else:
                st.setdefault("whispers", []).append((name, text))

    def _scan_events(self, data):
        st = self.state
        own = st["unit_guid"]
        if own is not None:
            marker = b"\x15\x00" + struct.pack("<I", own)
            idx = data.find(marker)
            while idx >= 0 and idx + 11 <= len(data):
                x, y = struct.unpack_from("<HH", data, idx + 6)
                if x and y:
                    st["spawn"] = (x, y)
                    break
                idx = data.find(marker, idx + 1)
            for op in (0x0d, 0x0e, 0x0f):
                if bytes([op, 0x00]) + struct.pack("<I", own) in data:
                    st["move_updates"] += 1
        # Player roster packets (0x5B) are variable length; recognise them
        # by the packet header + embedded character name.
        for idx in range(0, max(0, len(data) - 0x24 + 1)):
            if data[idx] != 0x5b:
                continue
            length = struct.unpack_from("<H", data, idx + 1)[0]
            if length < 0x24 or idx + length > len(data):
                continue
            name = data[idx + 8:idx + 24].split(b"\0")[0].decode("latin-1", "replace")
            if name:
                guid = struct.unpack_from("<I", data, idx + 3)[0]
                st["peers"][name.lower()] = guid
        # Chat lines can also be recovered by their unique test text;
        # a variable-size packet before them can stop the sequential walk.
        pos = data.find(b"HLT-")
        while pos >= 0:
            end = data.find(b"\0", pos)
            if end < 0:
                break
            text = data[pos:end].decode("latin-1", "replace")
            if text and all(existing != text for _who, existing in st["chats"]):
                st["chats"].append((self.char_name, text))
            pos = data.find(b"HLT-", end + 1)

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Test orchestration
# ---------------------------------------------------------------------------

def char_name_for(prefix, index):
    # Diablo II names: letters, '_', '-', '.' and must start with a letter.
    letters = ""
    n = index
    while True:
        letters = chr(ord("A") + (n % 26)) + letters
        n = n // 26 - 1
        if n < 0:
            break
    return (prefix + letters)[:15]


def log(message):
    print(message, flush=True)


def log_client(name, message):
    print("[%s] %s" % (name, message), flush=True)


def create_session(host, args, index, char_name, account):
    """Login, find/create the character, and log the character on."""
    bnet = BnetClient(host, args.bnet_port, product="D2XP", timeout=10.0)
    status = bnet.handshake()
    if status != 0:
        raise ProtoError("Battle.net handshake refused (status %u)" % status)
    status = bnet.login(account, args.password)
    if status == 1:
        if not args.allow_create_account:
            raise ProtoError("account %s does not exist (use --no-create-account to disable)" % account)
        created = bnet.create_account(account, args.password)
        if created != 0:
            raise ProtoError("could not create account %s (status %u)" % (account, created))
        status = bnet.login(account, args.password)
    if status != 0:
        raise ProtoError("login as %s failed (status %u: %s)"
                         % (account, status, "bad password" if status == 2 else "refused"))
    realms = bnet.query_realms()
    if not realms:
        raise ProtoError("Battle.net server returned no realms")
    realm_name = args.realm
    if not realm_name:
        realm_name = realms[0][0]
    elif realm_name not in [name for name, _desc in realms]:
        raise ProtoError("realm %s not found (available: %s)"
                         % (realm_name, ", ".join(name for name, _desc in realms)))
    handover = bnet.realm_logon(realm_name)
    if not handover:
        raise ProtoError("realm logon for %s refused" % realm_name)
    realm_port, startup = handover
    realm = RealmClient(host, realm_port, timeout=10.0)
    status = realm.startup(startup)
    if status != 0:
        raise ProtoError("MCP_STARTUP refused (status %u)" % status)
    try:
        _count, chars = realm.characters()
        existing = {name.lower(): name for name, _portrait in chars}
        if char_name.lower() not in existing:
            created = realm.create_character(char_name, args.char_class, 0x20)
            if created != 0:
                # Another run may have made it a moment ago; check again.
                _count, chars = realm.characters()
                existing = {name.lower(): name for name, _portrait in chars}
                if char_name.lower() not in existing:
                    raise ProtoError("character %s creation failed (status %u)"
                                     % (char_name, created))
            else:
                log_client(account, "created character %s (%s)"
                           % (char_name, D2_CHARCLASS_NAMES[args.char_class]))
        else:
            log_client(account, "character %s already exists" % char_name)
        status = realm.logon_character(char_name)
        if status != 0:
            raise ProtoError("character %s logon failed (status %u)" % (char_name, status))
    except Exception:
        realm.close()
        bnet.close()
        raise
    return {"index": index, "account": account, "char": char_name,
            "bnet": bnet, "realm": realm, "realm_name": realm_name}


def create_game_with_retry(realm, base_name, password, description, timeout=10.0):
    """Create a game; PvPGN/D2CS needs a moment to allocate it on D2GS."""
    candidates = [base_name]
    if len(base_name) <= 13:
        candidates += [base_name + "%02d" % n for n in range(2, 100)]
    last_status = None
    for name in candidates:
        realm.create_game(name, password, description)
        try:
            _seqno, _gid, status = realm.create_game_reply(timeout=timeout)
        except ProtoError:
            # A create request that timed out can still be waiting for a GS
            # slot; try the next name, but keep the original error visible.
            last_status = "timeout"
            continue
        last_status = status
        if status == 0:
            return name
        if status != 0x1f:  # only "name already exists" is worth retrying
            raise ProtoError("create game %s failed (status 0x%x: %s)"
                             % (name, status, CREATEGAME_STATUS.get(status, "unknown")))
    raise ProtoError("could not create a game (last status %r)" % last_status)


def join_game_with_retry(realm, game_name, password, timeout=10.0):
    deadline = time.time() + timeout
    while True:
        realm.join_game(game_name, password)
        try:
            return realm.join_game_reply(timeout=min(timeout, 3.0))
        except ProtoError:
            if time.time() >= deadline:
                raise
            time.sleep(0.5)


def enter_d2gs(host, port, session, game_id, token, args, timeout=10.0):
    gs = D2GSClient(host, port, session["char"], timeout=5.0)
    gs.gamelogon(token, game_id, args.char_class, language=0, version=0x0e)
    time.sleep(0.8)
    gs.join_act()
    deadline = time.time() + timeout
    next_join = time.time() + 2.0
    while time.time() < deadline:
        gs.poll(0.1)
        if gs.state["spawn"] is not None and gs.state["unit_guid"] is not None:
            return gs
        if time.time() >= next_join:
            # If the character load took longer, sending JOIN_ACT again is
            # harmless while the server is still waiting for the act.
            gs.join_act()
            next_join = time.time() + 2.5
    state = gs.state
    raise ProtoError("did not enter game %s (char %s): guid=%r spawn=%r act=%r newgame=%r"
                     % (game_id, session["char"], state["unit_guid"], state["spawn"],
                        state["act_ready"], state["newgame"]))


def run_client(session, gs, args, all_ready, stop_event, results, chat_marker):
    """Game loop for one client: read state, heartbeat, chat and movement."""
    char = session["char"]
    state = gs.state
    result = {
        "account": session["account"], "char": char, "entered": False,
        "spawn": None, "guid": None, "peers": [],
        "moves": 0, "heartbeats": 0, "pings": 0, "errors": [],
        "frames": 0, "rx_bytes": 0, "chats_sent": [],
    }
    last_keep = 0.0
    last_ping = 0.0
    last_move = 0.0
    last_chat = time.time()
    move_phase = 0
    chats_sent = 0
    ping_seq = 0
    start = time.time()
    deadline = start + args.duration
    try:
        while not stop_event.is_set() and time.time() < deadline:
            gs.poll(0.05)
            if gs.closed:
                result["errors"].append("D2GS connection closed")
                break
            now = time.time()
            if now - last_keep >= 2.0:
                gs.keepalive()
                last_keep = now
                result["heartbeats"] += 1
            if now - last_ping >= 5.0:
                ping_seq += 1
                gs.ping(ping_seq)
                last_ping = now
                result["pings"] += 1
            if all_ready.is_set() and state["spawn"] is not None:
                if now - last_move >= 1.2:
                    x0, y0 = state["spawn"]
                    # Stay within the server's 50-unit range check: alternate
                    # between the spawn point and a point 30 units away.
                    dx, dy = (30, 30) if move_phase == 0 else (0, 0)
                    gs.walk_to(x0 + dx, y0 + dy)
                    move_phase ^= 1
                    last_move = now
                    result["moves"] += 1
                if chats_sent < 2 and now - last_chat >= 1.5:
                    text = "%s%s-%d" % (chat_marker, char, chats_sent + 1)
                    gs.chat(text)
                    result["chats_sent"].append(text)
                    chats_sent += 1
                    last_chat = now
            if all_ready.is_set() and chats_sent >= 2 and now - start > min(args.duration - 2, 8):
                # Keep the game alive for the remaining seconds while still
                # reading packets; no need to stop early.
                pass
        # final drain to collect late chat echoes
        end = time.time() + 1.5
        while time.time() < end:
            gs.poll(0.05)
            if gs.closed:
                break
    except Exception as exc:
        result["errors"].append(str(exc))
        log_client(char, "error: %s" % exc)
    result["frames"] = gs.rx_frames
    result["rx_bytes"] = gs.rx_bytes
    result["guid"] = state["unit_guid"]
    result["spawn"] = state["spawn"]
    result["peers"] = sorted(state["peers"].keys())
    result["chat_echoes"] = list(state["chats"])
    result["entered"] = state["spawn"] is not None
    result["state"] = {
        "newgame": state["newgame"],
        "act_ready": state["act_ready"],
        "unit_guid": state["unit_guid"],
        "spawn": state["spawn"],
        "peers": len(state["peers"]),
        "chats": len(state["chats"]),
        "move_updates": state["move_updates"],
        "position_updates": state["position_updates"],
        "unknown_packets": state["unknown"],
    }
    results[char] = result


def cleanup_characters(sessions, args):
    for session in sessions:
        try:
            realm = session["realm"]
            status = realm.delete_character(session["char"])
            log_client(session["account"], "delete character %s -> %u"
                       % (session["char"], status))
        except Exception as exc:
            log_client(session["account"], "delete character failed: %s" % exc)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Headless Diablo II 1.14d test clients for PvPGN/d2gs-pvpgn")
    parser.add_argument("--host", default="127.0.0.1",
                        help="server address (bnetd/d2cs/d2gs); default 127.0.0.1")
    parser.add_argument("--bnet-port", type=int, default=6112,
                        help="bnetd port (default 6112)")
    parser.add_argument("--d2gs-port", type=int, default=4000,
                        help="D2GS port (default 4000)")
    parser.add_argument("--d2gs-host", default=None,
                        help="D2GS address if different from --host")
    parser.add_argument("--accounts", type=int, default=4,
                        help="number of simultaneous clients (default 4)")
    parser.add_argument("--account-prefix", default="hlbot",
                        help="account name prefix (default hlbot)")
    parser.add_argument("--char-prefix", default="Hbot",
                        help="character name prefix (default Hbot)")
    parser.add_argument("--password", default="Headless123",
                        help="account password (max 12 chars; default Headless123)")
    parser.add_argument("--realm", default=None,
                        help="realm name (default: first realm from bnetd)")
    parser.add_argument("--game", default=None,
                        help="game/room name; default HLT + HHMMSS")
    parser.add_argument("--game-password", default="",
                        help="optional game password")
    parser.add_argument("--game-desc", default="headless client test",
                        help="game description")
    parser.add_argument("--game-event", action="store_true",
                        help="prefix game name with EVENT (enhanced room)")
    parser.add_argument("--char-class", type=int, default=1, choices=range(7),
                        help="character class 0..6 (default 1 Sorceress)")
    parser.add_argument("--duration", type=float, default=20.0,
                        help="seconds to keep clients in game (default 20)")
    parser.add_argument("--allow-create-account", dest="allow_create_account",
                        action="store_true", default=True,
                        help="create missing temporary accounts (default on)")
    parser.add_argument("--no-create-account", dest="allow_create_account",
                        action="store_false")
    parser.add_argument("--delete-chars", action="store_true",
                        help="delete the temporary characters after the test")
    parser.add_argument("--no-verify-peers", action="store_true",
                        help="do not fail if a client did not see every peer")
    parser.add_argument("--json", action="store_true",
                        help="print a JSON summary")
    args = parser.parse_args(argv)
    if args.accounts < 1 or args.accounts > 8:
        parser.error("--accounts must be between 1 and 8")
    if len(args.password) > 12:
        parser.error("--password must be at most 12 characters (D2 Battle.net limit)")
    if len(args.password) < 1:
        parser.error("--password must not be empty")
    if args.duration < 5:
        parser.error("--duration must be at least 5 seconds")

    game_name = args.game or ("HLT" + time.strftime("%H%M%S"))
    if args.game_event and not game_name.upper().startswith("EVENT"):
        game_name = "EVENT" + game_name
    if len(game_name) > 15:
        parser.error("game name must be at most 15 characters")

    host = args.host
    sessions = []
    clients = []
    results = {}
    all_ready = threading.Event()
    stop_event = threading.Event()
    chat_marker = "HLT-"
    log("headless D2 test: host=%s bnet=%u accounts=%u game=%s duration=%.0fs"
        % (host, args.bnet_port, args.accounts, game_name, args.duration))

    try:
        # Prepare every account and character first.
        for index in range(args.accounts):
            account = "%s%d" % (args.account_prefix, index + 1)
            char_name = char_name_for(args.char_prefix, index)
            session = create_session(host, args, index, char_name, account)
            sessions.append(session)
            log_client(account, "logged in (%s/%s, realm %s)"
                       % (char_name, D2_CHARCLASS_NAMES[args.char_class],
                          session["realm_name"]))

        host_session = sessions[0]
        realm = host_session["realm"]
        game_name = create_game_with_retry(realm, game_name, args.game_password,
                                           args.game_desc)
        game_id, address, token, status = join_game_with_retry(
            realm, game_name, args.game_password)
        if status != 0:
            raise ProtoError("host join game failed (status %#x)" % status)
        d2gs_host = args.d2gs_host or host
        log("game %s created: d2gs_id=%u token=%#x address=%#x"
            % (game_name, game_id, token, address))
        gs = enter_d2gs(d2gs_host, args.d2gs_port, host_session, game_id, token,
                        args)
        clients.append((host_session, gs))
        log_client(host_session["account"], "entered game %s (guid %r, spawn %r)"
                   % (game_name, gs.state["unit_guid"], gs.state["spawn"]))

        # Guests join the same room. Each gets its own token from d2cs.
        for session in sessions[1:]:
            game_id, address, token, status = join_game_with_retry(
                session["realm"], game_name, args.game_password)
            if status != 0:
                raise ProtoError("%s join game failed (status %#x)"
                                 % (session["account"], status))
            gs = enter_d2gs(d2gs_host, args.d2gs_port, session, game_id, token,
                            args)
            clients.append((session, gs))
            log_client(session["account"], "entered game %s (guid %r, spawn %r)"
                       % (game_name, gs.state["unit_guid"], gs.state["spawn"]))

        # All clients are in the room; now run them together.
        threads = []
        for session, gs in clients:
            thread = threading.Thread(
                target=run_client,
                args=(session, gs, args, all_ready, stop_event, results, chat_marker),
                name="d2sim-" + session["char"])
            thread.daemon = True
            thread.start()
            threads.append(thread)
        all_ready.set()

        # Wait for every client thread (they stop at the configured deadline).
        for thread in threads:
            thread.join()
        # Give the server time to flush chat/packet replies.
        for _session, gs in clients:
            try:
                gs.poll(0.05)
            except Exception:
                pass

        # Leave cleanly so d2gs saves the characters and releases the game.
        time.sleep(0.5)
        for session, gs in clients:
            gs.leave_game()
            p = time.time() + 0.7
            while time.time() < p:
                try:
                    gs.poll(0.05)
                except Exception:
                    break
                time.sleep(0.02)
            gs.close()
            log_client(session["account"], "left game (saved)")
        time.sleep(1.0)

        if args.delete_chars:
            cleanup_characters(sessions, args)

        # Read whatever arrived after leave before closing realm connections.
        for session in sessions:
            try:
                session["realm"].close()
                session["bnet"].close()
            except Exception:
                pass

        names = sorted(session["char"].lower() for session in sessions)
        expected_chats = []
        for session in sessions:
            for n in (1, 2):
                expected_chats.append(("%s%s-%d" % (chat_marker, session["char"], n)).lower())

        passed = True
        summary = []
        for session in sessions:
            char = session["char"]
            result = results.get(char)
            names_ok = True
            chats_ok = True
            if result is None:
                passed = False
                summary.append({"account": session["account"], "char": char,
                                "error": "no result (thread did not run)"})
                continue
            peers = set(result["peers"])
            seen_all = set(names).issubset(peers)
            echoed = set(text.lower() for _who, text in result["chat_echoes"])
            seen_chats = all(text in echoed for text in expected_chats)
            if not result["entered"] or result["errors"]:
                passed = False
            if not args.no_verify_peers and not seen_all:
                passed = False
            if not seen_chats:
                passed = False
            summary.append({
                "account": session["account"], "char": char,
                "entered": result["entered"], "guid": result["guid"],
                "spawn": result["spawn"], "peers": result["peers"],
                "peer_count": len(peers), "all_peers_seen": seen_all,
                "chat_echo_count": len(echoed), "all_chats_seen": seen_chats,
                "chat_echoes": result["chat_echoes"],
                "moves": result["moves"],
                "position_updates": result["state"]["position_updates"],
                "heartbeats": result["heartbeats"],
                "pings": result["pings"], "frames": result["frames"],
                "rx_bytes": result["rx_bytes"], "errors": result["errors"],
                "chats_sent": result["chats_sent"], "state": result["state"],
            })
            if args.json:
                continue
            log("[%s/%s] %s game=%s guid=%s spawn=%s peers=%u/%u chats=%u/%u "
                "moves=%u posupd=%u beats=%u pings=%u frames=%u errors=%s"
                % (session["account"], char,
                   "OK" if (result["entered"] and not result["errors"]
                            and (seen_all or args.no_verify_peers) and seen_chats) else "FAIL",
                   game_name, result["guid"], result["spawn"], len(peers),
                   len(names), len(echoed), len(expected_chats), result["moves"],
                   result["state"]["position_updates"], result["heartbeats"],
                   result["pings"], result["frames"],
                   result["errors"] or "-"))
        if args.json:
            print(json.dumps({"ok": passed, "game": game_name,
                              "clients": summary}, indent=2, sort_keys=True))
        else:
            log("RESULT: %s (game=%s, %u clients, game_id=%u)"
                % ("PASS" if passed else "FAIL", game_name, len(sessions), game_id))
        return 0 if passed else 1
    except Exception as exc:
        log("ERROR: %s" % exc)
        return 2
    finally:
        stop_event.set()
        for _session, gs in clients:
            try:
                gs.close()
            except Exception:
                pass
        for session in sessions:
            try:
                session["realm"].close()
            except Exception:
                pass
            try:
                session["bnet"].close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
