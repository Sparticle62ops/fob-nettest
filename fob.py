#!/usr/bin/env python3
"""FoB: native headless Minecraft 1.8 (protocol 47) client for CarrotCraft.

Passes the Sonar antibot verification: gravity fall onto the hidden platform,
transaction/held-item/animation echoes, then the boat + minecart vehicle checks.
"""
import socket, struct, zlib, json, sys, time, threading, os

HOST, PORT = "java.carrot-craft.org", 25565
NAME = os.environ.get("FOB_NAME", "FoB")
_FOB_DIR = os.environ.get("FOB_DIR", "/workspace/fob")
LOG = open(_FOB_DIR + "/bot.log", "a", buffering=1)
SAY = _FOB_DIR + "/say.txt"
CHATLOG = _FOB_DIR + "/chat.log"
STATUS = _FOB_DIR + "/status.json"

def save_status(**kw):
    st = {"user": NAME, "route": "java", "ts": time.time(), "state": "offline", "reason": ""}
    st.update(kw)
    try: json.dump(st, open(STATUS, "w"))
    except Exception: pass

POS = {"v": None}
PASS_N = [0]
RERUN = {"v": False}
HB_N = [0]
GRAV = {"air_y": None, "fall_y": None, "delta": 0.0, "active": False, "landed": False,
        "platform_y": None, "block_h": None, "block_id": None, "yaw": 0.0, "pitch": 0.0,
        "stage": "idle"}  # idle air fall protocol boat boat_wait boat_air minecart minecart_wait air2 done
VEH = {"pending": None}

# Sonar BlockType heights for legacy (<=1.12.2) block ids
BLOCK_H = {139: 1.5, 151: 0.375, 116: 0.75, 120: 0.8125, 44: 0.5, 167: 0.1875, 171: 0.0625}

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
        self.seen = set()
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

def send_posrot(c, x, y, z, yaw, pitch, on_ground):
    c.send(b"\x06" + struct.pack(">dddff", x, y, z, yaw, pitch) + (b"\x01" if on_ground else b"\x00"))

def fall_loop(c):
    # exact vanilla gravity (double math, 0.98f = 0.980000019073486328125) until the platform top
    delta = 0.0
    y = GRAV["fall_y"]
    for _ in range(60):  # wait for the platform block packet, max ~3s
        if GRAV["platform_y"] is not None: break
        time.sleep(0.05)
    if GRAV["platform_y"] is None:
        log("GRAV: no platform packet; falling blind until transaction")
    time.sleep(0.05)
    ticks = 0
    while not GRAV["landed"] and ticks < 400:
        ticks += 1
        time.sleep(0.05)
        if GRAV["platform_y"] is not None:
            top = GRAV["platform_y"] + GRAV["block_h"]
        delta = (delta - 0.08) * 0.980000019073486328125
        ny = y + delta
        if GRAV["platform_y"] is not None and ny <= top:
            send_posrot(c, 8.0, top, 8.0, GRAV["yaw"], GRAV["pitch"], True)
            GRAV["landed"] = True
            GRAV["stage"] = "protocol"
            log("GRAV LANDED y=%.6f (platform %s h %s) delta=%.9f ticks=%d" % (top, GRAV["platform_y"], GRAV["block_h"], delta, ticks))
            return
        send_posrot(c, 8.0, ny, 8.0, GRAV["yaw"], GRAV["pitch"], False)
        y = ny
        if ticks % 10 == 0:
            log("GRAV falling tick %d y=%.3f delta=%.6f top=%s" % (ticks, y, delta, top))

def vehicle_loop(c):
    # riding: look packet then steer packet every tick until the server removes the vehicle
    yaw = GRAV["yaw"]
    while GRAV["stage"] in ("boat", "minecart"):
        time.sleep(0.05)
        try:
            yaw = (yaw + 4.0) % 360.0
            GRAV["yaw"] = yaw
            c.send(b"\x05" + struct.pack(">ff", yaw, GRAV["pitch"]) + b"\x00")   # Player Look
            c.send(b"\x0c" + struct.pack(">ff", 0.0, 0.0) + b"\x00")             # Steer Vehicle
        except Exception:
            return

