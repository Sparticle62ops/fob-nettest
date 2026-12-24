#!/usr/bin/env python3
"""FoB: native headless Minecraft 1.8 (protocol 47) client for CarrotCraft."""
import socket, struct, zlib, json, sys, time, threading, os


def _socks5_connect(ph, pp, host, port, timeout=15):
    sock = socket.create_connection((ph, pp), timeout=timeout)
    sock.settimeout(timeout)
    sock.sendall(b"\x05\x01\x00")
    r = sock.recv(2)
    if r[:1] != b"\x05" or r[1:2] != b"\x00":
        raise OSError("socks5 greeting failed: %r" % r)
    a = host.encode()
    sock.sendall(b"\x05\x01\x00\x03" + bytes([len(a)]) + a + struct.pack(">H", port))
    r = sock.recv(4)
    if len(r) < 4 or r[1:2] != b"\x00":
        raise OSError("socks5 connect refused: %r" % r)
    atyp = r[3:4]
    if atyp == b"\x01": sock.recv(4 + 2)
    elif atyp == b"\x03":
        ln = sock.recv(1)[0]; sock.recv(ln + 2)
    elif atyp == b"\x04": sock.recv(16 + 2)
    sock.settimeout(30)
    return sock

HOST, PORT = "java.carrot-craft.org", 25565
NAME = __import__("os").environ.get("FOB_NAME", "FoB")
_FOB_DIR = __import__("os").environ.get("FOB_DIR", "/workspace/fob")
LOG = open(_FOB_DIR + "/bot.log", "a", buffering=1)
SAY = _FOB_DIR + "/say.txt"
CHATLOG = _FOB_DIR + "/chat.log"
STATUS = _FOB_DIR + "/status.json"
def save_status(**kw):
    st = {"user": "FoB", "route": "java", "ts": time.time(), "state": "offline", "reason": ""}
    st.update(kw)
    try: json.dump(st, open(STATUS, "w"))
    except Exception: pass
POS = {"v": None}
FALL = {"v": None}
def log(*a):
    LOG.write(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a) + "\n")

def varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n: out += bytes([b | 0x80])
        else: return out + bytes([b])

def mstr(s):
    b = s.encode("utf-8")
    return varint(len(b)) + b

def rstr(b, i):
    l, i2 = 0, i
    for k in range(5):
        v = b[i2]; i2 += 1
        l |= (v & 0x7F) << (7*k)
        if not v & 0x80: break
    return b[i2:i2+l].decode("utf-8", "replace"), i2+l

