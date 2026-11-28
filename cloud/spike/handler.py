"""THROWAWAY TEST, not product code: a RunPod Serverless worker that trains a Gaussian splat from a cloud pack.

Runs inside the public dromni/nerfstudio image; the endpoint's start command writes this file from an environment
variable and runs it. Job input:
    manifest_url one link to a JSON file with pack_urls and upload_urls (instead of passing them here)
    pack_urls    links to the pieces of pack.tar, in order (ns/transforms.json, ns/images, ns/points.ply)
    upload_urls  links the finished splat.ply is PUT to, in 45 MB pieces
    iterations   training steps (default 30000)
Returns sizes and timings. Nothing is kept on the worker.
"""
import glob
import json
import os
import shutil
import subprocess
import tarfile
import time
import urllib.request

import runpod

PIECE = 45 * 1024 * 1024


def run(cmd, log):
    with open(log, "ab") as f:
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)
    if p.returncode:
        raise RuntimeError("%s failed (%d): ...%s" % (cmd[0], p.returncode, open(log, "rb").read()[-2500:].decode("utf-8", "replace")))


def handler(job):
    i, t0, w = dict(job["input"]), time.time(), "/tmp/job"
    if "manifest_url" in i:                                 # one link to a JSON file holding the long lists of links
        i.update(json.load(urllib.request.urlopen(i["manifest_url"], timeout=60)))
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w)
    times = {}
    try:
        with open(w + "/pack.tar", "wb") as f:
            for u in i["pack_urls"]:
                with urllib.request.urlopen(u, timeout=600) as r:
                    shutil.copyfileobj(r, f)
        with tarfile.open(w + "/pack.tar") as t:
            t.extractall(w)
        os.remove(w + "/pack.tar")
        times["download_s"] = round(time.time() - t0, 1)
        runpod.serverless.progress_update(job, "training")
        t = time.time()
        run(["ns-train", "splatfacto", "--data", w + "/ns", "--output-dir", w + "/out",
             "--max-num-iterations", str(int(i.get("iterations", 30000))),
             "--viewer.quit-on-train-completion", "True", "--vis", "viewer",
             "nerfstudio-data", "--orientation-method", "none", "--center-method", "none", "--auto-scale-poses", "False"],
            w + "/train.log")
        times["train_s"] = round(time.time() - t, 1)
        runpod.serverless.progress_update(job, "exporting")
        t = time.time()
        cfg = sorted(glob.glob(w + "/out/**/config.yml", recursive=True))[-1]
        run(["ns-export", "gaussian-splat", "--load-config", cfg, "--output-dir", w + "/export"], w + "/export.log")
        ply = glob.glob(w + "/export/*.ply")[0]
        head = open(ply, "rb").read(400).decode("latin1")
        count = int(head.split("element vertex ")[1].split("\n")[0])
        times["export_s"] = round(time.time() - t, 1)
        t, n = time.time(), 0
        with open(ply, "rb") as f:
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
        gpu = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
        return {"pieces": n, "bytes": os.path.getsize(ply), "gaussians": count, "gpu": gpu, **times}
    finally:
        shutil.rmtree(w, ignore_errors=True)


runpod.serverless.start({"handler": handler})
