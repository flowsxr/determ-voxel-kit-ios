#!/usr/bin/env python3
"""Runs on the kit inside a container made from the vendor image (the only place the Orbbec SDK exists).

    python3 dv_capture.py <recordings dir> <control port>

Opens the Femto Bolt, records to disk on request, and feeds the agent on the host over 127.0.0.1:<port>.
Camera set-up follows KIT_STREAMER in voxel_viewer.py so recordings match what the Mac tool saves:
depth 640x576 on every frame (30 a second), a 3840x2160 JPEG still on every 3rd frame, IMU at 200 Hz.

In (text lines):  start <name> | stop | quit | exposure auto|<milliseconds>
Out (records: 1 kind byte, uint32 length, payload):
  H  calibration as JSON (the same content as calib.json)
  J  a colour still, about 5 a second, for the preview
  Z  depth for the phone's 3D view with each J: width, height (uint16) then uint16 millimetres, 320x288
  D  a depth picture for the preview with each J: 160x144 raw RGB, near is warm and far is cool, black = no reading
  M  IMU samples, "<BQfff" each: sensor (4 accel, 5 gyro), time, x, y, z
  P  JSON {"rec": name or null, "frames": n, "bytes": n}, every second and on every change
  E  an error message
"""
import ctypes as C, collections, json, os, select, socket, struct, sys, time, zlib
import numpy as np

REC_ROOT, PORT = sys.argv[1], int(sys.argv[2])
MAX_SECONDS = 300            # safety net if the agent dies mid-recording; the agent stops at the same limit
IDLE_EXIT_S = 60             # nobody connected and not recording: give the camera back
DEPTH_WH, COLOR_WH = (640, 576), (3840, 2160)

ob = C.CDLL("libOrbbecSDK.so.2.9.3")
P = C.c_void_p; EP = C.POINTER(P)
class V3(C.Structure): _fields_ = [("x", C.c_float), ("y", C.c_float), ("z", C.c_float)]
class Ext(C.Structure): _fields_ = [("rot", C.c_float * 9), ("trans", C.c_float * 3)]
class Intr(C.Structure): _fields_ = [("fx", C.c_float), ("fy", C.c_float), ("cx", C.c_float), ("cy", C.c_float),
                                     ("w", C.c_int16), ("h", C.c_int16)]
class Dist(C.Structure): _fields_ = [(k, C.c_float) for k in ("k1", "k2", "k3", "k4", "k5", "k6", "p1", "p2")] + [("model", C.c_int)]
def fn(name, res, *args):
    f = getattr(ob, name); f.restype = res; f.argtypes = list(args); return f
errmsg = fn("ob_error_get_message", C.c_char_p, P)
def call(name, res, argt, *a):
    e = P(); r = fn(name, res, *argt, EP)(*a, C.byref(e))
    if e.value: raise RuntimeError(name + ": " + errmsg(e).decode(errors="replace"))
    return r
def die(msg):
    print("E " + msg, flush=True); sys.exit(1)

try:
    ctx = call("ob_create_context", P, [])
    lst = call("ob_query_device_list", P, [P], ctx)
    if not call("ob_device_list_get_count", C.c_uint32, [P], lst):
        die("no camera found")
    dev = call("ob_device_list_get_device", P, [P, C.c_uint32], lst, 0)
    pipe = call("ob_create_pipeline_with_device", P, [P], dev)
except RuntimeError as e:
    die(str(e))

# IMU: accelerometer (sensor 4) and gyroscope (sensor 5) at 200 Hz
imu = collections.deque(maxlen=4000)
CB = C.CFUNCTYPE(None, P, P)
ts_us = fn("ob_frame_get_timestamp_us", C.c_uint64, P, EP)
delf = fn("ob_delete_frame", None, P, EP)
val = {4: fn("ob_accel_frame_get_value", V3, P, EP), 5: fn("ob_gyro_frame_get_value", V3, P, EP)}
def mk(kind):
    def cb(frame, _):
        e = P(); v = val[kind](frame, C.byref(e)); t = ts_us(frame, C.byref(e))
        imu.append(struct.pack("<BQfff", kind, t, v.x, v.y, v.z)); delf(frame, C.byref(e))
    return CB(cb)
keep = []; accel_profile = None
for kind, rate_fn in ((4, "ob_accel_stream_profile_get_sample_rate"), (5, "ob_gyro_stream_profile_get_sample_rate")):
    s = call("ob_device_get_sensor", P, [P, C.c_int], dev, kind)
    pl = call("ob_sensor_get_stream_profile_list", P, [P], s)
    profs = [call("ob_stream_profile_list_get_profile", P, [P, C.c_int], pl, i) for i in range(call("ob_stream_profile_list_get_count", C.c_uint32, [P], pl))]
    rates = [call(rate_fn, C.c_int, [P], p) for p in profs]
    pick = profs[rates.index(8) if 8 in rates else 0]          # 8 = 200 Hz
    if kind == 4: accel_profile = pick
    cb = mk(kind); keep.append((s, cb))
    call("ob_sensor_start", None, [P, P, CB, P], s, pick, cb, None)

