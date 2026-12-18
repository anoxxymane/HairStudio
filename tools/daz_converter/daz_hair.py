"""DAZ3D dForce Hair -> GTA VI Native `.strands` Conversion Pipeline.

Supports:
  1. Loading hair curves from:
     - Pre-extracted DAZ AK Sharp NPZ datasets (G8M / G8F / G9, 63,848 strands)
     - Direct DAZ3D DSON files (.dsf / .duf, plain or gzipped JSON)
     - Generic polyline .obj files (v + l records, e.g., Blender/XGen hair)
  2. Loading GTA VI canonical LOD0 & LOD1 scalp surfaces for Jason & Lucia
     (with canonical vertex IDs for A6, triangle topology, and UV3/UV0 for A2).
  3. Automatic & manual DAZ (cm, Y-up, +Z-fwd) -> RAGE9 (m, Z-up, -Y-fwd)
     alignment, root snapping, and styling/sculpting transforms.
  4. Farthest-point / stratified guide selection (supporting GTA VI's strict
     first-N prefix LOD0 -> LOD1 -> LOD2 -> LOD3 hierarchy), arc-length
     resampling to K controls, stereographic Delaunay B4 triangulation, and
     dual-LOD A6/A7/A2 binding.
  5. Compiling complete 4-LOD native RSC8 v0x6A `.strands` packages ready for
     non-destructive Store 88 streaming (VISE / ExtendedShops).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize
from scipy.spatial import Delaunay, cKDTree

import hair_strands as HS

ROOT = Path(__file__).resolve().parent
HAIR_RESEARCH = ROOT / "work" / "hair_research"
AK_SHARP_TOPO = HAIR_RESEARCH / "ak_sharp_v20_full_source_piece_topology"


# ── Data Models ──────────────────────────────────────────────────────────────
@dataclass
class ScalpSurface:
    """Canonical GTA VI head/scalp surface (LOD0 or LOD1) in RAGE9 Z-up meters."""
    character: str               # "Jason" or "Lucia"
    lod: int                     # 0 or 1
    pos: np.ndarray              # (V, 3) float64 RAGE9 Z-up meters
    faces: np.ndarray            # (F, 3) int32 triangle vertex indices
    canon_ids: np.ndarray        # (V,) int32 canonical head vertex IDs (for A6)
    uv3: np.ndarray              # (V, 2) float64 scalp UV3 (for A2)
    uv0: np.ndarray              # (V, 2) float64 head UV0
    normals: np.ndarray          # (V, 3) float64 vertex normals
    tri_centers: np.ndarray = field(init=False)
    tri_tree: cKDTree = field(init=False)
    valid_tri_mask: np.ndarray = field(init=False)
    valid_tri_indices: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        # Only triangles whose 3 vertices all have valid non-negative distinct canonical IDs
        c = self.canon_ids[self.faces]
        self.valid_tri_mask = (
            (c.min(axis=1) >= 0)
            & (c[:, 0] != c[:, 1])
            & (c[:, 1] != c[:, 2])
            & (c[:, 0] != c[:, 2])
        )
        self.valid_tri_indices = np.nonzero(self.valid_tri_mask)[0]
        v0 = self.pos[self.faces[self.valid_tri_indices, 0]]
        v1 = self.pos[self.faces[self.valid_tri_indices, 1]]
        v2 = self.pos[self.faces[self.valid_tri_indices, 2]]
        self.tri_centers = (v0 + v1 + v2) / 3.0
        self.tri_tree = cKDTree(self.tri_centers)


@dataclass
class DazGroomProfile:
    """Auto-analyzed physical & stylistic signature of a DAZ dForce hair groom."""
    total_source_strands: int
    length_med_cm: float
    length_p90_cm: float
    root_15nn_cm: float
    tip_15nn_cm: float
    tip_root_ratio: float
    tip_div_p50_cm: float
    tip_div_p90_cm: float
    tip_div_p99_cm: float
    style_class: str              # "spiky_clumped" or "smooth_sheet"
    recommended_clump_type: int   # 1 = smh_gen_16 single-guide spikes, 0 = smooth tri clumps
    recommended_clump_ratio: float
    recommended_clump_strength: float
    recommended_pull_power: float
    recommended_strand_radius_mm: float
    recommended_root_width_scale: float
    recommended_tip_width_scale: float
    recommended_taper_power: float
    recommended_frizz_amp_mm: float


@dataclass
class GuideSelection:
    """Result of tip-affinity / 9D clump- and trajectory-aware guide decimation."""
    guides_cm: np.ndarray        # (S, K, 3) float64 apex-preserving spike guides in DAZ cm
    member_counts: np.ndarray    # (S,) int64 true DAZ strand count per guide cluster
    clump_radii_mm: np.ndarray   # (S,) float64 measured root spread (p85) per cluster in mm
    tip_spread_mm: np.ndarray    # (S,) float64 measured tip spread (p75) per cluster in mm
    pull_curve: Optional[np.ndarray] = None  # (16,) uint8 fitted GFX+0x90..9F pull profile
    length_var: Tuple[float, float] = (0.22, 0.78)  # GFX+0x60..63 (amount, lowest)


@dataclass
class HairTransform:
    """Manual & auto-fit alignment + styling parameters for DAZ -> GTA VI hair."""
    offset_mm: Tuple[float, float, float] = (0.0, -24.0, -982.0)  # RAGE9 Z-up mm
    scale: Tuple[float, float, float] = (0.95, 0.95, 0.95)
    rot_deg: Tuple[float, float, float] = (0.0, 0.0, 0.0)        # pitch(X), roll(Y), yaw(Z)
    flip_y_sign: float = -1.0       # DAZ +Z-fwd -> RAGE9 -Y-fwd (-1.0)
    length_scale: float = 1.0       # Strand length multiplier (0.2..2.5)
    volume_puff: float = 0.0        # Outward radial puff in mm (-20..+30)
    gravity_droop: float = 0.0      # Static droop along -Z in mm (-20..+40)
    curl_amp_mm: float = 0.0        # Geometric wave/curl amplitude in mm (0..15)
    curl_freq: float = 3.0          # Wave/curl frequency (SYS+0x102)
    tip_flare: float = 0.0          # Tip outward flare / spike (-10..+15 mm)
    snap_roots: bool = True         # Snap guide roots onto exact scalp triangles
    guide_count: int = 600          # Target LOD0 guide count S
    control_points: int = 16        # Target control points K per guide
    density_per_tri: int = 12       # Fallback scattered strands per triangle
    density_lod_div: int = 5        # Fallback clump radius / LOD divisor
    # Style-preserving autoconverter controls (clump transport, taper, coherence)
    target_total_strands: int = 38000  # Target LOD0 total generated strands (gen0 + gen1)
    clump_type: int = 1                # SYS+0x12D: 1=single-guide spikes (smh_gen_16), 0=tri clumps
    clump_ratio: float = 0.65          # Share of strands in spikes/clumps vs coherent base-fill
    strand_radius_mm: float = 0.22     # SYS+0xF0 base strand width in mm (stock scalp: 0.20..0.23mm)
    root_width_scale: float = 1.00     # SYS+0x110[0] root thickness scale (stock: 1.00 = 255)
    tip_width_scale: float = 0.52      # SYS+0x110[15] tip thickness scale (stock: 0.44..0.79; prevents TAA smoke)
    taper_power: float = 6.0           # Late-tip exponent matching 137 stock grooms (full body 85%, sharp tip end)
    clump_radius_mm: float = 6.0       # Fallback clump radius in mm (overridden per-guide by A0[:,1])
    frizz_amp_mm: float = 0.8          # SYS+0xFC micro-frizz amplitude in mm
    frizz_freq: float = 5.0            # SYS+0x100 frizz noise frequency
    clump_strength: float = 0.85       # GFX+0x90..0x9F tip pull convergence (stock spiky: ~208/255)
    pull_power: float = 1.15           # GFX+0x90..0x9F pull curve exponent
    coherence_max_edge_m: float = 0.036    # Max B4 root edge length before filtering
    coherence_tip_max_m: float = 0.048     # Max tip divergence inside a coherent scattered B4 tri
    coherence_min_dir_cos: float = 0.35    # Min guide direction cosine inside a coherent scattered B4 tri
    mobility_tip: float = 0.14         # B1.x tip compliance (0.10..0.20 holds crisp spikes cleanly)
    stiffness_root: float = 5.5        # B1.y root bending stiffness
    stiffness_tip: float = 2.8         # B1.y tip bending stiffness
    w_scale: float = 0.10              # B5.W scale (0.10 simulated, 0.05 rigid)
    enable_simulation: bool = True


# ── GTA VI Canonical Scalp Loader ────────────────────────────────────────────
_SCALP_CACHE: Dict[str, Tuple[ScalpSurface, ScalpSurface]] = {}


def load_gta_scalp(character: str) -> Tuple[ScalpSurface, ScalpSurface]:
    """Load canonical (LOD0, LOD1) ScalpSurface pair for 'Jason' or 'Lucia'."""
    who = "Jason" if character.lower().startswith("j") else "Lucia"
    if who in _SCALP_CACHE:
        return _SCALP_CACHE[who]

    # Use the verified cached physical head meshes in work/hair_research
    if str(HAIR_RESEARCH) not in sys.path:
        sys.path.insert(0, str(HAIR_RESEARCH))
    from scalp_binder_domain_v4 import CAN, RAW_BY, read_cached, read_resource

    # LOD0 from canonical head cache
    m0 = read_cached(CAN[who], who)
    ids0 = np.asarray(m0["high"][:, 1], dtype=np.int32).copy()
    ids0[ids0 == 65535] = 0
    ids0 -= 1
    pos0 = np.asarray(m0["pos"], dtype=np.float64)
    faces0 = np.asarray(m0["faces"], dtype=np.int32)
    n0 = _compute_vertex_normals(pos0, faces0)
    s0 = ScalpSurface(
        character=who, lod=0, pos=pos0, faces=faces0,
        canon_ids=ids0,
        uv3=np.asarray(m0["uv"][:, 3], dtype=np.float64),
        uv0=np.asarray(m0["uv"][:, 0], dtype=np.float64),
        normals=n0,
    )

    # LOD1 from canonical raw RSC cache
    gid = RAW_BY[who]["canonical"][0]
    ms1 = [m for m in read_resource(gid, who) if m["lod"] == 1]
    if not ms1:
        raise RuntimeError(f"Canonical LOD1 head not found for {who}")
    m1 = ms1[0]
    ids1 = np.asarray(m1["high"][:, 1], dtype=np.int32).copy()
    ids1[ids1 == 65535] = 0
    ids1 -= 1
    pos1 = np.asarray(m1["pos"], dtype=np.float64)
    faces1 = np.asarray(m1["faces"], dtype=np.int32)
    n1 = _compute_vertex_normals(pos1, faces1)
    s1 = ScalpSurface(
        character=who, lod=1, pos=pos1, faces=faces1,
        canon_ids=ids1,
        uv3=np.asarray(m1["uv"][:, 3], dtype=np.float64),
        uv0=np.asarray(m1["uv"][:, 0], dtype=np.float64),
        normals=n1,
    )

    _SCALP_CACHE[who] = (s0, s1)
    return s0, s1


def _compute_vertex_normals(pos: np.ndarray, faces: np.ndarray) -> np.ndarray:
    v0 = pos[faces[:, 0]]
    v1 = pos[faces[:, 1]]
    v2 = pos[faces[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    vn = np.zeros_like(pos)
    np.add.at(vn, faces[:, 0], fn)
    np.add.at(vn, faces[:, 1], fn)
    np.add.at(vn, faces[:, 2], fn)
    lens = np.linalg.norm(vn, axis=1, keepdims=True)
    return vn / np.maximum(lens, 1e-12)


# ── DAZ3D / Curve Loaders ────────────────────────────────────────────────────
def load_ak_sharp_npz(figure: str = "G8M", pieces: Optional[Sequence[int]] = None) -> List[np.ndarray]:
    """Load AK Sharp DAZ dForce strands (in DAZ cm, Y-up, +Z-fwd) from v20 NPZs.

    Returns a list of variable-length (K_i, 3) float64 arrays (or homogeneous chunks).
    """
    fig = figure.upper()
    if fig not in ("G8M", "G8F", "G9"):
        raise ValueError(f"Unsupported figure {figure}; expected G8M, G8F, or G9")
    files = sorted(AK_SHARP_TOPO.glob(f"{fig}_piece*_LOD0*.npz"))
    if not files:
        raise FileNotFoundError(f"No AK Sharp NPZ files found for {fig} in {AK_SHARP_TOPO}")
    strands: List[np.ndarray] = []
    for idx, fp in enumerate(files):
        if pieces is not None and idx not in pieces:
            continue
        z = np.load(fp)
        k = int(z["original_DAZ_K"][0])
        pts = np.asarray(z["source_DAZ_xyz_cm_f64_per_control"], dtype=np.float64).reshape(-1, k, 3)
        strands.append(pts)
    return strands


def load_dson_hair(path: Path) -> List[np.ndarray]:
    """Load hair polylines directly from a DAZ3D .dsf / .duf file (plain or gzip JSON)."""
    raw = Path(path).read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    doc = json.loads(raw.decode("utf-8", errors="replace"))
    chunks: List[np.ndarray] = []
    for geom in doc.get("geometry_library", []):
        verts_obj = geom.get("vertices", {})
        vals = verts_obj.get("values")
        if not vals:
            continue
        verts = np.asarray(vals, dtype=np.float64)
        # Check polyline_list (dForce strand-based hair)
        plist = geom.get("polyline_list", {}).get("values", [])
        if plist:
            by_k: Dict[int, List[np.ndarray]] = {}
            for rec in plist:
                # DAZ polyline record: [group_idx, mat_idx, v0, v1, ..., v_{K-1}]
                vids = rec[2:] if len(rec) >= 4 else rec
                if len(vids) < 2:
                    continue
                k = len(vids)
                by_k.setdefault(k, []).append(verts[np.asarray(vids, dtype=np.int64)])
            for k, arrs in sorted(by_k.items(), key=lambda kv: -len(kv[1])):
                chunks.append(np.stack(arrs, axis=0))
    if not chunks:
        raise ValueError(f"No dForce polyline_list hair strands found in {path}")
    return chunks


def load_daz_archive(path: Path, figure_hint: Optional[str] = None) -> List[np.ndarray]:
    """Load dForce hair `.dsf`/`.duf` directly from a `.zip` or `.rar` DAZ3D archive."""
    import shutil
    import subprocess
    import tempfile
    import zipfile

    fp = Path(path)
    ext = fp.suffix.lower()
    if ext in (".dsf", ".duf"):
        return load_dson_hair(fp)
    if ext == ".obj":
        return load_obj_curves(fp)

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        if ext == ".zip":
            with zipfile.ZipFile(fp, "r") as zf:
                for info in zf.infolist():
                    if info.filename.lower().endswith((".dsf", ".duf")):
                        zf.extract(info, tdp)
        elif ext == ".rar":
            sevenz = shutil.which("7z") or r"C:\Program Files\7-Zip\7z.exe"
            unrar = shutil.which("unrar") or r"C:\Program Files\WinRAR\UnRAR.exe"
            if Path(sevenz).exists():
                subprocess.run([str(sevenz), "x", "-y", f"-o{tdp}", str(fp), "*.dsf", "*.duf", "-r"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            elif Path(unrar).exists():
                subprocess.run([str(unrar), "x", "-y", str(fp), "*.dsf", "*.duf", str(tdp) + "\\"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                raise RuntimeError("To open .rar archives directly, install 7-Zip or WinRAR (or extract the .dsf file first).")
        else:
            raise ValueError(f"Unsupported hair file format: {ext}")

        cands = sorted(list(tdp.rglob("*.dsf")) + list(tdp.rglob("*.duf")), key=lambda p: -p.stat().st_size)
        if figure_hint:
            hint_low = figure_hint.lower()
            preferred = [c for c in cands if hint_low in str(c).lower()]
            if preferred:
                cands = preferred + [c for c in cands if c not in preferred]
        for c in cands:
            try:
                return load_dson_hair(c)
            except Exception:
                continue
        raise ValueError(f"No dForce polyline hair geometry found inside {fp.name}")


def load_obj_curves(path: Path) -> List[np.ndarray]:
    """Load hair curves from a Wavefront .obj file with `v` vertices and `l` polylines."""
    verts = []
    by_k: Dict[int, List[List[int]]] = {}
    with Path(path).open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                parts = line.split()
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("l "):
                ids = [int(tok.split("/")[0]) - 1 for tok in line.split()[1:]]
                if len(ids) >= 2:
                    by_k.setdefault(len(ids), []).append(ids)
    if not verts or not by_k:
        raise ValueError(f"No polyline curves (`l`) found in {path}")
    V = np.asarray(verts, dtype=np.float64)
    return [V[np.asarray(id_list, dtype=np.int64)] for _, id_list in sorted(by_k.items(), key=lambda kv: -len(kv[1]))]


# ── Resampling & Stratified Guide Selection ──────────────────────────────────
def resample_strand_chunk(pts: np.ndarray, K: int) -> np.ndarray:
    """Arc-length resample (N, K_in, 3) strands to uniform (N, K, 3) float64."""
    N, K_in, _ = pts.shape
    if K_in == K:
        return pts.copy()
    segs = np.linalg.norm(np.diff(pts, axis=1), axis=2)
    cum = np.concatenate([np.zeros((N, 1)), np.cumsum(segs, axis=1)], axis=1)
    tot = np.maximum(cum[:, -1:], 1e-9)
    s_norm = cum / tot
    t_dst = np.linspace(0.0, 1.0, K)
    out = np.empty((N, K, 3), dtype=np.float64)
    for i in range(N):
        for c in range(3):
            out[i, :, c] = np.interp(t_dst, s_norm[i], pts[i, :, c])
    return out


def analyze_daz_groom(chunks: List[np.ndarray]) -> DazGroomProfile:
    """Automatically analyze a DAZ dForce hair groom to determine optimal GTA VI conversion settings.

    Measures natural tip-to-root clumping, local tip divergence (spikes / hair parts),
    and strand length distribution across all source strands, then recommends physical
    width, root-to-tip taper, clump mode (single-guide spikes vs smooth sheets), and pull curve.
    """
    resampled = [resample_strand_chunk(c, 16) for c in chunks if len(c) > 0]
    all_pts = np.concatenate(resampled, axis=0)
    N = len(all_pts)
    roots = all_pts[:, 0, :]
    tips = all_pts[:, -1, :]
    lens_cm = np.linalg.norm(np.diff(all_pts, axis=1), axis=2).sum(axis=1)

    step = max(1, N // 12000)
    r_sub = roots[::step]
    t_sub = tips[::step]
    k_nn = min(16, len(r_sub))
    tr_r = cKDTree(r_sub)
    tr_t = cKDTree(t_sub)
    dr, idx_r = tr_r.query(r_sub, k=k_nn)
    dt, _ = tr_t.query(t_sub, k=k_nn)
    r_med = float(np.median(dr[:, -1]))
    t_med = float(np.median(dt[:, -1]))
    ratio = t_med / max(r_med, 1e-6)

    # Tip divergence among 10 nearest-root neighbors detects spikes & parting lines
    k_div = min(10, k_nn)
    tip_div = np.linalg.norm(t_sub[idx_r[:, :k_div]] - t_sub[:, None, :], axis=2)[:, 1:]
    div_p50 = float(np.median(tip_div))
    div_p90 = float(np.percentile(tip_div, 90))
    div_p99 = float(np.percentile(tip_div, 99))

    is_spiky = (ratio < 0.90) or (div_p90 > 1.2)
    if is_spiky:
        return DazGroomProfile(
            total_source_strands=N,
            length_med_cm=float(np.median(lens_cm)),
            length_p90_cm=float(np.percentile(lens_cm, 90)),
            root_15nn_cm=r_med,
            tip_15nn_cm=t_med,
            tip_root_ratio=ratio,
            tip_div_p50_cm=div_p50,
            tip_div_p90_cm=div_p90,
            tip_div_p99_cm=div_p99,
            style_class="spiky_clumped",
            recommended_clump_type=1,
            recommended_clump_ratio=0.65,
            recommended_clump_strength=0.85,
            recommended_pull_power=1.15,
            recommended_strand_radius_mm=0.22,
            recommended_root_width_scale=1.00,
            recommended_tip_width_scale=0.52,
            recommended_taper_power=6.0,
            recommended_frizz_amp_mm=0.8,
        )
    return DazGroomProfile(
        total_source_strands=N,
        length_med_cm=float(np.median(lens_cm)),
        length_p90_cm=float(np.percentile(lens_cm, 90)),
        root_15nn_cm=r_med,
        tip_15nn_cm=t_med,
        tip_root_ratio=ratio,
        tip_div_p50_cm=div_p50,
        tip_div_p90_cm=div_p90,
        tip_div_p99_cm=div_p99,
        style_class="smooth_sheet",
        recommended_clump_type=0,
        recommended_clump_ratio=0.50,
        recommended_clump_strength=0.65,
        recommended_pull_power=1.35,
        recommended_strand_radius_mm=0.22,
        recommended_root_width_scale=1.00,
        recommended_tip_width_scale=0.65,
        recommended_taper_power=6.0,
        recommended_frizz_amp_mm=1.2,
    )


def apply_profile_to_transform(tf: HairTransform, prof: DazGroomProfile) -> HairTransform:
    """Apply auto-detected DazGroomProfile recommendations onto a HairTransform copy."""
    out = HairTransform(**tf.__dict__)
    out.clump_type = prof.recommended_clump_type
    out.clump_ratio = prof.recommended_clump_ratio
    out.clump_strength = prof.recommended_clump_strength
    out.pull_power = prof.recommended_pull_power
    out.strand_radius_mm = prof.recommended_strand_radius_mm
    out.root_width_scale = prof.recommended_root_width_scale
    out.tip_width_scale = prof.recommended_tip_width_scale
    out.taper_power = prof.recommended_taper_power
    out.frizz_amp_mm = prof.recommended_frizz_amp_mm
    return out


def select_clump_guides(
    chunks: List[np.ndarray],
    target_S: int,
    target_K: int,
    seed: int = 42,
    n_refine_iters: int = 3,
) -> GuideSelection:
    """Select `target_S` spike/clump-preserving guide strands ordered for first-N LODs.

    Embeds all source DAZ strands in a 9D trajectory space (root*1.0, mid*0.7, tip*1.4),
    seeds `target_S` centers via deterministic 9D Farthest-Point Sampling (so ANY prefix
    `guides[:n]` covers the entire scalp AND every major spike/lock), then refines
    cluster assignments over all source strands to extract:
      - Clean spike-centerline guides (mean of core 40% strands per cluster -> no outlier flyaways)
      - Exact per-guide DAZ strand counts (for proportional A0[:,0] / B6 density)
      - Exact per-guide root clump radius in mm (for A0[:,1])
    """
    resampled = [resample_strand_chunk(c, target_K) for c in chunks if len(c) > 0]
    all_pts = np.concatenate(resampled, axis=0)
    N = len(all_pts)
    S = min(max(int(target_S), 16), N)
    mid_k = target_K // 2

    # Joint 9D trajectory feature space: separates distinct spikes even when roots are adjacent
    feat = np.concatenate(
        [all_pts[:, 0, :] * 1.0, all_pts[:, mid_k, :] * 0.7, all_pts[:, -1, :] * 1.4],
        axis=1,
    )

    if N > 10000:
        rng = np.random.default_rng(seed)
        cand_idx = np.sort(rng.choice(N, size=10000, replace=False))
    else:
        cand_idx = np.arange(N)

    cand_feat = feat[cand_idx]
    # Deterministic 9D FPS starting at crown (max Y in DAZ)
    start = int(np.argmax(all_pts[cand_idx, 0, 1]))
    chosen = np.empty(S, dtype=np.int64)
    chosen[0] = start
    min_d2 = np.sum((cand_feat - cand_feat[start]) ** 2, axis=1)
    for i in range(1, S):
        nxt = int(np.argmax(min_d2))
        chosen[i] = nxt
        d2 = np.sum((cand_feat - cand_feat[nxt]) ** 2, axis=1)
        np.minimum(min_d2, d2, out=min_d2)

    centers = cand_feat[chosen].copy()
    for _ in range(max(0, int(n_refine_iters))):
        tree = cKDTree(centers)
        _, labels = tree.query(feat, k=1, workers=-1)
        for g in range(S):
            mask = (labels == g)
            if np.any(mask):
                centers[g] = feat[mask].mean(axis=0)

    tree = cKDTree(centers)
    dists, labels = tree.query(feat, k=1, workers=-1)

    guides = np.empty((S, target_K, 3), dtype=np.float64)
    counts = np.zeros(S, dtype=np.int64)
    radii_mm = np.zeros(S, dtype=np.float64)
    tip_spread_mm = np.zeros(S, dtype=np.float64)

    for g in range(S):
        idx = np.where(labels == g)[0]
        counts[g] = len(idx)
        if len(idx) == 0:
            guides[g] = all_pts[cand_idx[chosen[g]]]
            radii_mm[g] = 4.0
            tip_spread_mm[g] = 4.0
            continue
        # Core 40% closest to cluster center -> clean crisp spike centerline
        d_g = dists[idx]
        k_core = max(1, int(len(idx) * 0.40))
        core_idx = idx[np.argpartition(d_g, k_core - 1)[:k_core]]
        guides[g] = all_pts[core_idx].mean(axis=0)
        r_d = np.linalg.norm(all_pts[idx, 0, :] - guides[g, 0, :], axis=1) * 10.0  # cm -> mm
        t_d = np.linalg.norm(all_pts[idx, -1, :] - guides[g, -1, :], axis=1) * 10.0
        radii_mm[g] = float(np.clip(np.percentile(r_d, 75), 1.5, 14.0))
        tip_spread_mm[g] = float(np.percentile(t_d, 75))

    return GuideSelection(
        guides_cm=guides,
        member_counts=counts,
        clump_radii_mm=radii_mm,
        tip_spread_mm=tip_spread_mm,
    )


def discover_artist_spikes(
    chunks: List[np.ndarray],
    target_S: int = 400,
    target_K: int = 12,
    tip_radius_cm: float = 0.36,
    max_pull: int = 230,
    seed: int = 42,
) -> GuideSelection:
    """Discover true artist-sculpted spikes/locks via Tip-Affinity Clustering + Apex Extraction.

    General-purpose DAZ dForce -> GTA VI guide converter:
      1. Builds tip-affinity connected components (tips within `tip_radius_cm` AND roots within 3.5 cm)
         to recover exact discrete artist spikes without merging separate spikes or flattening curves.
      2. Splits mega-clusters proportionally in tip-emphasized 9D space to reach `target_S` guides
         (also handles smooth/sheet DAZ hair automatically when tip-graph forms large sheets).
      3. Orders guides by 9D FPS so ANY LOD prefix `[:S/2]`, `[:S/4]`, `[:S/8]` covers the whole scalp.
      4. Extracts APEX- & CURVATURE-PRESERVING guide curves (top-35% longest core strands near each
         spike's tip medoid, blended smoothly to exact cluster root centroid -> ZERO tip shortening!).
      5. Measures exact per-spike root spread (p85 mm -> A0[:,1]), monotonic tip pull curve (GFX+0x90..9F),
         and within-spike length variation (GFX+0x60..63).
    """
    resampled = [resample_strand_chunk(c, target_K) for c in chunks if len(c) > 0]
    all_pts = np.concatenate(resampled, axis=0)
    N, K, _ = all_pts.shape
    S_req = min(max(int(target_S), 16), N)
    roots = all_pts[:, 0, :]
    tips = all_pts[:, -1, :]
    mid_k = K // 2
    lens = np.linalg.norm(np.diff(all_pts, axis=1), axis=2).sum(axis=1)

    sub_step = max(1, N // 20000)
    sub_idx = np.arange(0, N, sub_step)
    sub_tips = tips[sub_idx]
    sub_roots = roots[sub_idx]
    M = len(sub_idx)

    tr = cKDTree(sub_tips)
    pairs = tr.query_pairs(tip_radius_cm)
    parent = np.arange(M, dtype=np.int32)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    max_r2 = 3.5 * 3.5
    for a, b in pairs:
        dr = sub_roots[a] - sub_roots[b]
        if dr[0] * dr[0] + dr[1] * dr[1] + dr[2] * dr[2] <= max_r2:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    for i in range(M):
        parent[i] = find(i)

    comp_members: Dict[int, List[int]] = {}
    for i, c in enumerate(parent):
        comp_members.setdefault(int(c), []).append(i)

    min_sz = max(5, M // (S_req * 3))
    major = [np.array(v, dtype=np.int32) for v in comp_members.values() if len(v) >= min_sz]
    major.sort(key=lambda arr: -len(arr))
    if not major:
        major = [np.arange(M, dtype=np.int32)]

    sub_feat = np.concatenate(
        [all_pts[sub_idx, 0, :] * 0.7, all_pts[sub_idx, mid_k, :] * 0.8, all_pts[sub_idx, -1, :] * 2.2],
        axis=1,
    )

    centers_list: List[np.ndarray] = []
    if len(major) >= S_req:
        for arr in major[:S_req]:
            centers_list.append(sub_feat[arr].mean(axis=0))
    else:
        extra = S_req - len(major)
        sizes = np.array([len(a) for a in major], dtype=np.float64)
        split_w = np.maximum(sizes - np.percentile(sizes, 40), 0.0)
        if split_w.sum() <= 0:
            split_w = sizes
        alloc = np.ones(len(major), dtype=np.int32)
        if extra > 0:
            raw_add = (split_w / split_w.sum()) * extra
            add_int = np.floor(raw_add).astype(np.int32)
            rem = extra - int(add_int.sum())
            if rem > 0:
                order = np.argsort(-(raw_add - add_int))
                add_int[order[:rem]] += 1
            alloc += add_int

        for arr, k_split in zip(major, alloc):
            f_arr = sub_feat[arr]
            if k_split <= 1 or len(arr) <= k_split:
                centers_list.append(f_arr.mean(axis=0))
            else:
                loc_c = [0]
                d2 = np.sum((f_arr - f_arr[0]) ** 2, axis=1)
                for _ in range(1, k_split):
                    nxt = int(np.argmax(d2))
                    loc_c.append(nxt)
                    np.minimum(d2, np.sum((f_arr - f_arr[nxt]) ** 2, axis=1), out=d2)
                sub_c = f_arr[loc_c].copy()
                for _ in range(2):
                    _, lab = cKDTree(sub_c).query(f_arr, k=1)
                    for j in range(k_split):
                        mk = lab == j
                        if np.any(mk):
                            sub_c[j] = f_arr[mk].mean(axis=0)
                for c_vec in sub_c:
                    centers_list.append(c_vec)

    centers = np.array(centers_list[:S_req], dtype=np.float64)
    S = len(centers)

    # Order centers by 9D FPS (crown first) for clean first-N LOD0..LOD3 hierarchy
    start = int(np.argmax(centers[:, 1]))
    fps_order = [start]
    min_d2 = np.sum((centers - centers[start]) ** 2, axis=1)
    for _ in range(1, S):
        nxt = int(np.argmax(min_d2))
        fps_order.append(nxt)
        np.minimum(min_d2, np.sum((centers - centers[nxt]) ** 2, axis=1), out=min_d2)
    centers = centers[fps_order]

    # Assign all source strands to nearest discovered spike + 1 refinement pass
    all_feat = np.concatenate(
        [all_pts[:, 0, :] * 0.7, all_pts[:, mid_k, :] * 0.8, all_pts[:, -1, :] * 2.2],
        axis=1,
    )
    _, labels = cKDTree(centers).query(all_feat, k=1, workers=-1)
    for g in range(S):
        mk = labels == g
        if np.any(mk):
            centers[g] = all_feat[mk].mean(axis=0)
    _, labels = cKDTree(centers).query(all_feat, k=1, workers=-1)

    guides = np.empty((S, K, 3), dtype=np.float64)
    counts = np.zeros(S, dtype=np.int64)
    root_radii_mm = np.zeros(S, dtype=np.float64)
    tip_radii_mm = np.zeros(S, dtype=np.float64)
    len_ratios: List[float] = []
    t_blend = np.linspace(0.0, 1.0, K)[:, None]
    w_root = np.clip(1.0 - t_blend / 0.30, 0.0, 1.0) ** 2.0

    for g in range(S):
        idx = np.where(labels == g)[0]
        counts[g] = len(idx)
        if len(idx) == 0:
            guides[g] = all_pts[0]
            root_radii_mm[g] = 6.0
            tip_radii_mm[g] = 4.0
            continue
        pts_g = all_pts[idx]
        lens_g = lens[idx]
        # Apex-preserving extraction: top-35% longest strands near spike's tip medoid
        l_thr = float(np.percentile(lens_g, 65))
        long_mask = lens_g >= l_thr
        pts_long = pts_g[long_mask] if int(long_mask.sum()) >= 3 else pts_g
        tip_med = np.median(pts_long[:, -1, :], axis=0)
        d_tip = np.linalg.norm(pts_long[:, -1, :] - tip_med, axis=1)
        k_core = max(1, int(len(pts_long) * 0.45))
        core = np.argpartition(d_tip, k_core - 1)[:k_core]
        guide_curve = pts_long[core].mean(axis=0)
        # Anchor root smoothly to exact cluster root centroid so root disk covers scalp evenly
        root_center = pts_g[:, 0, :].mean(axis=0)
        guide_curve = guide_curve + (root_center - guide_curve[0])[None, :] * w_root
        guides[g] = guide_curve

        r_d = np.linalg.norm(pts_g[:, 0, :] - guide_curve[0], axis=1) * 10.0
        t_d = np.linalg.norm(pts_g[:, -1, :] - guide_curve[-1], axis=1) * 10.0
        root_radii_mm[g] = float(np.clip(np.percentile(r_d, 85), 3.0, 14.0))
        tip_radii_mm[g] = float(np.percentile(t_d, 75))

        if len(lens_g) >= 5:
            l_p90 = float(np.percentile(lens_g, 90))
            l_p15 = float(np.percentile(lens_g, 15))
            if l_p90 > 0.5:
                len_ratios.append(float(np.clip(l_p15 / l_p90, 0.45, 0.95)))

    # Realistic feathery-sharp spike pull curve (0 at root -> max_pull ~230 at tip)
    t16 = np.linspace(0.0, 1.0, 16)
    pull_u8 = np.clip(np.round((t16 ** 1.25) * float(max_pull)), 0, 255).astype(np.uint8)
    pull_u8[0] = 0
    lowest_l = float(np.clip(np.median(len_ratios) if len_ratios else 0.78, 0.70, 0.90))

    return GuideSelection(
        guides_cm=guides,
        member_counts=counts,
        clump_radii_mm=root_radii_mm,
        tip_spread_mm=tip_radii_mm,
        pull_curve=pull_u8,
        length_var=(0.22, lowest_l),
    )


def select_ordered_guides(chunks: List[np.ndarray], target_S: int, target_K: int, seed: int = 42) -> np.ndarray:
    """Backward-compatible wrapper returning apex-preserving artist spike guides (S, target_K, 3) in DAZ cm."""
    return discover_artist_spikes(chunks, target_S=target_S, target_K=target_K, seed=seed).guides_cm


def select_multipiece_guides(
    chunks: List[np.ndarray],
    spike_S: int = 400,
    spike_K: int = 12,
    inner_S: int = 200,
    inner_K: int = 10,
    seed: int = 42,
) -> Tuple[GuideSelection, GuideSelection]:
    """Decompose ANY DAZ dForce groom into Rockstar's optimal 2-piece native architecture:
      - Piece 0 (Primary Sculptural Artist Spikes, `spike_S=400`, ct=1, D0=0, D4~42,000):
        Tip-affinity discovered, apex-preserving spikes with wide root disks + feathery-sharp pull!
      - Piece 1 (Soft Inner Scalp & Nape Base, `inner_S=200`, ct=0, trimmed 0.62x inside spikes):
        Eliminates all nape stripes & hairline scalp gaps while NEVER webbing outer spike air gaps!
    """
    spike_sel = discover_artist_spikes(chunks, target_S=spike_S, target_K=spike_K, tip_radius_cm=0.36, max_pull=230, seed=seed)

    resampled = [resample_strand_chunk(c, inner_K) for c in chunks if len(c) > 0]
    all_pts = np.concatenate(resampled, axis=0)
    lens_all = np.linalg.norm(np.diff(all_pts, axis=1), axis=2).sum(axis=1)
    short_pts = all_pts[lens_all <= float(np.percentile(lens_all, 55))]
    if len(short_pts) < max(inner_S * 3, 400):
        short_pts = all_pts
    inner_sel = select_clump_guides([short_pts], target_S=inner_S, target_K=inner_K, seed=seed + 57)
    return spike_sel, inner_sel


# ── Coordinate Alignment & Manual Adjustments ────────────────────────────────
def daz_cm_to_rage_m(pts_cm: np.ndarray, tf: HairTransform) -> np.ndarray:
    """Apply DAZ (cm, Y-up, +Z-fwd) -> RAGE9 (m, Z-up, -Y-fwd) + HairTransform."""
    # Base axis conversion: cm -> m, (x, -z, y)
    p = np.empty_like(pts_cm, dtype=np.float64)
    p[..., 0] = pts_cm[..., 0] * 0.01
    p[..., 1] = tf.flip_y_sign * pts_cm[..., 2] * 0.01
    p[..., 2] = pts_cm[..., 1] * 0.01

    # Pivot around root centroid for clean rotation & scale
    pivot = p[:, 0, :].mean(axis=0)
    rel = p - pivot

    # Apply scale
    s = np.asarray(tf.scale, dtype=np.float64)
    rel = rel * s

    # Apply Euler rotations (pitch=X, roll=Y, yaw=Z)
    rx, ry, rz = np.radians(tf.rot_deg)
    if abs(rx) > 1e-9 or abs(ry) > 1e-9 or abs(rz) > 1e-9:
        cx, sx_ = math.cos(rx), math.sin(rx)
        cy, sy_ = math.cos(ry), math.sin(ry)
        cz, sz_ = math.cos(rz), math.sin(rz)
        Rx = np.array([[1, 0, 0], [0, cx, -sx_], [0, sx_, cx]])
        Ry = np.array([[cy, 0, sy_], [0, 1, 0], [-sy_, 0, cy]])
        Rz = np.array([[cz, -sz_, 0], [sz_, cz, 0], [0, 0, 1]])
        R = Rz @ Ry @ Rx
        rel = rel @ R.T

    out = rel + pivot + np.asarray(tf.offset_mm, dtype=np.float64) * 0.001

    # Apply styling adjustments (length_scale, volume_puff, gravity_droop)
    roots = out[:, 0:1, :]
    K = out.shape[1]
    t = np.linspace(0.0, 1.0, K, dtype=np.float64)[None, :, None]

    if abs(tf.length_scale - 1.0) > 1e-6:
        out = roots + (out - roots) * tf.length_scale

    if abs(tf.volume_puff) > 1e-6:
        # Radial push outward from scalp center
        center = out[:, 0, :].mean(axis=0)
        center[2] -= 0.04
        rad = out[:, 0:1, :] - center
        rad = rad / np.maximum(np.linalg.norm(rad, axis=2, keepdims=True), 1e-6)
        out = out + rad * (tf.volume_puff * 0.001) * np.sqrt(t)

    if abs(tf.gravity_droop) > 1e-6:
        out[..., 2:3] -= (tf.gravity_droop * 0.001) * (t ** 1.5)

    if abs(tf.tip_flare) > 1e-6:
        center = out[:, 0, :].mean(axis=0)
        center[2] -= 0.04
        rad = out[:, 0:1, :] - center
        rad = rad / np.maximum(np.linalg.norm(rad, axis=2, keepdims=True), 1e-6)
        out = out + rad * (tf.tip_flare * 0.001) * (t ** 2.2)

    if abs(tf.curl_amp_mm) > 1e-6:
        S = out.shape[0]
        phase = (np.arange(S, dtype=np.float64) * 1.61803398875)[:, None] * 6.283185
        ang = t[0, :, 0][None, :] * tf.curl_freq * math.pi + phase
        amp = (tf.curl_amp_mm * 0.001) * (t[0, :, 0][None, :] ** 1.2)
        out[..., 0] += amp * np.sin(ang)
        out[..., 1] += amp * np.cos(ang)

    return out


def auto_fit_to_scalp(guides_cm: np.ndarray, scalp: ScalpSurface, base_tf: Optional[HairTransform] = None) -> HairTransform:
    """Automatically fit DAZ hair guides onto Jason's or Lucia's canonical scalp.

    Optimizes (tx, ty, tz, uniform_scale, pitch_deg) to minimize root-to-scalp
    distance while preserving natural head orientation.
    """
    tf = HairTransform() if base_tf is None else HairTransform(**base_tf.__dict__)
    roots_cm = guides_cm[:, 0, :]
    r_base = np.column_stack([roots_cm[:, 0], tf.flip_y_sign * roots_cm[:, 2], roots_cm[:, 1]]) * 0.01
    pivot = r_base.mean(axis=0)
    rel = r_base - pivot

    # Filter scalp vertices to the upper cranium/scalp dome (exclude nose/chin/neck)
    z_max = float(scalp.pos[:, 2].max())
    y_min = float(scalp.pos[:, 1].min())
    scalp_mask = (scalp.pos[:, 2] > z_max - 0.18) & (scalp.pos[:, 1] > y_min + 0.025)
    scalp_pts = scalp.pos[scalp_mask] if int(scalp_mask.sum()) > 200 else scalp.pos

    # Initial guess: match crown Z and scalp Y center
    dz0 = float(scalp_pts[:, 2].max() - r_base[:, 2].max())
    dy0 = float(np.median(scalp_pts[:, 1]) - np.median(r_base[:, 1]))

    tree = cKDTree(scalp_pts)
    sub = rel[::max(1, len(rel) // 400)]

    def loss(params: np.ndarray) -> float:
        tx, ty, tz, s, pitch_deg = params
        rx = math.radians(pitch_deg)
        cx, sx = math.cos(rx), math.sin(rx)
        Rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]])
        pts = (sub * s) @ Rx.T + pivot + np.array([tx, ty, tz])
        d, _ = tree.query(pts)
        # Mild regularizer toward scale=0.96, pitch=0
        reg = 1e-4 * ((s - 0.96) ** 2 + (pitch_deg / 15.0) ** 2)
        return float(np.mean(d ** 2)) + reg

    res = minimize(
        loss,
        x0=np.array([0.0, dy0, dz0, 0.95, 0.0]),
        method="Powell",
        bounds=[(-0.04, 0.04), (dy0 - 0.08, dy0 + 0.08), (dz0 - 0.08, dz0 + 0.08), (0.82, 1.15), (-20.0, 20.0)],
    )
    tx, ty, tz, s, pitch_deg = [float(x) for x in res.x]
    tf.offset_mm = (tx * 1000.0, ty * 1000.0, tz * 1000.0)
    tf.scale = (s, s, s)
    tf.rot_deg = (pitch_deg, 0.0, 0.0)
    return tf


# ── Exact Point-to-Triangle Scalp Binding (LOD0 & LOD1) ──────────────────────
def _closest_point_on_triangle(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Exact closest point on triangle (a, b, c) -> (closest_pt, barycentric (u,v,w))."""
    ab = b - a
    ac = c - a
    ap = p - a
    d1 = float(np.dot(ab, ap))
    d2 = float(np.dot(ac, ap))
    if d1 <= 0.0 and d2 <= 0.0:
        return a, np.array([1.0, 0.0, 0.0])

    bp = p - b
    d3 = float(np.dot(ab, bp))
    d4 = float(np.dot(ac, bp))
    if d3 >= 0.0 and d4 <= d3:
        return b, np.array([0.0, 1.0, 0.0])

    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        v = d1 / max(d1 - d3, 1e-12)
        return a + v * ab, np.array([1.0 - v, v, 0.0])

    cp = p - c
    d5 = float(np.dot(ab, cp))
    d6 = float(np.dot(ac, cp))
    if d6 >= 0.0 and d5 <= d6:
        return c, np.array([0.0, 0.0, 1.0])

    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / max(d2 - d6, 1e-12)
        return a + w * ac, np.array([1.0 - w, 0.0, w])

    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        w = (d4 - d3) / max((d4 - d3) + (d5 - d6), 1e-12)
        return b + w * (c - b), np.array([0.0, 1.0 - w, w])

    denom = 1.0 / max(va + vb + vc, 1e-12)
    v = vb * denom
    w = vc * denom
    u = 1.0 - v - w
    return a + ab * v + ac * w, np.array([u, v, w])


def _quantize_bary_255(bary: np.ndarray) -> np.ndarray:
    """Quantize non-negative barycentric (3,) to uint8 summing to exactly 255."""
    b = np.clip(bary, 0.0, 1.0)
    b = b / max(float(b.sum()), 1e-12)
    raw = b * 255.0
    q = np.floor(raw).astype(np.int32)
    rem = 255 - int(q.sum())
    if rem > 0:
        order = np.argsort(-(raw - q))
        for idx in order[:rem]:
            q[idx] += 1
    return q.astype(np.uint8)


def bind_roots_to_scalp(roots: np.ndarray, scalp: ScalpSurface, k_candidates: int = 16) -> Dict[str, np.ndarray]:
    """Project roots (S, 3) onto exact closest triangles on `scalp`.

    Returns:
      anchors:   (S, 3) float64 exact projected surface points
      canon_tri: (S, 3) uint16 canonical vertex IDs (for A6)
      bary_u8:   (S, 3) uint8 quantized barycentric weights summing to 255 (for A7)
      uv3:       (S, 2) float64 interpolated scalp UV3 (for A2)
      dist_mm:   (S,) float64 projection distance in mm
    """
    S = len(roots)
    _, cand = scalp.tri_tree.query(roots, k=k_candidates)
    if k_candidates == 1:
        cand = cand[:, None]

    anchors = np.empty((S, 3), dtype=np.float64)
    canon_tri = np.empty((S, 3), dtype=np.uint16)
    bary_u8 = np.empty((S, 3), dtype=np.uint8)
    uv3 = np.empty((S, 2), dtype=np.float64)
    dist_mm = np.empty(S, dtype=np.float64)

    for s in range(S):
        p = roots[s]
        best_d2 = float("inf")
        best_pt = None
        best_bary = None
        best_vs = None
        for ci in cand[s]:
            fi = scalp.valid_tri_indices[ci]
            vs = scalp.faces[fi]
            pt, bary = _closest_point_on_triangle(p, scalp.pos[vs[0]], scalp.pos[vs[1]], scalp.pos[vs[2]])
            d2 = float(np.sum((pt - p) ** 2))
            if d2 < best_d2:
                best_d2 = d2
                best_pt = pt
                best_bary = bary
                best_vs = vs
        q = _quantize_bary_255(best_bary)
        w = q.astype(np.float64) / 255.0
        anchors[s] = w @ scalp.pos[best_vs]
        canon_tri[s] = scalp.canon_ids[best_vs].astype(np.uint16)
        bary_u8[s] = q
        uv3[s] = w @ scalp.uv3[best_vs]
        dist_mm[s] = math.sqrt(best_d2) * 1000.0

    return {
        "anchors": anchors,
        "canon_tri": canon_tri,
        "bary_u8": bary_u8,
        "uv3": uv3,
        "dist_mm": dist_mm,
    }


# ── B4 Root Triangulation (Stereographic Delaunay + Coherence Mask) ──────────
def triangulate_roots_b4(
    roots: np.ndarray,
    max_edge_m: float = 0.038,
    pts_xyz: Optional[np.ndarray] = None,
    max_tip_div_m: float = 0.048,
    min_dir_cos: float = 0.35,
    return_coherence: bool = False,
):
    """Build clean non-degenerate B4 root triangles (T, 3) uint16 and A1 (S,) uint32.

    Projects roots onto a 2D crown-centered azimuthal/stereographic plane so the
    entire scalp unfolds without seams, runs 2D Delaunay, filters overly long
    bridging edges, and guarantees every guide has a valid A1 incident triangle.

    When `pts_xyz` (S, K, 3) and `return_coherence=True` are passed, also returns
    a boolean `(T,)` coherence mask identifying triangles whose 3 guides flow in
    the same spike/direction (False across hair parts, forehead bang gaps, or
    diverging spikes -> zero scattered webbing!).
    """
    S = len(roots)
    center = roots.mean(axis=0)
    center[2] -= 0.05  # shift slightly inside skull so all roots project outward
    v = roots - center
    v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-8)
    # Stereographic projection from south pole (0, 0, -1)
    denom = np.maximum(1.0 + v[:, 2], 0.08)
    uv = np.column_stack([v[:, 0] / denom, v[:, 1] / denom])

    tri = Delaunay(uv)
    simplices = tri.simplices.astype(np.int32)

    # Filter out overly long bridging triangles across face/neck opening
    p0 = roots[simplices[:, 0]]
    p1 = roots[simplices[:, 1]]
    p2 = roots[simplices[:, 2]]
    e01 = np.linalg.norm(p1 - p0, axis=1)
    e12 = np.linalg.norm(p2 - p1, axis=1)
    e20 = np.linalg.norm(p0 - p2, axis=1)
    max_e = np.maximum(np.maximum(e01, e12), e20)
    keep = max_e <= max_edge_m
    if int(keep.sum()) < max(1, S // 4):
        keep = max_e <= max(max_edge_m * 1.6, 0.060)
    if int(keep.sum()) < max(1, S // 4):
        keep = np.ones(len(simplices), dtype=bool)
    tris = simplices[keep].astype(np.uint16)

    # Assign each guide an incident triangle index in A1 (0 for any rare orphan, matching stock)
    a1 = np.zeros(S, dtype=np.uint32)
    for ti, (i0, i1, i2) in enumerate(tris):
        a1[i0] = ti
        a1[i1] = ti
        a1[i2] = ti

    if not return_coherence:
        return tris, a1

    if pts_xyz is None or len(tris) == 0:
        return tris, a1, np.ones(len(tris), dtype=bool)

    tips = pts_xyz[:, -1, :].astype(np.float64)
    dirs = tips - pts_xyz[:, 0, :].astype(np.float64)
    dirs = dirs / np.maximum(np.linalg.norm(dirs, axis=1, keepdims=True), 1e-8)

    t0, t1, t2 = tips[tris[:, 0]], tips[tris[:, 1]], tips[tris[:, 2]]
    max_t = np.maximum(
        np.linalg.norm(t1 - t0, axis=1),
        np.maximum(np.linalg.norm(t2 - t1, axis=1), np.linalg.norm(t0 - t2, axis=1)),
    )
    d0, d1, d2 = dirs[tris[:, 0]], dirs[tris[:, 1]], dirs[tris[:, 2]]
    min_c = np.minimum(
        np.einsum("ij,ij->i", d0, d1),
        np.minimum(np.einsum("ij,ij->i", d1, d2), np.einsum("ij,ij->i", d2, d0)),
    )
    coherent = (max_t <= max_tip_div_m) & (min_c >= min_dir_cos)
    if int(coherent.sum()) < max(1, len(tris) // 10):
        coherent = np.ones(len(tris), dtype=bool)
    return tris, a1, coherent


def _compute_density_allocations(
    S: int,
    tris: np.ndarray,
    coherent: np.ndarray,
    tf: HairTransform,
    member_counts: Optional[np.ndarray] = None,
    clump_radii_mm: Optional[np.ndarray] = None,
    lod_scale: float = 1.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, Optional[np.ndarray]]:
    """Compute true DAZ-density-weighted (a0_density, a0_radius_mm, b6_c0, b6_c1) for a LOD."""
    T = len(tris)
    total_target = max(400, int(round(tf.target_total_strands * lod_scale)))
    clump_ratio = float(np.clip(tf.clump_ratio, 0.0, 1.0))
    clump_target = int(round(total_target * clump_ratio))
    scatter_target = max(0, total_target - clump_target)

    # Per-guide weights from true DAZ cluster sizes (uniform fallback if not supplied)
    if member_counts is not None and len(member_counts) == S and float(np.sum(member_counts)) > 0:
        w_g = np.asarray(member_counts, dtype=np.float64)
    else:
        w_g = np.ones(S, dtype=np.float64)
    w_g = w_g / max(float(w_g.sum()), 1e-9)

    # Per-guide clump radius in mm (from measured DAZ cluster root spread, scaled slightly for LOD)
    if clump_radii_mm is not None and len(clump_radii_mm) == S:
        rad_arr = np.clip(np.round(np.asarray(clump_radii_mm, dtype=np.float64)), 2, 14).astype(np.uint8)
    else:
        rad_arr = np.full(S, int(np.clip(round(tf.clump_radius_mm), 2, 14)), dtype=np.uint8)

    # Per-guide clumped strand count A0[:,0] (for clump_type=1: sum(A0[:,0]) == gen_class1)
    a0_dens = np.clip(np.round(w_g * clump_target), 1, 240).astype(np.uint8)

    # Per-triangle scattered fill B6[:,0]:
    #   - If clump_ratio >= 0.99 (pure spike Piece 1): scatter_target == 0 -> B6[:,0] = 0
    #   - Otherwise (dense base Piece 0): coherent triangles get full DAZ-proportional density,
    #     while high-divergence triangles get gentle root coverage (20% weight) so there are ZERO bald scalp holes!
    soft_coh = np.where(coherent, 1.0, 0.22)
    tri_w = w_g[tris].mean(axis=1) * soft_coh
    tw_sum = float(tri_w.sum())
    if scatter_target > 0 and tw_sum > 1e-12:
        b6_c0 = np.clip(np.round((tri_w / tw_sum) * scatter_target), 1, 90).astype(np.uint8)
    else:
        b6_c0 = np.zeros(T, dtype=np.uint8)

    # For clump_type == 0/2, also build per-triangle b6_c1 proportional to DAZ density
    b6_c1 = None
    if tf.clump_type != 1:
        tri_w_all = w_g[tris].mean(axis=1)
        twa_sum = float(tri_w_all.sum())
        if twa_sum > 1e-12:
            b6_c1 = np.clip(np.round((tri_w_all / twa_sum) * clump_target), 1, 240).astype(np.uint8)
        else:
            b6_c1 = np.full(T, max(1, clump_target // max(T, 1)), dtype=np.uint8)

    return a0_dens, rad_arr, b6_c0, b6_c1


# ── End-to-End 4-LOD Compiler ────────────────────────────────────────────────
def build_strands_asset(
    guides_rage: np.ndarray,
    character: str,
    tf: HairTransform,
    name: str = "ak_sharp",
    member_counts: Optional[np.ndarray] = None,
    clump_radii_mm: Optional[np.ndarray] = None,
    pull_curve: Optional[np.ndarray] = None,
    length_var: Tuple[float, float] = (0.22, 0.78),
) -> Tuple[HS.StrandsAsset, Dict[str, float]]:
    """Bind aligned RAGE9 guides (S, K, 3) to Jason/Lucia LOD0 & LOD1 scalps and build StrandsAsset."""
    scalp0, scalp1 = load_gta_scalp(character)
    pts = guides_rage.copy()
    bind0 = bind_roots_to_scalp(pts[:, 0, :], scalp0)

    if tf.snap_roots:
        # Snap root onto exact LOD0 scalp surface while preserving strand shape
        delta = bind0["anchors"] - pts[:, 0, :]
        pts = pts + delta[:, None, :]

    bind1 = bind_roots_to_scalp(pts[:, 0, :], scalp1)
    tris, a1, coherent = triangulate_roots_b4(
        pts[:, 0, :],
        max_edge_m=tf.coherence_max_edge_m,
        pts_xyz=pts,
        max_tip_div_m=tf.coherence_tip_max_m,
        min_dir_cos=tf.coherence_min_dir_cos,
        return_coherence=True,
    )

    a0_dens, a0_rad, b6_c0, b6_c1 = _compute_density_allocations(
        len(pts), tris, coherent, tf,
        member_counts=member_counts,
        clump_radii_mm=clump_radii_mm,
        lod_scale=1.0,
    )

    who = "Jason" if character.lower().startswith("j") else "Lucia"
    preset = HS.PRESET_JASON_SCALP if who == "Jason" else HS.PRESET_LUCIA_SCALP

    asset = HS.StrandsAsset(
        points_xyz=pts.astype(np.float32),
        triangles=tris,
        guide_tri_idx=a1,
        scalp_uv=bind0["uv3"].astype(np.float32),
        scalp_faces_lod0=bind0["canon_tri"],
        scalp_faces_lod1=bind1["canon_tri"],
        scalp_bary_lod0=bind0["bary_u8"],
        scalp_bary_lod1=bind1["bary_u8"],
        density_per_tri=tf.density_per_tri,
        density_lod_div=tf.density_lod_div,
        strand_radius_mm=tf.strand_radius_mm,
        root_width_scale=tf.root_width_scale,
        tip_width_scale=tf.tip_width_scale,
        taper_power=tf.taper_power,
        clump_type=tf.clump_type,
        clump_radius_mm=tf.clump_radius_mm,
        frizz_amp_mm=tf.frizz_amp_mm,
        curl_freq=tf.curl_freq,
        frizz_freq=tf.frizz_freq,
        clump_strength=tf.clump_strength,
        pull_power=tf.pull_power,
        pull_curve=pull_curve,
        length_var=length_var,
        a0_density=a0_dens,
        a0_radius_mm=a0_rad,
        b6_c0=b6_c0,
        b6_c1=b6_c1,
        preset_hashes=preset,
        enable_simulation=tf.enable_simulation,
        w_scale=tf.w_scale if tf.enable_simulation else 0.05,
        mobility_tip=tf.mobility_tip,
        stiffness_root=tf.stiffness_root,
        stiffness_tip=tf.stiffness_tip,
        name=name,
    )
    asset.finalize_fields()

    # Measure final root-to-LOD0-anchor error after f16 quantization
    f16_roots = asset.points_xyz[:, 0, :].astype("<f2").astype(np.float64)
    final_err_mm = np.linalg.norm(f16_roots - bind0["anchors"], axis=1) * 1000.0
    metrics = {
        "S": int(asset.S),
        "T": int(asset.T),
        "K": int(asset.K),
        "coherent_tris": int(coherent.sum()),
        "coherent_pct": float(100.0 * coherent.mean()) if len(coherent) else 100.0,
        "pre_snap_lod0_med_mm": float(np.median(bind0["dist_mm"])),
        "pre_snap_lod0_p95_mm": float(np.quantile(bind0["dist_mm"], 0.95)),
        "post_snap_f16_med_mm": float(np.median(final_err_mm)),
        "post_snap_f16_max_mm": float(np.max(final_err_mm)),
        "lod1_bind_med_mm": float(np.median(bind1["dist_mm"])),
        "lod1_bind_p95_mm": float(np.quantile(bind1["dist_mm"], 0.95)),
    }
    return asset, metrics


def export_4lod_package(
    guides_rage: np.ndarray,
    character: str,
    tf: HairTransform,
    out_dir: Path,
    base_name: str = "ak_sharp_base",
    replace_target_hashes: Optional[Sequence[int]] = None,
    member_counts: Optional[np.ndarray] = None,
    clump_radii_mm: Optional[np.ndarray] = None,
    pull_curve: Optional[np.ndarray] = None,
    length_var: Tuple[float, float] = (0.22, 0.78),
) -> Dict[str, object]:
    """Compile and export a complete 4-LOD loose `.strands` RSC8 package + loader manifest.

    Enforces GTA VI's strict first-N prefix hierarchy across LOD0 -> LOD1 -> LOD2 -> LOD3
    for B5, A2, A6, A7, while rebuilding valid B4/A1 triangulation per LOD.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    who = "Jason" if character.lower().startswith("j") else "Lucia"
    rig_id = 0 if who == "Jason" else 1

    # Build LOD0 first (canonical snapped points + bindings)
    asset0, m0 = build_strands_asset(
        guides_rage, who, tf, name=base_name,
        member_counts=member_counts, clump_radii_mm=clump_radii_mm,
        pull_curve=pull_curve, length_var=length_var,
    )
    S0 = asset0.S
    lod_counts = [
        S0,
        max(16, S0 // 2),
        max(12, S0 // 4),
        max(8, S0 // 8),
    ]
    lod_scales = [1.0, 0.50, 0.25, 0.12]
    lod_suffixes = ["", "_lod1", "_lod2", "_lod3"]

    lod_reports = []
    manifest_lines = [
        f"# GTA VI Loose .strands Package ({who} / {base_name})",
        f"# Non-destructive Store 88 streaming (packs.rpf untouched)",
    ]

    for lod, (n_guides, l_scale, sfx) in enumerate(zip(lod_counts, lod_scales, lod_suffixes)):
        n_guides = min(n_guides, S0)
        if lod == 0:
            a_lod = asset0
        else:
            # Strict first-N prefix of LOD0 for B5, A2, A6, A7, B0, B1, B2, B3
            pts_sub = asset0.points_xyz[:n_guides]
            tris_sub, a1_sub, coh_sub = triangulate_roots_b4(
                pts_sub[:, 0, :].astype(np.float64),
                max_edge_m=tf.coherence_max_edge_m * (1.0 + 0.35 * lod),
                pts_xyz=pts_sub,
                max_tip_div_m=tf.coherence_tip_max_m * (1.0 + 0.25 * lod),
                min_dir_cos=tf.coherence_min_dir_cos,
                return_coherence=True,
            )
            mc_sub = member_counts[:n_guides] if member_counts is not None else None
            rad_sub = clump_radii_mm[:n_guides] if clump_radii_mm is not None else None
            a0_d_sub, a0_r_sub, b6_c0_sub, b6_c1_sub = _compute_density_allocations(
                n_guides, tris_sub, coh_sub, tf,
                member_counts=mc_sub, clump_radii_mm=rad_sub, lod_scale=l_scale,
            )
            a_lod = HS.StrandsAsset(
                points_xyz=pts_sub,
                triangles=tris_sub,
                guide_tri_idx=a1_sub,
                scalp_uv=asset0.scalp_uv[:n_guides],
                scalp_faces_lod0=asset0.scalp_faces_lod0[:n_guides],
                scalp_faces_lod1=asset0.scalp_faces_lod1[:n_guides],
                scalp_bary_lod0=asset0.scalp_bary_lod0[:n_guides],
                scalp_bary_lod1=asset0.scalp_bary_lod1[:n_guides],
                b0_lengths=asset0.b0_lengths[:n_guides],
                b5_w=asset0.b5_w[:n_guides],
                b1_physics=asset0.b1_physics[:n_guides] if asset0.b1_physics is not None else None,
                b2_rest=asset0.b2_rest[:n_guides] if asset0.b2_rest is not None else None,
                b3_bend=asset0.b3_bend[:n_guides] if asset0.b3_bend is not None else None,
                density_per_tri=max(1, tf.density_per_tri // (1 << min(lod, 2))),
                density_lod_div=tf.density_lod_div,
                strand_radius_mm=tf.strand_radius_mm * (1.0 + 0.12 * lod),
                root_width_scale=tf.root_width_scale,
                tip_width_scale=tf.tip_width_scale,
                taper_power=tf.taper_power,
                clump_type=tf.clump_type,
                clump_radius_mm=tf.clump_radius_mm,
                frizz_amp_mm=tf.frizz_amp_mm,
                curl_freq=tf.curl_freq,
                frizz_freq=tf.frizz_freq,
                clump_strength=tf.clump_strength,
                pull_power=tf.pull_power,
                pull_curve=pull_curve,
                length_var=length_var,
                a0_density=a0_d_sub,
                a0_radius_mm=a0_r_sub,
                b6_c0=b6_c0_sub,
                b6_c1=b6_c1_sub,
                preset_hashes=asset0.preset_hashes,
                enable_simulation=tf.enable_simulation,
                w_scale=tf.w_scale if tf.enable_simulation else 0.05,
                mobility_tip=tf.mobility_tip,
                stiffness_root=tf.stiffness_root,
                stiffness_tip=tf.stiffness_tip,
                name=f"{base_name}{sfx}",
            )
            a_lod.finalize_fields()

        fname = f"{base_name}{sfx}.strands"
        fpath = out_dir / fname
        info = HS.save_strands_rsc8(fpath, a_lod)
        name_hash = HS.murmurhash3_x64_h1(f"{base_name}{sfx}")
        info["lod"] = lod
        info["murmur64_hex"] = f"{name_hash:016X}"
        lod_reports.append(info)

        if replace_target_hashes and lod < len(replace_target_hashes):
            tgt = replace_target_hashes[lod]
            manifest_lines.append(f"replacet 88 {tgt:016X} {rig_id} {fname}")
        else:
            manifest_lines.append(f"# custom_asset 88 {name_hash:016X} {rig_id} {fname}")

    (out_dir / f"{base_name}_loader.txt").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
    summary = {
        "character": who,
        "base_name": base_name,
        "lod0_metrics": m0,
        "transform": tf.__dict__,
        "lods": lod_reports,
    }
    (out_dir / f"{base_name}_manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# ── Non-Destructive Barbershop Add-On Bundle Exporter (GTA VI 1.0.2.1) ───────
BARBER_SHOP_TYPES = {
    "Jason": 0x50D3744E,  # Barber (Jason)
    "Lucia": 0x1546FB62,  # Barber, hair and make-up (Lucia)
}

BARBER_CATEGORY_NODES = {
    "Standard":            0x9D468CD0,
    "Hairstyle / Special": 0x7A9FF002,
    "Magazine Styles":     0x84CD3221,
    "Signature":           0x67EC88AD,
}


def export_barbershop_addon_package(
    guides_rage: np.ndarray,
    character: str,
    tf: HairTransform,
    out_dir: Path,
    base_name: str = "ak_sharp_lucia",
    display_name: str = "AK Sharp",
    category: str = "Standard",
    price_usd: int = 250,
    member_counts: Optional[np.ndarray] = None,
    clump_radii_mm: Optional[np.ndarray] = None,
) -> Dict[str, object]:
    """Export a complete non-destructive GTA VI 1.0.2.1 Barbershop Add-On bundle.

    Writes 4-LOD RSC8 v0x6A `.strands` files + `addon_barbershop.json` descriptor
    for VISE Store-88 + KitStore + IDB runtime registration (zero `packs.rpf` edits).
    """
    summary = export_4lod_package(
        guides_rage, character, tf, out_dir, base_name=base_name,
        member_counts=member_counts, clump_radii_mm=clump_radii_mm,
    )
    who = "Jason" if character.lower().startswith("j") else "Lucia"
    kit_hash = HS.joaat(f"kit_{base_name}")
    label_hash = HS.joaat(f"HAIR_{base_name.upper()}")
    model_hash = HS.murmurhash3_x64_h1(f"{base_name}_full")
    shop_type = BARBER_SHOP_TYPES[who]
    cat_node = BARBER_CATEGORY_NODES.get(category, BARBER_CATEGORY_NODES["Standard"])

    addon = {
        "schema": "gtavi_barbershop_addon_v1",
        "game_build": "1.0.2.1",
        "non_destructive": True,
        "packs_rpf_modified": False,
        "character": who,
        "rig_id": 0 if who == "Jason" else 1,
        "display_name": display_name,
        "price_usd": int(price_usd),
        "shop": {
            "shop_type_hex": f"0x{shop_type:08X}",
            "category_name": category,
            "category_node_hex": f"0x{cat_node:08X}",
            "ui_label_type_hex": "0x1E32A1BB",
            "text_label_hash_hex": f"0x{label_hash:08X}",
        },
        "identity": {
            "base_name": base_name,
            "kit_hash_hex": f"0x{kit_hash:08X}",
            "model_hash_hex": f"0x{model_hash:016X}",
            "strands_lods": [
                {
                    "lod": lr["lod"],
                    "file": Path(lr["path"]).name,
                    "murmur64_hex": f"0x{lr['murmur64_hex']}",
                    "rsc8_bytes": lr["bytes"],
                    "rsc8_sha256": lr["rsc8_sha256"],
                }
                for lr in summary["lods"]
            ],
        },
        "ingame_hair_params": {
            "SYS_0xF0_strand_radius_mm": tf.strand_radius_mm,
            "SYS_0x124_root_width_scale": tf.root_width_scale,
            "SYS_0x125_tip_width_scale": tf.tip_width_scale,
            "SYS_0xFA_clump_radius_mm": tf.clump_radius_mm,
            "SYS_0xFC_frizz_amp_mm": tf.frizz_amp_mm,
            "SYS_0xFE_curl_freq": tf.curl_freq,
            "SYS_0x100_frizz_freq": tf.frizz_freq,
        },
        "vise_1021_runtime_hooks": {
            "store88_get_module": "0x55AEC90",
            "store88_set_object_handle": "0x5561790",
            "store88_set_resource_flag": "0x55AEC40",
            "raw_streamer": "0x7BC7FC0",
            "asset_registry_lookup": "0x257FE90",
            "model_data_strand_list": "0x694620",
            "strand_lods_lookup": "0x2BD1980",
            "kit_store_lookup": "0x65FB0",
            "idb_object_a_ptr": "0xABB9AA8",
            "idb_object_b_ptr": "0xABB75A0",
            "unlock_check": "0x2EC3CA0",
            "text_lookup": "0x037580D0",
        },
        "rollback": "Delete this addon folder from your VISE plugins directory. Zero original game archives are touched.",
    }
    addon_path = Path(out_dir) / "addon_barbershop.json"
    addon_path.write_text(json.dumps(addon, indent=2), encoding="utf-8")
    summary["addon_barbershop_json"] = str(addon_path)
    summary["addon"] = addon
    return summary
