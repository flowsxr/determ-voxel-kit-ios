"""Orientation from the camera's accelerometer and gyroscope (Mahony filter), ported from imu_viewer.py.

q rotates body (IMU) coordinates into a world frame whose z axis points up. Gyroscope for fast motion,
accelerometer to keep tilt honest. No magnetometer, so rotation about the vertical drifts.
Python 3.8, standard library."""
import math
from typing import Tuple

ACCEL, GYRO = 4, 5            # sensor ids, as stored in imu.bin


def _qmul(a, b):
    return (a[0]*b[0]-a[1]*b[1]-a[2]*b[2]-a[3]*b[3], a[0]*b[1]+a[1]*b[0]+a[2]*b[3]-a[3]*b[2],
            a[0]*b[2]-a[1]*b[3]+a[2]*b[0]+a[3]*b[1], a[0]*b[3]+a[1]*b[2]-a[2]*b[1]+a[3]*b[0])


class Mahony:
    def __init__(self):
        self.q = None
        self.accel = (0.0, 0.0, 0.0)
        self.last_t = None
        self.bias = [0.0, 0.0, 0.0]        # gyro offset, measured whenever the unit sits still
        self.scale = 1.0                   # 1 = gyro reports rad/s, pi/180 = deg/s (detected from motion)
        self._unit_known = False
        self._recent = []
        self._win = None                   # [elapsed, accel direction at start, summed tilt rotation]
        self._ratios = []

    def update(self, kind: int, t_us: int, x: float, y: float, z: float) -> None:
        if kind == ACCEL:
            self._on_accel((x, y, z))
        elif kind == GYRO:
            self._on_gyro(t_us, (x, y, z))

    def quat(self) -> Tuple[float, float, float, float]:
        return self.q if self.q is not None else (1.0, 0.0, 0.0, 0.0)

    def up_body(self) -> Tuple[float, float, float]:
        """World "up" expressed in body coordinates."""
        w, x, y, z = self.quat()
        return (2*(x*z - w*y), 2*(y*z + w*x), w*w - x*x - y*y + z*z)

    def _on_accel(self, a):
        self.accel = a
        n = math.sqrt(sum(c*c for c in a))
        if self.q is None and n > 5:       # start level with gravity: shortest rotation taking measured up to +z
            u = [c / n for c in a]
            w = 1 + u[2]
            if w < 1e-6:
                self.q = (0.0, 1.0, 0.0, 0.0)
            else:
                q = (w, u[1], -u[0], 0.0)
                m = math.sqrt(sum(c*c for c in q))
                self.q = tuple(c / m for c in q)

    def _on_gyro(self, t_us, g):
        step = 0 if self.last_t is None else t_us - self.last_t
        self.last_t = t_us
        dt = step / 1e3 if step < 200 else step / 1e6     # this SDK build reports the "us" timestamp in milliseconds
        if self.q is None or not 0 < dt < 0.2:
            return
        a = self.accel
        n = math.sqrt(sum(c*c for c in a))
        self._recent.append(g)             # at rest the last second of readings barely varies: the mean is pure bias
        if len(self._recent) >= 200:
            mean = [sum(r[i] for r in self._recent) / len(self._recent) for i in range(3)]
            spread = max(max(abs(r[i] - mean[i]) for r in self._recent) for i in range(3))
            if spread < 0.01 / self.scale * 0.6:
                self.bias = mean
            self._recent = []
        raw = [g[i] - self.bias[i] for i in range(3)]
        self._detect_unit(raw, a, n, dt)
        wx, wy, wz = (c * self.scale for c in raw)
        if abs(n - 9.81) < 1.5:            # only trust the accelerometer when it is measuring roughly gravity alone
            v = self.up_body()
            ax, ay, az = (c / n for c in a)
            kp = 2.0
            wx += kp * (ay*v[2] - az*v[1])
            wy += kp * (az*v[0] - ax*v[2])
            wz += kp * (ax*v[1] - ay*v[0])
        ang = math.sqrt(wx*wx + wy*wy + wz*wz) * dt
        if ang > 1e-9:
            s = math.sin(ang / 2) / (ang / dt)
            q = _qmul(self.q, (math.cos(ang / 2), wx*s, wy*s, wz*s))
            m = math.sqrt(sum(c*c for c in q))
            self.q = tuple(c / m for c in q)

    def _detect_unit(self, raw, a, n, dt):
        """Compare how far gravity swung (accelerometer) with the gyro's own total over half a second."""
        if self._unit_known or abs(n - 9.81) > 2.5:
            self._win = None
            return
        u = [c / n for c in a]
        perp = [raw[i] - sum(raw[j] * u[j] for j in range(3)) * u[i] for i in range(3)]   # tilt part only
        if self._win is None:
            self._win = [0.0, u, [0.0, 0.0, 0.0]]
        w = self._win
        w[0] += dt
        for i in range(3):
            w[2][i] += perp[i] * dt
        if w[0] >= 0.5:
            swing = math.acos(max(-1, min(1, sum(u[i] * w[1][i] for i in range(3)))))
            gyro = math.sqrt(sum(c * c for c in w[2]))
            if swing > 0.2 and gyro > 1e-6:
                self._ratios.append(swing / gyro)
                if len(self._ratios) >= 4:
                    r = sorted(self._ratios)[len(self._ratios) // 2]
                    self.scale = math.pi / 180 if r < 0.15 else 1.0
                    self._unit_known = True
            self._win = None