# calibration, read from this camera (no constants: every unit differs)
def video_profile(sensor, wh):
    pl = call("ob_pipeline_get_stream_profile_list", P, [P, C.c_int], pipe, sensor)
    for i in range(call("ob_stream_profile_list_get_count", C.c_uint32, [P], pl)):
        p = call("ob_stream_profile_list_get_profile", P, [P, C.c_int], pl, i)
        if (call("ob_video_stream_profile_get_width", C.c_uint32, [P], p), call("ob_video_stream_profile_get_height", C.c_uint32, [P], p)) == wh:
            return p
    die("camera has no %dx%d mode on sensor %d" % (wh[0], wh[1], sensor))
def lens(p, wh):
    i = call("ob_video_stream_profile_get_intrinsic", Intr, [P], p)
    d = call("ob_video_stream_profile_get_distortion", Dist, [P], p)
    return {"w": wh[0], "h": wh[1], "K": [[i.fx, 0, i.cx], [0, i.fy, i.cy], [0, 0, 1]],
            "dist_opencv_k1k2p1p2k3k4k5k6": [d.k1, d.k2, d.p1, d.p2, d.k3, d.k4, d.k5, d.k6]}
rows = lambda r: [list(r[0:3]), list(r[3:6]), list(r[6:9])]
try:
    dp, cp = video_profile(3, DEPTH_WH), video_profile(2, COLOR_WH)
    d2c = call("ob_stream_profile_get_extrinsic_to", Ext, [P, P], dp, cp)
    i2d = call("ob_stream_profile_get_extrinsic_to", Ext, [P, P], accel_profile, dp)
    CALIB = {"color": lens(cp, COLOR_WH), "depth": lens(dp, DEPTH_WH),
             "depth_to_color": {"R": rows(d2c.rot), "T_mm": list(d2c.trans)}, "imu_to_depth": rows(i2d.rot)}
except RuntimeError as e:
    die("calibration: " + str(e))

cfg = call("ob_create_config", P, [])
ev = fn("ob_config_enable_video_stream", None, P, C.c_int, C.c_uint32, C.c_uint32, C.c_uint32, C.c_int, EP)
for args in ((3,) + DEPTH_WH + (30, 8), (2,) + COLOR_WH + (30, 5)):      # format 8 = 16-bit depth, 5 = MJPEG
    e = P(); ev(cfg, *args, C.byref(e))
    if e.value: die(errmsg(e).decode(errors="replace"))
try:
    call("ob_pipeline_start_with_config", None, [P, P], pipe, cfg)
except RuntimeError as e:
    die(str(e))


# depth preview: a colour for every 2 cm from 0.25 m (warm) to 5 m (cool); 0 = no reading = black
_t = np.linspace(0.0, 1.0, 255)[:, None]
_stops = np.array([[255, 60, 40], [255, 200, 40], [60, 220, 120], [40, 150, 255], [60, 40, 160]], float)
_pos = np.linspace(0.0, 1.0, len(_stops))
DEPTH_LUT = np.zeros((256, 3), np.uint8)
DEPTH_LUT[1:] = np.stack([np.interp(_t[:, 0], _pos, _stops[:, c]) for c in range(3)], 1).astype(np.uint8)
def depth_picture(raw):
    """640x576 uint16 millimetres -> 160x144 RGB bytes."""
    mm = np.frombuffer(raw, np.uint16).reshape(DEPTH_WH[1], DEPTH_WH[0])[::4, ::4].astype(np.float32)
    idx = np.where(mm > 0, 1 + np.clip((mm - 250.0) / (5000.0 - 250.0), 0, 1) * 254, 0).astype(np.uint8)
    return DEPTH_LUT[idx].tobytes()


class Recording:
    """Same files as class Recorder in voxel_viewer.py."""
    def __init__(self, name):
        self.name, self.dir = name, os.path.join(REC_ROOT, name)
        os.makedirs(os.path.join(self.dir, "color"))
        with open(os.path.join(self.dir, "calib.json"), "w") as f:
            json.dump(CALIB, f, indent=1)
        self.depth = open(os.path.join(self.dir, "depth.bin"), "wb")
        self.imu = open(os.path.join(self.dir, "imu.bin"), "wb")
        self.idx = open(os.path.join(self.dir, "frames.csv"), "w")
        self.idx.write("index,time_us,depth_offset,depth_bytes,has_color\n")
        self.n = self.bytes = self.off = 0
        self.t0 = time.time()
    def frame(self, ts, jpg, depth_z):
        if jpg:
            with open(os.path.join(self.dir, "color", "%06d.jpg" % self.n), "wb") as f:
                f.write(jpg)
        self.depth.write(depth_z)
        self.idx.write("%d,%d,%d,%d,%d\n" % (self.n, ts, self.off, len(depth_z), 1 if jpg else 0))
        self.off += len(depth_z); self.bytes += len(jpg) + len(depth_z); self.n += 1
    def close(self):
        for f in (self.depth, self.imu, self.idx):
            f.close()


