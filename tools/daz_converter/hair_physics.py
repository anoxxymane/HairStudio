"""Real-Time Vectorized XPBD Hair Physics Simulator for GTA VI `.strands` Assets.

Consumes compiled GTA VI Type 88 `.strands` binaries (or StrandsAsset objects)
directly using their actual native buffers:
  - B5[:,:,:3] : rest control point positions (RAGE9 Z-up meters)
  - B2[:,1:]   : XPBD per-segment rest lengths
  - B1[:,:,0]  : per-control mobility / inverse mass (0.0 pinned at root)
  - B1[:,:,1]  : per-control bending / shape-matching stiffness

Supports real-time 60 FPS interactive simulation in Hair Studio as well as
headless automated physics verification (gravity drape, head turn/shake,
stretch bounds, root lock, head collision, and numerical stability).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np

import hair_strands as HS


@dataclass
class HeadCollider:
    """Ellipsoid + neck cylinder collider fitted to Jason's or Lucia's head mesh."""
    center: np.ndarray     # (3,) skull ellipsoid center (RAGE9 Z-up m)
    radii: np.ndarray      # (3,) skull semi-axes (rx, ry, rz) shrunk slightly by margin
    neck_center_xy: np.ndarray  # (2,)
    neck_radius: float
    neck_z_top: float

    @classmethod
    def from_head_positions(cls, head_pos: np.ndarray, margin_m: float = 0.004) -> "HeadCollider":
        """Fit a conservative inner-skull ellipsoid from head mesh vertices (V, 3)."""
        p = np.asarray(head_pos, dtype=np.float64)
        z_max = float(p[:, 2].max())
        # Upper cranium + face region (top 20 cm of head)
        skull = p[p[:, 2] > z_max - 0.19]
        c = np.array([
            0.5 * (skull[:, 0].min() + skull[:, 0].max()),
            0.5 * (skull[:, 1].min() + skull[:, 1].max()),
            z_max - 0.105,
        ], dtype=np.float64)
        # Estimate semi-axes using 92nd percentile extents minus margin so roots sit just outside
        rx = float(np.quantile(np.abs(skull[:, 0] - c[0]), 0.90)) - margin_m
        ry = float(np.quantile(np.abs(skull[:, 1] - c[1]), 0.90)) - margin_m
        rz = float(z_max - c[2]) - margin_m
        # Neck region below skull
        neck = p[p[:, 2] < z_max - 0.19]
        if len(neck) > 10:
            nc_xy = np.array([neck[:, 0].mean(), neck[:, 1].mean()], dtype=np.float64)
            nr = float(np.quantile(np.linalg.norm(neck[:, :2] - nc_xy, axis=1), 0.75)) - margin_m
        else:
            nc_xy = c[:2].copy()
            nr = 0.052
        return cls(
            center=c,
            radii=np.maximum(np.array([rx, ry, rz], dtype=np.float64), 0.04),
            neck_center_xy=nc_xy,
            neck_radius=max(nr, 0.035),
            neck_z_top=c[2] - 0.04,
        )


@dataclass
class PhysicsParams:
    """Tunable simulation parameters for live preview and automated tests."""
    gravity_z: float = -9.81        # m/s^2
    wind_xyz: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    damping: float = 0.94           # velocity damping per frame (0.8..0.995)
    shape_stiffness: float = 0.35   # global multiplier on B1.y rest-shape compliance
    substeps: int = 4               # XPBD substeps per frame
    constraint_iters: int = 3       # distance constraint iterations per substep
    enable_collision: bool = True


class HairPhysicsSim:
    """Vectorized XPBD strand solver driven directly by `.strands` buffers."""

    def __init__(
        self,
        rest_xyz: np.ndarray,
        rest_seg_len: np.ndarray,
        mobility: np.ndarray,
        stiffness: np.ndarray,
        collider: Optional[HeadCollider] = None,
        params: Optional[PhysicsParams] = None,
    ) -> None:
        self.rest_xyz = np.asarray(rest_xyz, dtype=np.float64).copy()  # (S, K, 3)
        self.S, self.K, _ = self.rest_xyz.shape
        self.rest_seg_len = np.asarray(rest_seg_len, dtype=np.float64).copy()  # (S, K-1)
        self.inv_mass = np.asarray(mobility, dtype=np.float64).copy()          # (S, K)
        self.inv_mass[:, 0] = 0.0  # Root is strictly pinned
        self.stiffness = np.asarray(stiffness, dtype=np.float64).copy()        # (S, K)
        self.collider = collider
        self.params = params or PhysicsParams()

        # Precompute normalized stiffness factor in [0, 1] from B1.y (~0..10)
        self._stiff_norm = np.clip(self.stiffness / 10.0, 0.0, 1.0)
        self._stiff_norm[:, 0] = 1.0

        # Head pivot (for rotating/shaking head in world space)
        self.head_pivot = self.rest_xyz[:, 0, :].mean(axis=0)
        self.head_R = np.eye(3, dtype=np.float64)
        self.head_t = np.zeros(3, dtype=np.float64)

        self.pos = self.rest_xyz.copy()
        self.prev_pos = self.rest_xyz.copy()
        self.vel = np.zeros_like(self.pos)
        self.sim_time = 0.0

    @classmethod
    def from_rsc8(
        cls,
        rsc8_bytes: bytes,
        collider: Optional[HeadCollider] = None,
        params: Optional[PhysicsParams] = None,
    ) -> "HairPhysicsSim":
        """Instantiate simulator directly from compiled RSC8 `.strands` bytes."""
        p = HS.parse_strands_rsc8(rsc8_bytes)
        rest_xyz = p["B5"][:, :, :3].astype(np.float64)
        if p["B2"] is not None:
            seg_len = p["B2"][:, 1:].astype(np.float64)
        else:
            seg_len = np.linalg.norm(np.diff(rest_xyz, axis=1), axis=2)
        if p["B1"] is not None:
            mob = p["B1"][:, :, 0].astype(np.float64)
            stiff = p["B1"][:, :, 1].astype(np.float64)
        else:
            S, K, _ = rest_xyz.shape
            t = np.linspace(0.0, 1.0, K)
            mob = np.broadcast_to(t ** 1.6, (S, K)).copy()
            mob[:, 0] = 0.0
            stiff = np.full((S, K), 4.0)
        return cls(rest_xyz, seg_len, mob, stiff, collider=collider, params=params)

    def reset(self) -> None:
        self.head_R = np.eye(3, dtype=np.float64)
        self.head_t = np.zeros(3, dtype=np.float64)
        self.pos = self.rest_xyz.copy()
        self.prev_pos = self.rest_xyz.copy()
        self.vel.fill(0.0)
        self.sim_time = 0.0

    def set_head_pose(self, yaw_deg: float = 0.0, pitch_deg: float = 0.0, roll_deg: float = 0.0,
                      offset_xyz: Tuple[float, float, float] = (0.0, 0.0, 0.0)) -> None:
        rx, ry, rz = math.radians(pitch_deg), math.radians(roll_deg), math.radians(yaw_deg)
        cx, sx = math.cos(rx), math.sin(rx)
        cy, sy = math.cos(ry), math.sin(ry)
        cz, sz = math.cos(rz), math.sin(rz)
        Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
        Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
        Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
        self.head_R = Rz @ Ry @ Rx
        self.head_t = np.asarray(offset_xyz, dtype=np.float64)

    def _transform_points(self, pts: np.ndarray) -> np.ndarray:
        return (pts - self.head_pivot) @ self.head_R.T + self.head_pivot + self.head_t

    def step(self, dt: float = 1.0 / 60.0) -> np.ndarray:
        """Advance XPBD hair simulation by `dt` seconds and return (S, K, 3) positions."""
        p = self.params
        sub_dt = dt / max(p.substeps, 1)
        damp_sub = p.damping ** (1.0 / max(p.substeps, 1))
        accel = np.array([p.wind_xyz[0], p.wind_xyz[1], p.gravity_z + p.wind_xyz[2]], dtype=np.float64)

        # Target rest pose in current world head frame
        target_world = self._transform_points(self.rest_xyz)
        # Active mobility mask (0 at root, >0 on free controls)
        w = self.inv_mass
        free_mask = w > 1e-9

        # Precompute shape-matching blend per substep
        k_shape = np.clip(self._stiff_norm * p.shape_stiffness * (sub_dt * 30.0), 0.0, 0.85)
        k_shape[:, 0] = 1.0

        # Transform collider into current head pose
        col_c = None
        if p.enable_collision and self.collider is not None:
            col_c = (self.collider.center - self.head_pivot) @ self.head_R.T + self.head_pivot + self.head_t

        for _ in range(p.substeps):
            self.prev_pos[:] = self.pos

            # 1. Explicit velocity + gravity/wind prediction on free vertices
            self.vel *= damp_sub
            self.vel += accel * sub_dt
            # Scale external force gently by mobility so root-adjacent controls feel heavier
            mob_scale = np.clip(w, 0.0, 1.0)[..., None]
            self.pos += self.vel * sub_dt * np.where(free_mask[..., None], 1.0, 0.0)
            # Keep root strictly locked to scalp
            self.pos[:, 0, :] = target_world[:, 0, :]

            # 2. Rest-shape / bending elasticity pull toward head-frame rest pose
            self.pos[:, 1:, :] += (target_world[:, 1:, :] - self.pos[:, 1:, :]) * k_shape[:, 1:, None]

            # 3. Exact Follow-The-Leader (FTL) inextensible distance projection + head collision
            for _it in range(p.constraint_iters):
                self.pos[:, 0, :] = target_world[:, 0, :]
                for k in range(self.K - 1):
                    p0 = self.pos[:, k, :]
                    p1 = self.pos[:, k + 1, :]
                    d = p1 - p0
                    dist = np.linalg.norm(d, axis=1)
                    rest = self.rest_seg_len[:, k]
                    scale = np.where(dist > 1e-8, rest / np.maximum(dist, 1e-8), 1.0)
                    self.pos[:, k + 1, :] = p0 + d * scale[:, None]

                # 4. Head ellipsoid collision resolution
                if col_c is not None:
                    local = (self.pos[:, 1:, :] - col_c) @ self.head_R
                    inv_r = 1.0 / self.collider.radii
                    q = local * inv_r
                    q_len = np.linalg.norm(q, axis=2)
                    inside = q_len < 1.0
                    if np.any(inside):
                        scale = np.where(inside, 1.0 / np.maximum(q_len, 1e-6), 1.0)
                        local_pushed = local * scale[..., None]
                        self.pos[:, 1:, :] = local_pushed @ self.head_R.T + col_c

            # Final FTL distance pass so segment lengths stay exact after collision
            self.pos[:, 0, :] = target_world[:, 0, :]
            for k in range(self.K - 1):
                p0 = self.pos[:, k, :]
                p1 = self.pos[:, k + 1, :]
                d = p1 - p0
                dist = np.linalg.norm(d, axis=1)
                rest = self.rest_seg_len[:, k]
                scale = np.where(dist > 1e-8, rest / np.maximum(dist, 1e-8), 1.0)
                self.pos[:, k + 1, :] = p0 + d * scale[:, None]

            # 5. Update velocities from XPBD position delta
            self.vel = (self.pos - self.prev_pos) / max(sub_dt, 1e-6)
            self.vel[:, 0, :] = 0.0

        self.sim_time += dt
        return self.pos

    def metrics(self) -> Dict[str, float]:
        """Compute quantitative physics quality & stability metrics."""
        target_world = self._transform_points(self.rest_xyz)
        root_drift_mm = float(np.max(np.linalg.norm(self.pos[:, 0, :] - target_world[:, 0, :], axis=1)) * 1000.0)
        segs = np.linalg.norm(np.diff(self.pos, axis=1), axis=2)
        stretch_pct = np.abs(segs - self.rest_seg_len) / np.maximum(self.rest_seg_len, 1e-6) * 100.0
        tip_disp_mm = np.linalg.norm(self.pos[:, -1, :] - target_world[:, -1, :], axis=1) * 1000.0
        ke = float(0.5 * np.mean(np.sum(self.vel ** 2, axis=2)))

        max_pen_mm = 0.0
        if self.collider is not None:
            col_c = (self.collider.center - self.head_pivot) @ self.head_R.T + self.head_pivot + self.head_t
            local = (self.pos[:, 1:, :] - col_c) @ self.head_R
            q = local / self.collider.radii
            q_len = np.linalg.norm(q, axis=2)
            inside = q_len < 1.0
            if np.any(inside):
                # Approximate penetration depth in mm
                pen = (1.0 - q_len[inside]) * float(self.collider.radii.min()) * 1000.0
                max_pen_mm = float(np.max(pen))

        return {
            "sim_time_s": round(self.sim_time, 4),
            "has_nan": bool(not np.isfinite(self.pos).all()),
            "max_root_drift_mm": root_drift_mm,
            "p95_stretch_pct": float(np.quantile(stretch_pct, 0.95)),
            "max_stretch_pct": float(np.max(stretch_pct)),
            "med_tip_disp_mm": float(np.median(tip_disp_mm)),
            "max_tip_disp_mm": float(np.max(tip_disp_mm)),
            "max_head_penetration_mm": max_pen_mm,
            "mean_kinetic_energy": ke,
        }
