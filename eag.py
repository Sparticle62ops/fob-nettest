#!/usr/bin/env python3
"""FoB: EaglercraftX (EAG v4 handshake) client for CarrotCraft over WSS."""
import socket, ssl, os, base64, struct, zlib, json, sys, time, threading, random, string

HOST = "eagler.carrot-craft.org"
import os as _os
_D = _os.environ.get("FOB_DIR", "/workspace/fob")
LOG = open(_D + "/eag.log", "a", buffering=1)
POS = {"v": None}
MODE = "A"   # A: one MC packet per WS frame, no length prefix; B: varint-framed stream inside frames

def log(*a):
    LOG.write(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a) + "\n")

def be16(n): return struct.pack(">H", n)

def mstr(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack(">B", len(b)) + b   # byte-length strings in EAG handshake

def vs(s):
    b = s.encode()
    out = b""
    n = len(b)
    while True:
        x = n & 0x7F; n >>= 7
        if n: out += bytes([x | 0x80])
        else: return out + bytes([x]) + b

def varint(n):
    out = b""
    while True:
        x = n & 0x7F; n >>= 7
        if n: out += bytes([x | 0x80])
        else: return out + bytes([x])

def rvs(b, i):
    n = 0
    for k in range(5):
        v = b[i]; i += 1
        n |= (v & 0x7F) << (7*k)
        if not v & 0x80: return n, i
    raise ValueError

def rstr(b, i):
    n, j = rvs(b, i)
    return b[j:j+n].decode("utf-8", "replace"), j+n


def _socks5(host, port, timeout=15):
    st = socket.create_connection((host, port), timeout=timeout)
    st.sendall(b"\x05\x01\x00")
    r = st.recv(2)
    assert r == b"\x05\x00", "socks5 handshake failed %r" % r
    h = socket.gethostbyname(HOST)
    st.sendall(b"\x05\x01\x00\x01" + bytes(int(x) for x in h.split(".")) + struct.pack(">H", 443))
    r = st.recv(10)
    assert r[1] == 0, "socks5 connect refused %r" % r
    st.settimeout(timeout)
    return st

def ws_connect():
    key = base64.b64encode(os.urandom(16)).decode()
    proto = "EAG" + "".join(random.choices(string.ascii_lowercase, k=30))
    req = (f"GET / HTTP/1.1\r\nHost: {HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: minecraft.html\r\n"
           f"Sec-WebSocket-Protocol: {proto}\r\nUser-Agent: Mozilla/5.0 Chrome/1.8\r\n\r\n")
    ctx = ssl.create_default_context() if not os.environ.get("FOB_PROXY") else ssl._create_unverified_context()
    proxy = os.environ.get("FOB_PROXY")
    if proxy:
        p = proxy.split(":")
        sock = _socks5(p[0], int(p[1]))
    else:
        sock = socket.create_connection((HOST, 443), timeout=15)
    s = ctx.wrap_socket(sock, server_hostname=HOST)
    s.sendall(req.encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        c = s.recv(4096)
        if not c: raise EOFError("http closed")
        resp += c
    head = resp.split(b"\r\n\r\n", 1)[0]
    log("WS:", head.split(b"\r\n")[0].decode())
    return s

def send_frame(s, payload):
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    if n < 126: hdr = bytes([0x82, 0x80 | n])
    elif n < 65536: hdr = bytes([0x82, 0x80 | 126]) + be16(n)
    else: hdr = bytes([0x82, 0x80 | 127]) + struct.pack(">Q", n)
    s.sendall(hdr + mask + masked)

class FrameReader:
    def __init__(self, s):
        self.s = s
        self.buf = b""
    def _fill(self, n):
        while len(self.buf) < n:
            c = self.s.recv(65536)
            if not c:
                log("RAW-EOF: buffer had %d bytes: %s" % (len(self.buf), self.buf[:80].hex()))
                raise EOFError("ws closed")
            try:
                os.makedirs("frames", exist_ok=True)
                open("frames/rx_%03d.bin" % RXN[0], "wb").write(c)
            except Exception:
                pass
            log("RAW+ %d %s -> frames/rx_%03d.bin" % (len(c), c[:100].hex(), RXN[0]))
            RXN[0] += 1
            self.buf += c
    def read_frame(self, timeout=15):
        self.s.settimeout(timeout)
        self._fill(2)
        b0, b1 = self.buf[0], self.buf[1]
        self.buf = self.buf[2:]
        op = b0 & 0x0F
        ln = b1 & 0x7F
        if ln == 126: self._fill(2); ln = struct.unpack(">H", self.buf[:2])[0]; self.buf = self.buf[2:]
        elif ln == 127: self._fill(8); ln = struct.unpack(">Q", self.buf[:8])[0]; self.buf = self.buf[8:]
        self._fill(ln)
        data, self.buf = self.buf[:ln], self.buf[ln:]
        return op, data

RXN = [0]

def parse_text(j):
    try:
        d = json.loads(j)
    except Exception:
        return str(j)[:250]
    def walk(o):
        if isinstance(o, str): return o
        if isinstance(o, dict): return walk(o.get("text", "")) + "".join(walk(e) for e in o.get("extra", []))
        if isinstance(o, list): return "".join(walk(e) for e in o)
        return ""
    return walk(d) or str(j)[:200]

def eag_handshake(s, user):
    fr = FrameReader(s)
    # [01 02] versions(=[4]) mcversions(=[47]) brand version auth=0 username=""
    hnd = b"\x01\x02" + be16(1) + be16(4) + be16(1) + be16(47)
    hnd += mstr("EaglercraftX") + mstr("1.8 u40") + b"\x00" + mstr(user)
    send_frame(s, hnd)
    log(">>> EAG handshake sent (%d bytes)" % len(hnd))
    while True:
        op, data = fr.read_frame()
        if op != 2:
            log("<<< non-binary frame op=%d data=%s" % (op, data[:60]))
            continue
        pid = data[0]
        if pid == 0x02:
            sel, mc, = struct.unpack(">HH", data[1:5])
            i = 5
            l = data[i]; i += 1; brand = data[i:i+l].decode(); i += l
            l = data[i]; i += 1; ver = data[i:i+l].decode(); i += l
            log("<<< SERVER_VERSION: eagler=%d mc=%d brand=%r ver=%r rest=%s" % (sel, mc, brand, ver, data[i:].hex()))
            return
        elif pid == 0x03:
            log("<<< VERSION MISMATCH:", data.hex())
            raise SystemExit
        elif pid == 0xFF:
            log("<<< SERVER_ERROR:", data[3:].decode("utf-8", "replace"))
            raise SystemExit
        else:
            log("<<< unexpected handshake frame id=0x%02x: %s" % (pid, data[:60].hex()))

def request_login(s, user):
    send_frame(s, b"\x04" + mstr(user) + mstr("") + mstr("") + b"\x00\x00")
    log(">>> REQUEST_LOGIN as", user)
    fr = FrameReader(s)
    while True:
        op, data = fr.read_frame()
        if op != 2:
            log("<<< op=%d data=%s" % (op, data[:80])); continue
        pid = data[0]
        if pid == 0x05:
            log("<<< ALLOW_LOGIN:", data[1:40].hex())
            send_frame(s, b"\x08")
            log(">>> FINISH_LOGIN sent")
            return fr
        elif pid == 0x06:
            msglen = struct.unpack(">H", data[1:3])[0]
            log("<<< DENY_LOGIN:", data[3:3+msglen].decode("utf-8", "replace"))
            raise SystemExit
        elif pid == 0xFF:
            msglen = struct.unpack(">H", data[1:3])[0]
            log("<<< SERVER_ERROR:", data[3:3+msglen].decode("utf-8", "replace"))
            raise SystemExit
        else:
            log("<<< frame id=0x%02x: %s" % (pid, data[:60].hex()))

def heartbeat(s, fr):
    while True:
        time.sleep(1.0)
        p = POS["v"]
        if p:
            x, y, z, yaw, pitch = p
            try:
                if MODE == "A":
                    send_frame(s, b"\x06" + struct.pack(">dddff", x, y, z, yaw, pitch) + b"\x01")
                else:
                    pkt = b"\x06" + struct.pack(">dddff", x, y, z, yaw, pitch) + b"\x01"
                    send_frame(s, vs(len(pkt)) + pkt)
            except Exception:
                return

def main():
    user = "FoB"
    if len(sys.argv) > 2: user = sys.argv[2]
    joinmsg = sys.argv[1] if len(sys.argv) > 1 else "hey danil, FoB is online"
    if len(sys.argv) > 3: global MODE; MODE = sys.argv[3]
    log("=== eag boot %s user=%s mode=%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), user, MODE))
    fr = None
    for attempt in range(4):
        try:
            s = ws_connect()
            eag_handshake(s, user)
            fr = request_login(s, user)
            break
        except EOFError as e:
            log("attempt %d EOF: %r, retrying" % (attempt, e))
            try: s.close()
            except Exception: pass
            time.sleep(2)
    if fr is None:
        log("handshake failed after retries"); return
    log(">>> awaiting play state (server drives the vanilla login)")
    comp = -1
    joined = False
    hb = False
    sent_chat = False
    while True:
        try:
            op, data = fr.read_frame(timeout=30)
        except (EOFError, socket.timeout, OSError) as e:
            log("DISCONNECTED:", repr(e)); break
        if op == 9:
            send_frame(s, b"", ) if False else None
            mask = os.urandom(4)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            n = len(data)
            hdr = bytes([0x8A, 0x80 | n]) if n < 126 else bytes([0x8A, 0x80 | 126]) + be16(n)
            s.sendall(hdr + mask + masked)
            continue
        if op == 8:
            log("WS CLOSE:", data.hex()); break
        if op != 2:
            log("ws op=%d %s" % (op, data[:60])); continue
        if MODE == "A":
            raw = data
        else:
            raw = data
        # mode A: frame IS one packet (no length prefix). mode B: varint stream — accumulate
        if MODE == "B":
            # de-frame: packets are varint-length framed inside the byte stream; we accumulate
            # simplistic: assume one packet per frame here too but with prefix
            try:
                ln, j = rvs(data, 0)
                if j + ln <= len(data):
                    raw = data[j:j+ln]
                else:
                    log("mode B partial packet, logging id only"); continue
            except Exception:
                log("mode B unparsable %s" % data[:40].hex()); continue
        if comp >= 0:
            ulen, j = rvs(raw, 0)
            body = zlib.decompress(raw[j:]) if ulen else raw[j:]
        else:
            body = raw
        if not body:
            log("empty packet frame"); continue
        pid = body[0]
        p = body[1:]
        log("PKT 0x%02x len=%d %s" % (pid, len(body), p[:32].hex()))
        if pid == 0x03:
            thr, j = rvs(p, 0)
            comp = thr
            log("SET COMPRESSION", thr)
        elif pid == 0x01:
            if not joined:
                eid, gm, dim, diff, maxp = struct.unpack(">iBiBB", p[:11])
                log("JOINED GAME eid=%d gamemode=%d dim=%d" % (eid, gm, dim))
                joined = True
                if not hb:
                    threading.Thread(target=heartbeat, args=(s, fr), daemon=True).start()
                    hb = True
                try:
                    if MODE == "A":
                        send_frame(s, b"\x15" + vs("en_US") + b"\x08\x00\x01\x7f")
                        send_frame(s, b"\x3f" + vs("MC|Brand") + vs("vanilla"))
                    else:
                        for pkt in (b"\x15" + vs("en_US") + b"\x08\x00\x01\x7f",
                                    b"\x3f" + vs("MC|Brand") + vs("vanilla")):
                            send_frame(s, vs(len(pkt)) + pkt)
                except Exception as e:
                    log("post-join packets failed:", repr(e))
        elif pid == 0x00:
            aid, j = rvs(p, 0)
            if MODE == "A": send_frame(s, b"\x00" + varint(aid))
            else:
                pkt = b"\x00" + varint(aid)
                send_frame(s, vs(len(pkt)) + pkt)
        elif pid == 0x08:
            x, y, z = struct.unpack(">ddd", p[:24])
            yaw, pitch = struct.unpack(">ff", p[24:32])
            POS["v"] = (x, y, z, yaw, pitch)
            resp = b"\x06" + struct.pack(">dddff", x, y, z, yaw, pitch) + b"\x01"
            if MODE == "A": send_frame(s, resp)
            else: send_frame(s, vs(len(resp)) + resp)
            log("POSITION %.1f %.1f %.1f" % (x, y, z))
            if not sent_chat:
                sent_chat = True
                def later():
                    time.sleep(2.5)
                    try:
                        pkt = b"\x01" + vs(joinmsg)
                        if MODE == "A": send_frame(s, pkt)
                        else: send_frame(s, vs(len(pkt)) + pkt)
                        log("CHAT SENT")
                    except Exception as e:
                        log("chat failed:", repr(e))
                threading.Thread(target=later, daemon=True).start()
        elif pid == 0x02:
            txt, j = rstr(p, 0)
            log("CHAT:", parse_text(txt))
        elif pid == 0x40 or (pid == 0x23):
            try:
                ln2, j2 = rvs(p, 0)
                kicktxt = p[j2:j2+ln2].decode("utf-8", "replace") if j2+ln2 <= len(p) else p.decode("utf-8", "replace")
            except Exception:
                kicktxt = p.decode("utf-8", "replace")
            log("KICKED_FULL:", kicktxt)
            log("KICKED:", parse_text(kicktxt))
            break
        elif pid == 0x09:
            log("AUTH-REQ packet 0x09 payload:", p.hex() or "(empty)")
        elif pid == 0x33:
            pass
        else:
            pass

if __name__ == "__main__":
    main()