set_bool = fn("ob_device_set_bool_property", None, P, C.c_int, C.c_bool, EP)
set_int = fn("ob_device_set_int_property", None, P, C.c_int, C.c_int32, EP)
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", PORT)); srv.listen(1); srv.setblocking(False)
print("I capture ready on port %d" % PORT, flush=True)
conn = None; inbuf = b""; rec = None; count = 0
idle_since = time.time(); last_preview = last_progress = 0.0

def send(kind, payload):
    global conn, idle_since
    if conn is None: return
    try: conn.sendall(kind + struct.pack("<I", len(payload)) + payload)
    except OSError:
        conn = None; idle_since = time.time()
def progress():
    global last_progress
    last_progress = time.time()
    send(b"P", json.dumps({"rec": rec.name if rec else None, "frames": rec.n if rec else 0, "bytes": rec.bytes if rec else 0}).encode())
def stop():
    global rec
    if rec:
        rec.close(); rec = None
    progress()
def command(line):
    global rec
    word, _, arg = line.strip().partition(" ")
    if word == "start" and rec is None:
        try:
            rec = Recording(arg)
        except OSError as e:
            send(b"E", ("cannot start recording: %s" % e).encode())
        progress()
    elif word == "stop":
        stop()
    elif word == "exposure":
        # the same three camera properties voxel_viewer.py sets: auto-exposure switch, shutter (0.1 ms), gain (0..80)
        e = P()
        if arg == "auto":
            set_bool(dev, 2000, True, C.byref(e))
        else:
            set_bool(dev, 2000, False, C.byref(e))
            set_int(dev, 2001, int(round(float(arg) * 10)), C.byref(e))
            set_int(dev, 2002, 40, C.byref(e))
        if e.value: send(b"E", ("exposure: " + errmsg(e).decode(errors="replace")).encode())
    elif word == "quit":
        stop(); print("I capture exiting (quit)", flush=True); sys.exit(0)

while True:
    now = time.time()
    if conn is None:
        try:
            conn, _ = srv.accept(); conn.settimeout(3); inbuf = b""
            send(b"H", json.dumps(CALIB).encode()); progress()
        except OSError:
            if rec is None and now - idle_since > IDLE_EXIT_S: break
    else:
        try:
            while select.select([conn], [], [], 0)[0]:
                data = conn.recv(4096)
                if not data:
                    conn = None; idle_since = now; break
                inbuf += data
                while b"\n" in inbuf:
                    line, inbuf = inbuf.split(b"\n", 1)
                    command(line.decode(errors="replace"))
        except OSError:
            conn = None; idle_since = now
    fs = call("ob_pipeline_wait_for_frameset", P, [P, C.c_uint32], pipe, 100)
    if fs:
        c = call("ob_frameset_get_frame", P, [P, C.c_int], fs, 2); d = call("ob_frameset_get_frame", P, [P, C.c_int], fs, 3)
        if c and d:
            count += 1
            still = count % 3 == 1
            jpg = C.string_at(call("ob_frame_get_data", P, [P], c), call("ob_frame_get_data_size", C.c_uint32, [P], c)) if still else b""
            preview = bool(jpg) and conn is not None and now - last_preview >= 0.19
            dep = C.string_at(call("ob_frame_get_data", P, [P], d), call("ob_frame_get_data_size", C.c_uint32, [P], d)) if rec or preview else b""
            if rec:
                try:
                    rec.frame(call("ob_frame_get_timestamp_us", C.c_uint64, [P], d), jpg, zlib.compress(dep, 1))
                except OSError as e:
                    send(b"E", ("recording stopped: %s" % e).encode()); stop()
            if preview:
                last_preview = now; send(b"J", jpg)
                if len(dep) == DEPTH_WH[0] * DEPTH_WH[1] * 2:
                    send(b"D", depth_picture(dep))
                    half = np.frombuffer(dep, np.uint16).reshape(DEPTH_WH[1], DEPTH_WH[0])[::2, ::2]
                    send(b"Z", struct.pack("<HH", half.shape[1], half.shape[0]) + half.tobytes())
        for f in (c, d, fs):
            if f: call("ob_delete_frame", None, [P], f)
    if imu:
        out = []
        while imu: out.append(imu.popleft())
        body = b"".join(out)
        if rec: rec.imu.write(body)
        send(b"M", body)
    if rec and now - rec.t0 >= MAX_SECONDS: stop()
    if now - last_progress >= 1: progress()
print("I capture exiting (idle)", flush=True)