class Conn:
    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.comp_threshold = -1
        self.state = 2
    def send(self, data):
        if self.comp_threshold >= 0:
            if len(data) >= self.comp_threshold:
                body = varint(len(data)) + zlib.compress(data)
            else:
                body = varint(0) + data
            self.sock.sendall(varint(len(body)) + body)
        else:
            self.sock.sendall(varint(len(data)) + data)
    def _recv(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk: raise EOFError("server closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out
    def rvint(self):
        n = 0
        for i in range(5):
            v = self._recv(1)[0]
            n |= (v & 0x7F) << (7*i)
            if not v & 0x80: return n
        raise ValueError("varint too long")
    def recv(self):
        ln = self.rvint()
        data = self._recv(ln)
        if self.comp_threshold >= 0:
            n, i = 0, 0
            for k in range(5):
                v = data[i]; i += 1
                n |= (v & 0x7F) << (7*k)
                if not v & 0x80: break
            data = data[i:]
            if n: data = zlib.decompress(data)
        return data

def parse_text(j):
    try:
        d = json.loads(j)
    except Exception:
        return j[:300]
    def walk(o):
        if isinstance(o, str): return o
        if isinstance(o, dict):
            return walk(o.get("text", "")) + "".join(walk(e) for e in o.get("extra", []))
        if isinstance(o, list): return "".join(walk(e) for e in o)
        return ""
    return walk(d) or j[:200]

def heartbeat(c):
    """Real-client cadence: a vanilla 1.8 client sends Player(onGround) every tick (20/s)
    from the moment it joins; the 1s tasks (say-file chat, periodic position) ride along."""
    _n = 0
    _t = time.time()
    while True:
        time.sleep(0.05)
        f = FALL["v"]
        try:
            if f:
                # falling: real gravity, onGround=false, position update every tick
                f[1] = (f[1] - 0.08) * 0.98
                f[0] += f[1]
                p0 = POS["v"]
                if p0:
                    c.send(b"\x04" + struct.pack(">dddff", p0[0], f[0], p0[2], p0[3], p0[4]) + b"\x00")
                else:
                    c.send(b"\x03\x00")
            else:
                c.send(b"\x03\x01")  # 0x03 Player, onGround=true, every tick
        except Exception:
            return
        now = time.time()
        if now - _t < 1.0:
            continue
        _t = now
        _n += 1
        if _n % 10 == 0:
            log("alive t+%ds" % _n)
        try:
            if os.path.exists(SAY):
                msg = open(SAY).read().strip()
                os.remove(SAY)
                if msg:
                    c.send(b"\x01" + mstr(msg[:256]))
                    open(CHATLOG, "a").write("[%s] FoB: %s\n" % (time.strftime("%H:%M:%S"), msg[:256]))
        except Exception:
            pass
def main():
    log("=== FoB boot", time.strftime("%Y-%m-%d %H:%M:%S"))
    save_status(state="connecting", reason="")
    import os as _os
    _px = _os.environ.get("FOB_PROXY", "")
    if _px:
        _ph, _pp = _px.rsplit(":", 1)
        sock = _socks5_connect(_ph, int(_pp), HOST, PORT, timeout=15)
    else:
        sock = socket.create_connection((HOST, PORT), timeout=15)
    sock.settimeout(30)
    c = Conn(sock)
    hs = b"\x00" + varint(47) + mstr(HOST) + struct.pack(">H", PORT) + varint(2)
    c.send(hs)
    c.send(b"\x00" + mstr(NAME))
    joined = False
    hb = False
    msg_sent = False
    while True:
        try:
            p = c.recv()
        except (EOFError, socket.timeout, OSError) as e:
            log("DISCONNECTED:", repr(e)); save_status(state="offline", reason=str(e)[:120]); break
        if not p: continue
        pid, body = p[0], p[1:]
        if c.state == 2:
            if pid == 0x03:
                thr, i = 0, 0
                for k in range(5):
                    v = body[i]; i += 1
                    thr |= (v & 0x7F) << (7*k)
                    if not v & 0x80: break
                c.comp_threshold = thr
                log("compression on, threshold", thr)
            elif pid == 0x01:
                log("ENCRYPTION REQUEST: online-mode, offline login refused")
                break
            elif pid == 0x02:
                uuid, i = rstr(body, 0)
                name, i = rstr(body, i)
                c.state = 3
                log("LOGGED IN as", name, "uuid", uuid)
            elif pid == 0x00:
                log("LOGIN REJECTED:", parse_text(body[1:].decode("utf-8", "replace")))
                break
        else:
            _seen = getattr(c, "seen", None)
            if _seen is None:
                _seen = c.seen = set()
            if pid not in _seen:
                _seen.add(pid)
                log("PKT first 0x%02x len %d" % (pid, len(body)))
            if pid == 0x01 and not joined:
                eid, gm, dim, diff, maxp = struct.unpack(">iBiBB", body[:11])
                log("JOINED GAME: eid", eid, "gamemode", gm, "dim", dim)
                try:
                    # 1.8 Client Settings (0x15): locale, view, chat, colors, skin parts
                    c.send(b"\x15" + mstr("en_US") + b"\x08\x00\x01\x7f")
                    # 1.8 serverbound Custom Payload (0x17): MC|Brand
                    c.send(b"\x17" + mstr("MC|Brand") + mstr("vanilla"))
                except Exception as e:
                    log("post-join packets failed", repr(e))
                save_status(state="online", reason="")
                joined = True
                if not hb:
                    threading.Thread(target=heartbeat, args=(c,), daemon=True).start()
                    hb = True
            elif pid == 0x00:
                # 1.8 keepalive id is a VARINT (observed 5-byte id), echo it as varint
                aid, i = 0, 0
                for k in range(5):
                    v = body[i]; i += 1
                    aid |= (v & 0x7F) << (7*k)
                    if not v & 0x80: break
                c.send(b"\x00" + varint(aid))
            elif pid == 0x08:
                x, y, z = struct.unpack(">ddd", body[:24])
                yaw, pitch = struct.unpack(">ff", body[24:32])
                flags = body[32]
                POS["v"] = (x, y, z, yaw, pitch)
                FALL["v"] = [y, 0.0]
                # respond to teleport: 0x05 Player Position And Look
                c.send(b"\x05" + struct.pack(">dddff", x, y, z, yaw, pitch) + b"\x01")
                log("POSITION", round(x,1), round(y,1), round(z,1))
                if not msg_sent:
                    msg_sent = True
                    def later():
                        time.sleep(2.5)
                        try:
                            _jm = _os.environ.get("FOB_JOIN_MSG")
                            if _jm is None:
                                _jm = sys.argv[1] if len(sys.argv) > 1 else "hey, FoB is online"
                            if _jm:
                                c.send(b"\x01" + mstr(_jm))
                            log("SENT CHAT")
                        except Exception as e:
                            log("chat send failed:", repr(e))
                    threading.Thread(target=later, daemon=True).start()
            elif pid == 0x02:
                txt, i = rstr(body, 0)
                log("CHAT:", parse_text(txt))
            elif pid == 0x3F:
                ch, i = rstr(body, 0)
                log("SRV PLUGIN MSG:", ch, body[i:i+60].hex())
            elif pid == 0x23:
                kick = parse_text(body[1:].decode("utf-8", "replace"))
                log("KICKED:", kick)
                save_status(state="kicked", reason=kick[:200])
                break
            elif pid == 0x40:
                ktxt, _ki = rstr(body, 0)
                kick = parse_text(ktxt)
                log("KICKED (play, 0x40):", kick)
                save_status(state="kicked", reason=kick[:200])
                break
            elif pid == 0x40 or True:
                pass

            elif pid == 0x33:
                pass  # chunk data: absorb silently
            else:
                pass

if __name__ == "__main__":
    main()
