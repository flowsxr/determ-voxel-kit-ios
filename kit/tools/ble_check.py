#!/usr/bin/env python3
"""Check the kit's Bluetooth service from the Mac, end to end.   .venv/bin/python kit/tools/ble_check.py [--record 5]"""
import argparse, asyncio, json, os, struct, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from bleak import BleakClient, BleakScanner
from kit.agent.protocol import Deframer, frame

U = "d37e000%d-5c4a-4b1e-9f6a-0d5e7e2a5992"
SVC, CMD, STA, MOT, REP = (U % i for i in range(1, 6))
KEYS = {"state", "camera", "disk_free_mb", "wifi_ssid", "ip", "online", "rec", "error", "version", "preview_port", "exposure", "mesh", "mesh_error"}
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print("%s  %s  %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)


async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--record", type=int, default=5); a = ap.parse_args()
    dev = await BleakScanner.find_device_by_filter(
        lambda d, ad: SVC in [u.lower() for u in ad.service_uuids] or (ad.local_name or "").startswith("Determ-"), timeout=30)
    check("kit found by scanning", dev is not None, dev.name if dev else "")
    if not dev:
        return
    async with BleakClient(dev, timeout=30) as c:
        first = None
        for _ in range(10):                       # the first encrypted read triggers pairing
            try:
                first = json.loads(bytes(await c.read_gatt_char(STA))); break
            except Exception as e:
                print("   read refused, retrying:", str(e)[-60:], flush=True); await asyncio.sleep(2)
        check("encrypted status read", first is not None)
        status, motion, replies = [], [], {}
        sd, rd = Deframer(), Deframer()
        def on_status(_, data):
            m = sd.feed(bytes(data))
            if m is not None: status.append(json.loads(m))
        def on_reply(_, data):
            m = rd.feed(bytes(data))
            if m is not None:
                r = json.loads(m); replies[r["id"]] = r
        await c.start_notify(STA, on_status); await c.start_notify(REP, on_reply)
        await c.start_notify(MOT, lambda _, d: motion.append((time.time(), struct.unpack("<4f", bytes(d)))))
        ids = [100]
        async def cmd(cmd_name, wait=12, **args):
            ids[0] += 1; i = ids[0]
            for f in frame(json.dumps(dict({"id": i, "cmd": cmd_name}, **args)).encode()):
                await c.write_gatt_char(CMD, f, response=False)
            end = time.time() + wait
            while time.time() < end and i not in replies: await asyncio.sleep(0.05)
            return replies.get(i)
        await asyncio.sleep(3)
        check("status notifications arrive", len(status) >= 1, "%d in 3 s" % len(status))
        check("status has exactly the contract's keys", bool(status) and set(status[-1]) == KEYS, str(sorted(set(status[-1]) ^ KEYS)) if status else "")
        r = await cmd("identify")
        check("identify answered", bool(r and r["ok"]), str(r))
        end = time.time() + 30
        while time.time() < end and not (status and status[-1]["camera"]): await asyncio.sleep(0.5)
        check("camera ready within 30 s of connecting", bool(status and status[-1]["camera"]), str(status[-1].get("error")) if status else "")
        motion.clear(); await asyncio.sleep(4)
        hz = len(motion) / 4.0
        check("motion at 8 to 12 Hz", 8 <= hz <= 12, "%.1f Hz" % hz)
        if motion:
            q = motion[-1][1]; check("motion is a unit quaternion", abs(sum(x * x for x in q) - 1) < 1e-3, str([round(x, 3) for x in q]))
        r = await cmd("record_start")
        check("record_start accepted", bool(r and r["ok"]), str(r))
        await asyncio.sleep(a.record)
        rec = status[-1]["rec"] if status else None
        check("status shows the recording growing", bool(rec and rec["frames"] > 20 * (a.record - 2)), str(rec))
        if status: print("   preview at http://%s:%s/preview.jpg" % (status[-1]["ip"], status[-1]["preview_port"]))
        r = await cmd("record_stop")
        check("record_stop accepted", bool(r and r["ok"]), str(r))
        r = await cmd("recordings")
        ok = bool(r and r["ok"] and r["recordings"] and rec and r["recordings"][0]["name"] == rec["name"])
        check("recordings lists it first", ok, str(r["recordings"][0]) if r and r.get("recordings") else str(r))
        if rec:                                   # build a 3D model of what was just recorded, on the kit
            import urllib.request
            r = await cmd("mesh_build", name=rec["name"])
            check("mesh_build accepted", bool(r and r["ok"]), str(r))
            seen, end = [], time.time() + 240
            while time.time() < end:
                job = status[-1].get("mesh") if status else None
                if job: seen.append(job["percent"])
                if seen and not job: break
                await asyncio.sleep(0.5)
            check("status carried the build's progress to the end", len(set(seen)) >= 3 and not status[-1].get("mesh"),
                  "%d updates, last %s%%, error %s" % (len(seen), seen[-1] if seen else "-", status[-1].get("mesh_error")))
            r = await cmd("recordings")
            mine = [x for x in (r or {}).get("recordings", []) if x["name"] == rec["name"]]
            check("recordings marks it as having a model", bool(mine and mine[0].get("mesh")), str(mine))
            try:
                head = urllib.request.urlopen("http://%s:8770/rec/%s/mesh.bin" % (os.environ.get("KIT_HOST", "192.168.2.2"), rec["name"]), timeout=10).read(12)
            except Exception as e:
                head = str(e).encode()
            check("the model downloads from the kit", head[:4] == b"DMS1", "%d vertices, %d triangles" % struct.unpack("<II", head[4:12]) if head[:4] == b"DMS1" else str(head))
            r = await cmd("delete", name=rec["name"])
            check("the test recording is deleted afterwards", bool(r and r["ok"]), str(r))
        r = await cmd("wifi_join", ssid="", password="")
        check("bad wifi_join refused with a reason", bool(r and not r["ok"] and r["error"]), str(r))
        r = await cmd("delete", name="../etc")
        check("delete outside the recordings folder refused", bool(r and not r["ok"]), str(r))
    print("ALL PASS" if all(results) else "SOME FAILED")

asyncio.run(main())
sys.exit(0 if results and all(results) else 1)
