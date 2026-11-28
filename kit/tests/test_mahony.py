import math
import os
import struct

import pytest

from kit.agent.mahony import Mahony

ACCEL, GYRO = 4, 5
FIXTURE = os.path.join(os.path.dirname(__file__), "..", "..", "recordings", "rec_20261128_005756", "imu.bin")


def angle_between(a, b):
    na, nb = math.sqrt(sum(c * c for c in a)), math.sqrt(sum(c * c for c in b))
    return math.degrees(math.acos(max(-1, min(1, sum(x * y for x, y in zip(a, b)) / (na * nb)))))


def rotation_angle(q0, q1):
    dot = abs(sum(a * b for a, b in zip(q0, q1)))
    return math.degrees(2 * math.acos(min(1, dot)))


def test_no_orientation_before_first_accel():
    m = Mahony()
    m.update(GYRO, 1000, 0.0, 0.0, 0.0)
    assert m.quat() == (1.0, 0.0, 0.0, 0.0)


def test_level_at_rest():
    m = Mahony()
    for i in range(200):
        m.update(ACCEL, i * 5, 0.0, -9.81, 0.0)
        m.update(GYRO, i * 5, 0.0, 0.0, 0.0)
    assert angle_between(m.up_body(), (0.0, -9.81, 0.0)) < 2
    assert abs(sum(c * c for c in m.quat()) - 1) < 1e-6


def test_gyro_quarter_turn():
    m = Mahony()
    m.update(ACCEL, 0, 0.0, 0.0, 9.81)                 # level, then spin about the vertical axis
    start = m.quat()
    for i in range(1, 202):                             # 200 steps of 5 ms (timestamps in milliseconds, as the SDK sends)
        m.update(ACCEL, i * 5, 0.0, 0.0, 9.81)
        m.update(GYRO, i * 5, 0.0, 0.0, math.pi / 2)
    assert abs(rotation_angle(start, m.quat()) - 90) < 3


def test_true_microsecond_timestamps_also_work():
    m = Mahony()
    m.update(ACCEL, 0, 0.0, 0.0, 9.81)
    start = m.quat()
    for i in range(1, 202):
        m.update(GYRO, i * 5000, 0.0, 0.0, math.pi / 2)
    assert abs(rotation_angle(start, m.quat()) - 90) < 3


def test_ignores_unknown_sensor_and_time_jumps():
    m = Mahony()
    m.update(ACCEL, 0, 0.0, 0.0, 9.81)
    m.update(GYRO, 5, 0.0, 0.0, 1.0)
    before = m.quat()
    m.update(9, 10, 5.0, 5.0, 5.0)
    m.update(GYRO, 10_000_000, 0.0, 0.0, 1.0)           # a 10 s gap must not be integrated
    assert rotation_angle(before, m.quat()) < 0.01


@pytest.mark.skipif(not os.path.exists(FIXTURE), reason="recording fixture not present")
def test_replays_fixture():
    m = Mahony()
    data = open(FIXTURE, "rb").read()
    n = 0
    for kind, t, x, y, z in struct.iter_unpack("<BQfff", data[:len(data) // 21 * 21]):
        m.update(kind, t, x, y, z)
        n += 1
        if n % 500 == 0:
            q = m.quat()
            assert not any(math.isnan(c) for c in q)
            assert abs(sum(c * c for c in q) - 1) < 1e-3
    assert n > 1000
