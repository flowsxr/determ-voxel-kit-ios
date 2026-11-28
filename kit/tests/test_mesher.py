import os

import pytest

from kit.agent.mesher import MeshError, Mesher


class FakeProc:
    def __init__(self, lines, code=0, during=None):
        self.lines, self.returncode, self.during, self.killed = lines, None, during, False
        self._code = code
        self.stdout = self._read()

    def _read(self):
        for n, line in enumerate(self.lines):
            if self.killed:
                return
            yield line + "\n"
            if self.during:
                self.during(n)

    def wait(self):
        self.returncode = -15 if self.killed else self._code
        return self.returncode

    def terminate(self):
        self.killed = True


@pytest.fixture
def rig(tmp_path):
    (tmp_path / "rec_20261128_000000").mkdir()
    python = tmp_path / "python"
    python.write_text("")
    r = type("Rig", (), {})()
    r.root, r.jobs, r.argv, r.proc = tmp_path, [], [], None

    def popen(argv, **kw):
        r.argv.append((argv, kw))
        return r.proc
    r.mesher = Mesher(str(tmp_path), python=str(python), popen=popen, spawn=r.jobs.append, code_root="/opt/determ-agent")
    return r


def test_start_runs_the_builder_on_the_recording_at_low_priority(rig):
    rig.proc = FakeProc(["PROGRESS 100 Done"])
    rig.mesher.start("rec_20261128_000000")
    argv, kw = rig.argv[0]
    assert argv[:3] == ["nice", "-n", "10"] and argv[3] == str(rig.root / "python")
    assert argv[4:] == ["-m", "kit.agent.mesh.build", str(rig.root / "rec_20261128_000000")]
    assert kw["cwd"] == "/opt/determ-agent"
    assert rig.mesher.state() == {"name": "rec_20261128_000000", "percent": 0, "stage": "Starting"}


def test_progress_lines_become_the_state_and_a_clean_exit_ends_it(rig):
    seen = []
    rig.proc = FakeProc(["[  1.0s] chatter", "PROGRESS 5 Following the camera", "PROGRESS 62 Building the surface"],
                        during=lambda n: seen.append(rig.mesher.state()))
    rig.mesher.start("rec_20261128_000000")
    rig.jobs[0]()
    assert seen[1] == {"name": "rec_20261128_000000", "percent": 5, "stage": "Following the camera"}
    assert seen[2]["percent"] == 62
    assert rig.mesher.state() is None and rig.mesher.error is None


def test_a_failed_build_shows_the_builders_own_sentence(rig):
    rig.proc = FakeProc(["PROGRESS 2 Reading the recording", "ERROR this recording is too short to build a model from"], code=1)
    rig.mesher.start("rec_20261128_000000")
    rig.jobs[0]()
    assert rig.mesher.state() is None
    assert rig.mesher.error == {"name": "rec_20261128_000000", "text": "this recording is too short to build a model from"}


def test_a_build_that_dies_without_a_word_does_not_show_stray_chatter(rig):
    """Killed for memory, say: the last thing printed was a progress note, which is not why it stopped."""
    rig.proc = FakeProc(["[ 12.0s] fusing 812 of them at 15 mm"], code=-9)
    rig.mesher.start("rec_20261128_000000")
    rig.jobs[0]()
    assert rig.mesher.error == {"name": "rec_20261128_000000", "text": "the 3D builder stopped unexpectedly: the recording may be too large for the kit"}


def test_a_crash_while_following_the_build_does_not_leave_it_building_for_ever(rig):
    class Broken(FakeProc):
        def _read(self):
            yield "PROGRESS 5 a\n"
            raise OSError("pipe went away")
    rig.proc = Broken([])
    rig.mesher.start("rec_20261128_000000")
    rig.jobs[0]()
    assert rig.mesher.state() is None and rig.mesher.error["name"] == "rec_20261128_000000"
    rig.proc = FakeProc(["PROGRESS 100 Done"])
    rig.mesher.start("rec_20261128_000000")                    # not "already building"


def test_cancel_stops_the_builder_and_is_not_an_error(rig):
    rig.proc = FakeProc(["PROGRESS 5 a", "PROGRESS 6 b", "PROGRESS 7 c"], during=lambda n: n == 0 and rig.mesher.cancel())
    rig.mesher.start("rec_20261128_000000")
    rig.jobs[0]()
    assert rig.proc.killed and rig.mesher.state() is None and rig.mesher.error is None


def test_one_build_at_a_time(rig):
    rig.proc = FakeProc(["PROGRESS 5 a"])
    rig.mesher.start("rec_20261128_000000")
    with pytest.raises(MeshError, match="^already building a 3D model$"):
        rig.mesher.start("rec_20261128_000000")


def test_refuses_when_the_kit_has_no_mesh_software(tmp_path):
    m = Mesher(str(tmp_path), python=str(tmp_path / "missing"))
    assert m.available is False
    with pytest.raises(MeshError, match="^3D models are not set up on this kit$"):
        m.start("rec_20261128_000000")


def test_has_reports_a_finished_mesh(rig):
    assert rig.mesher.has("rec_20261128_000000") is False
    os.makedirs(rig.root / "rec_20261128_000000" / "mesh")
    (rig.root / "rec_20261128_000000" / "mesh" / "mesh.bin").write_bytes(b"DMS1")
    assert rig.mesher.has("rec_20261128_000000") is True
