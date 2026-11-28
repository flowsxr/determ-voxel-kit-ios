"""Runs the 3D model builder (kit.agent.mesh.build) as a separate, low-priority process and follows its progress.

The builder needs Open3D, which lives in its own Python environment (see kit/install_mesh.sh); the agent itself stays
on the system Python. Python 3.8, standard library."""
import os
import subprocess
import threading
from typing import Optional

MESH_PYTHON = "/opt/determ-mesh-env/bin/python"


class MeshError(Exception):
    pass


class Mesher:
    def __init__(self, rec_root: str, python: str = MESH_PYTHON, popen=subprocess.Popen, spawn=None,
                 code_root: str = "/opt/determ-agent"):
        self.rec_root, self.python, self._popen, self.code_root = rec_root, python, popen, code_root
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._job = None                    # {"name", "percent", "stage"} while a build runs
        self._proc = None
        self._cancelled = False
        self.error = None                   # {"name", "text"} when the last build failed

    @property
    def available(self) -> bool:
        return os.path.exists(self.python)

    def has(self, name: str) -> bool:
        return os.path.exists(os.path.join(self.rec_root, name, "mesh", "mesh.bin"))

    def state(self) -> Optional[dict]:
        return dict(self._job) if self._job else None

    def start(self, name: str) -> None:
        if not self.available:
            raise MeshError("3D models are not set up on this kit")
        if self._job:
            raise MeshError("already building a 3D model")
        try:
            proc = self._popen(["nice", "-n", "10", self.python, "-m", "kit.agent.mesh.build", os.path.join(self.rec_root, name)],
                               cwd=self.code_root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        except OSError as e:
            raise MeshError("could not start the 3D builder: %s" % e)
        self._proc, self._cancelled, self.error = proc, False, None
        self._job = {"name": name, "percent": 0, "stage": "Starting"}
        self._spawn(lambda: self._follow(proc, name))

    def cancel(self) -> None:
        if self._proc is not None:
            self._cancelled = True
            try:
                self._proc.terminate()
            except OSError:
                pass

    def _follow(self, proc, name):
        said, code = None, 1
        try:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("PROGRESS "):
                    _, percent, stage = (line.split(" ", 2) + [""])[:3]
                    if percent.isdigit() and self._job:
                        self._job = {"name": name, "percent": min(100, int(percent)), "stage": stage}
                elif line.startswith("ERROR "):
                    said = line[6:]                 # the builder's own sentence for the person
            code = proc.wait()
        except Exception:                           # whatever happens here, the kit must not stay "building"
            pass
        finally:
            if code != 0 and not self._cancelled:
                self.error = {"name": name, "text": said or "the 3D builder stopped unexpectedly: the recording may be "
                                                            "too large for the kit"}
            self._job, self._proc = None, None