def after_vehicle_keepalive(c):
    # keepalive for the next state arrived: send one airborne posrot to advance
    st = GRAV["stage"]
    if st == "boat_wait":
        GRAV["stage"] = "boat_air"
        send_posrot(c, 8.0, GRAV["air_y"], 8.0, GRAV["yaw"], GRAV["pitch"], False)
        log("VEH: sent air posrot after boat (y=%.1f)" % GRAV["air_y"])
    elif st == "minecart_wait":
        GRAV["stage"] = "air2"
        send_posrot(c, 8.0, GRAV["air_y"], 8.0, GRAV["yaw"], GRAV["pitch"], False)
        log("VEH: sent air posrot after minecart (y=%.1f)" % GRAV["air_y"])

def parse_blocks(body):
    # 1.8 multi block change: chunkX i32, chunkZ i32, varint count,
    # records of [x<<4|z][y][varint of blockId<<4]
    try:
        cx, cz = struct.unpack(">ii", body[:8])
        i = 8
        n = 0
        for k in range(5):
            v = body[i]; i += 1
            n |= (v & 0x7F) << (7*k)
            if not v & 0x80: break
        ys, ids, xzs = [], [], []
        j = i
        for r in range(n):
            b0, b1 = body[j], body[j+1]
            j += 2
            sv = 0
            for k in range(3):
                v = body[j]; j += 1
                sv |= (v & 0x7F) << (7*k)
                if not v & 0x80: break
            ys.append(b1); xzs.append(b0); ids.append(sv >> 4)
        def mode(lst):
            return max(set(lst), key=lst.count)
        my, mid = mode(ys), mode(ids)
        log("BLOCKS: cx=%d cz=%d n=%d modeY=%d modeId=%d xzSet=%s rec1=%s" % (
            cx, cz, n, my, mid, sorted(set(xzs))[:6], body[i:i+8].hex()))
        bid = mid
        h = BLOCK_H.get(bid)
        if h is None:
            log("BLOCKS: unknown block id %d; assuming full block" % bid)
            h = 1.0
        GRAV["platform_y"] = my
        GRAV["block_h"] = h
        GRAV["block_id"] = bid
        log("BLOCKS: platform_y=%d block_id=%d height=%.4f" % (my, bid, h))
    except Exception as e:
        log("BLOCKS parse failed:", repr(e), body[:60].hex())

def heartbeat(c):
    _n = 0
    _t = time.time()
    while True:
        time.sleep(0.05)
        now = time.time()
        if now - _t < 1.0:
            if not GRAV["active"] or GRAV["stage"] == "done":
                try:
                    c.send(b"\x03\x01")  # Player packet, onGround=true, every tick
                except Exception:
                    return
            continue
        _t = now
        _n += 1
        if _n % 10 == 0:
            log("alive t+%ds stage=%s" % (_n, GRAV["stage"]))
        try:
            if not GRAV["active"] and os.path.exists(SAY):
                msg = open(SAY).read().strip()
                os.remove(SAY)
                if msg:
                    c.send(b"\x01" + mstr(msg[:256]))
                    open(CHATLOG, "a").write("[%s] FoB: %s\n" % (time.strftime("%H:%M:%S"), msg[:256]))
        except Exception:
            pass

def reset_verify():
    GRAV.update({"air_y": None, "fall_y": None, "delta": 0.0, "active": False, "landed": False,
                 "platform_y": None, "block_h": None, "block_id": None, "yaw": 0.0, "pitch": 0.0,
                 "stage": "idle"})
    VEH["pending"] = None

