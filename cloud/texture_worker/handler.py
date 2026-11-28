"""RunPod Serverless worker: paint a kit's model at full sharpness from its cloud pack.

A worker starts only when a job arrives and stops after it. Job input:
    manifest_url   link to a JSON file {"pack_urls": [...], "upload_urls": [...]}
                   pack_urls: the pieces of the pack (kit/agent/mesh/pack.py), in order
                   upload_urls: links the finished model.glb is PUT to, in 45 MB pieces
    size           texture width in pixels (default: by surface area, up to 8192)
Returns the model's facts and how long each step took. Nothing is kept on the worker."""
import json
import os
import shutil
import sys
import tarfile
import time
import urllib.request

import runpod

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from kit.agent.mesh import pack           # noqa: E402

PIECE = 45 * 1024 * 1024


def handler(job):
    i, t0, w = dict(job["input"]), time.time(), "/tmp/job"
    if "manifest_url" in i:
        i.update(json.load(urllib.request.urlopen(i["manifest_url"], timeout=60)))
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w + "/pack")
    try:
        with open(w + "/pack.tar", "wb") as f:
            for u in i["pack_urls"]:
                with urllib.request.urlopen(u, timeout=600) as r:
                    shutil.copyfileobj(r, f)
        with tarfile.open(w + "/pack.tar") as t:
            t.extractall(w + "/pack")
        os.remove(w + "/pack.tar")
        times = {"download_s": round(time.time() - t0, 1)}
        t = time.time()
        steps = []
        info = pack.paint(w + "/pack", w + "/model.glb", int(i["size"]) if i.get("size") else None,
                          log=lambda m: steps.append("[%.0fs] %s" % (time.time() - t, m)),
                          progress=lambda f: runpod.serverless.progress_update(job, "painting %d%%" % (f * 100)) if int(f * 100) % 10 == 0 else None)
        times["paint_s"] = round(time.time() - t, 1)
        t, n = time.time(), 0
        with open(w + "/model.glb", "rb") as f:
            while True:
                piece = f.read(PIECE)
                if not piece:
                    break
                req = urllib.request.Request(i["upload_urls"][n], data=piece, method="PUT",
                                             headers={"Content-Type": "application/octet-stream", "x-upsert": "true"})
                urllib.request.urlopen(req, timeout=600).read()
                n += 1
        times["upload_s"] = round(time.time() - t, 1)
        times["total_s"] = round(time.time() - t0, 1)
        return {"pieces": n, "steps": steps, **info, **times}
    finally:
        shutil.rmtree(w, ignore_errors=True)


if __name__ == "__main__":
    runpod.serverless.start({"handler": handler})