def main():
    reset_verify()
    log("=== FoB boot (pass %d)" % PASS_N[0], time.strftime("%Y-%m-%d %H:%M:%S"))
    save_status(state="connecting", reason="")
    _px = os.environ.get("FOB_PROXY", "")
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
    msg_sent = False
    while True:
        try:
            p = c.recv()
        except (EOFError, socket.timeout, OSError) as e:
            log("DISCONNECTED:", repr(e))
            save_status(state="offline", reason=str(e)[:120])
            break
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
            if pid not in c.seen:
                c.seen.add(pid)
                log("PKT first 0x%02x len %d" % (pid, len(body)))
            if pid == 0x01 and not joined:
                eid, gm, dim, diff, maxp = struct.unpack(">iBiBB", body[:11])
                log("JOINED GAME: eid", eid, "gamemode", gm, "dim", dim)
                try:
                    c.send(b"\x15" + mstr("en_US") + b"\x08\x00\x01\x7f")   # Client Settings
                    c.send(b"\x17" + mstr("MC|Brand") + mstr("vanilla"))    # Plugin Message
                except Exception as e:
                    log("post-join packets failed", repr(e))
                save_status(state="verifying" if PASS_N[0] == 1 else "online", reason="sonar gravity check" if PASS_N[0] == 1 else "")
                joined = True
                HB_N[0] += 1
                threading.Thread(target=heartbeat, args=(c,), name="hb-%d" % HB_N[0], daemon=True).start()
            elif pid == 0x00:
                aid, i = 0, 0
                for k in range(5):
                    v = body[i]; i += 1
                    aid |= (v & 0x7F) << (7*k)
                    if not v & 0x80: break
                c.send(b"\x00" + varint(aid))
                if GRAV["stage"] in ("boat_wait", "minecart_wait"):
                    after_vehicle_keepalive(c)
            elif pid == 0x08:
                x, y, z = struct.unpack(">ddd", body[:24])
                yaw, pitch = struct.unpack(">ff", body[24:32])
                flags = body[32]
                st = GRAV["stage"]
                sonar_air = flags == 0 and x == 8 and z == 8 and y >= 3000 and st != "done"
                if st == "done" or (not GRAV["active"] and not sonar_air):
                    # normal teleport: respond with the resolved absolute position
                    lx, ly, lz, lyaw, lpitch = POS["v"] or (0.0, 0.0, 0.0, 0.0, 0.0)
                    rx = x if not flags & 1 else lx + x
                    ry = y if not flags & 2 else ly + y
                    rz = z if not flags & 4 else lz + z
                    POS["v"] = (rx, ry, rz, yaw, pitch)
                    send_posrot(c, rx, ry, rz, yaw, pitch, False)
                    log("POSITION", round(rx, 1), round(ry, 1), round(rz, 1), "flags", flags)
                    if not msg_sent:
                        msg_sent = True
                        def later():
                            time.sleep(2.5)
                            try:
                                _jm = os.environ.get("FOB_JOIN_MSG")
                                if _jm is None:
                                    _jm = sys.argv[1] if len(sys.argv) > 1 else "hey, FoB is online"
                                if _jm:
                                    c.send(b"\x01" + mstr(_jm))
                                log("SENT CHAT")
                            except Exception as e:
                                log("chat send failed:", repr(e))
                        threading.Thread(target=later, daemon=True).start()
                elif sonar_air and st == "idle":
                    # Sonar air teleport (IN_AIR_Y = 3000..3500)
                    GRAV["active"] = True
                    GRAV["air_y"] = y
                    GRAV["yaw"], GRAV["pitch"] = yaw, pitch
                    GRAV["stage"] = "air"
                    send_posrot(c, 8.0, y, 8.0, yaw, pitch, False)
                    log("SONAR AIR teleport y=%.2f -> confirmed" % y)
                elif GRAV["air_y"] is not None and flags & 2 and x == 8 and z == 8:
                    # Sonar fall teleport (y is relative offset)
                    dy = y
                    fy = GRAV["air_y"] + dy
                    GRAV["fall_y"] = fy
                    GRAV["stage"] = "fall"
                    send_posrot(c, 8.0, fy, 8.0, GRAV["yaw"], GRAV["pitch"], False)
                    log("SONAR FALL teleport dy=%.2f -> y=%.2f confirmed, starting gravity" % (dy, fy))
                    threading.Thread(target=fall_loop, args=(c,), daemon=True).start()
                else:
                    lx, ly, lz, lyaw, lpitch = POS["v"] or (0.0, 0.0, 0.0, 0.0, 0.0)
                    rx = x if not flags & 1 else lx + x
                    ry = y if not flags & 2 else ly + y
                    rz = z if not flags & 4 else lz + z
                    POS["v"] = (rx, ry, rz, yaw, pitch)
                    send_posrot(c, rx, ry, rz, yaw, pitch, False)
                    if st in ("air2", "boat_air", "protocol") or PASS_N[0] > 1:
                        GRAV["stage"] = "done"
                        GRAV["active"] = False
                        save_status(state="online", reason="")
                        if PASS_N[0] > 1:
                            log("REAL JOIN OK - FoB is in the game")
                    log("POSITION(verif) %.1f %.1f %.1f flags=%d stage=%s" % (rx, ry, rz, flags, st))
            elif pid == 0x22 and GRAV["active"]:
                parse_blocks(body)
            elif pid == 0x32 and GRAV["active"]:
                wid = body[0]
                txn = struct.unpack(">h", body[1:3])[0]
                c.send(b"\x0f" + bytes([wid]) + struct.pack(">h", txn) + b"\x01")
                log("PROTO: transaction echoed id=%d" % txn)
                if GRAV["stage"] == "fall" and GRAV["platform_y"] is None:
                    GRAV["landed"] = True
                    GRAV["stage"] = "protocol"
            elif pid == 0x09 and GRAV["active"]:
                slot = body[0]
                log("PROTO: held item change slot=%d" % slot)
                if 0 <= slot <= 8:
                    c.send(b"\x09" + struct.pack(">h", slot))
            elif pid == 0x0B and GRAV["active"]:
                log("PROTO: arm swing request -> echoing animation")
                c.send(b"\x0a")  # 1.8 Animation: empty payload
            elif pid == 0x0E and GRAV["active"]:
                eid, i = 0, 0
                for k in range(5):
                    v = body[i]; i += 1
                    eid |= (v & 0x7F) << (7*k)
                    if not v & 0x80: break
                etype = body[i]
                VEH["pending"] = etype
                log("VEH: spawn object eid=%d type=%d" % (eid, etype))
            elif pid == 0x1B and GRAV["active"]:
                # 1.8 Set Passengers rides in as Attach Entity: entityId i32, vehicleId i32
                veh = struct.unpack(">i", body[4:8])[0] if len(body) >= 8 else 0
                if veh != 0 and VEH["pending"] == 1:
                    GRAV["stage"] = "boat"
                    log("VEH: boarded boat (vehicle=%d), starting steer loop" % veh)
                    threading.Thread(target=vehicle_loop, args=(c,), daemon=True).start()
                elif veh != 0 and VEH["pending"] == 10:
                    GRAV["stage"] = "minecart"
                    log("VEH: boarded minecart (vehicle=%d), starting steer loop" % veh)
                    threading.Thread(target=vehicle_loop, args=(c,), daemon=True).start()
                else:
                    log("VEH: passengers set veh=%d pending=%s" % (veh, VEH["pending"]))
            elif pid == 0x13 and GRAV["active"]:
                if GRAV["stage"] == "boat":
                    GRAV["stage"] = "boat_wait"
                elif GRAV["stage"] == "minecart":
                    GRAV["stage"] = "minecart_wait"
                log("VEH: entities removed, stage=%s (keepalive next)" % GRAV["stage"])
            elif pid == 0x2D and GRAV["active"]:
                log("SKILL: tab-complete-ish 0x2D ignored")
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
                if "successfully passed" in kick.lower() and PASS_N[0] < 3:
                    save_status(state="verified", reason=kick[:150])
                    RERUN["v"] = True
                    PASS_N[0] += 1
                else:
                    save_status(state="kicked", reason=kick[:200])
                break

if __name__ == "__main__":
    while True:
        RERUN["v"] = False
        if PASS_N[0] == 0:
            PASS_N[0] = 1
        main()
        if not RERUN["v"] or PASS_N[0] >= 3:
            break
        time.sleep(1.5)
        log("VERIFIED: reconnecting for the real join")
