"""Binary FBX 7400/7500+ loader for rigged 3D Roxy model with Blender skin weights."""

from __future__ import annotations

import math
import re
import struct
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# ---------------------------------------------------------------------------
# Parametric facial surface from model-scrap-v2/roxy.py (for procedural eyelids/mouth)
# ---------------------------------------------------------------------------

_ROXY_UNIT = 0.003

_RAW_PROFILE: tuple[tuple[float, float, float, float], ...] = (
    (255, 30, 20, 45),
    (284, 99, 4, 96),
    (340, 128, 0, 123),
    (391, 128, 0, 128),
    (438, 119, 0, 127),
    (465, 112, 0, 125),
    (489, 99, -4, 114),
    (508, 81, -12, 99),
    (525, 56, -21, 86),
    (542, 24, -36, 65),
    (549, 9, -46, 48),
    (551, 1, -55, 20),
)


def _mix_tuple(a: tuple[float, ...], b: tuple[float, ...], f: float) -> tuple[float, ...]:
    return tuple(x * (1.0 - f) + y * f for x, y in zip(a, b))


def _interp_profile(ps: tuple[tuple[float, float, float, float], ...], z: float) -> tuple[float, ...]:
    for p, q in zip(ps, ps[1:]):
        if z <= q[0]:
            return _mix_tuple(p, q, max(0.0, (z - p[0]) / (q[0] - p[0])))
    return ps[-1]


_PROFILE: list[tuple[float, ...]] = [
    tuple(
        sum(_interp_profile(_RAW_PROFILE, z + j)[i] for j in range(-8, 9)) / 17.0 if i else float(z)
        for i in range(4)
    )
    for z in range(255, 552)
]


def _face_y(x: float, z: float) -> float:
    idx = max(0, min(len(_PROFILE) - 1, round(z) - 255))
    _, w, y, d = _PROFILE[idx]
    return (
        y
        - d * math.sqrt(max(0.0, 1.0 - (x / w) ** 2))
        - 10.0 * math.exp(-((z - 460.0) / 9.0) ** 2 - (x / 8.0) ** 2)
    )


def _roxy_to_yup(x: float, y: float, z: float) -> np.ndarray:
    """Convert Roxy procedural coordinates to Y-up, +Z-forward world meters."""
    return np.array([x * _ROXY_UNIT, (2200.0 - z) * _ROXY_UNIT, -y * _ROXY_UNIT], dtype=np.float32)


def _compute_vertex_normals(pos: np.ndarray, indices: np.ndarray) -> np.ndarray:
    norms = np.zeros_like(pos, dtype=np.float32)
    tris = indices.reshape(-1, 3)
    v0 = pos[tris[:, 0]]
    v1 = pos[tris[:, 1]]
    v2 = pos[tris[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    np.add.at(norms, tris[:, 0], fn)
    np.add.at(norms, tris[:, 1], fn)
    np.add.at(norms, tris[:, 2], fn)
    lens = np.linalg.norm(norms, axis=1, keepdims=True)
    lens = np.where(lens < 1e-8, 1.0, lens)
    return (norms / lens).astype(np.float32)


def _build_grid_patch(xs: list[float], zs: list[float], y_offset: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    verts = np.array([_roxy_to_yup(x, _face_y(x, z) + y_offset, z) for z in zs for x in xs], dtype=np.float32)
    nx = len(xs)
    tris: list[tuple[int, int, int]] = []
    for i in range(len(zs) - 1):
        for j in range(nx - 1):
            a = i * nx + j
            tris.append((a, a + 1, a + nx + 1))
            tris.append((a, a + nx + 1, a + nx))
    idx = np.array(tris, dtype=np.uint32).ravel()
    norms = _compute_vertex_normals(verts, idx)
    # Ensure normals face +Z
    if norms[:, 2].mean() < 0.0:
        idx = idx.reshape(-1, 3)[:, ::-1].ravel().copy()
        norms = -norms
    return verts, norms, idx


def _build_tube_mesh(pts_r: list[tuple[float, float, float, float]], base_radius: float, ring_k: int = 8) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    centers = np.array([_roxy_to_yup(x, y, z) for x, y, z, _ in pts_r], dtype=np.float32)
    radii = np.array([r * base_radius * _ROXY_UNIT for _, _, _, r in pts_r], dtype=np.float32)
    n_pts = len(centers)

    rings: list[np.ndarray] = []
    ring_norms: list[np.ndarray] = []
    angles = np.linspace(0.0, 2.0 * math.pi, ring_k, endpoint=False, dtype=np.float32)
    cos_a = np.cos(angles)
    sin_a = np.sin(angles)

    ref_up = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    for i in range(n_pts):
        i0 = max(0, i - 1)
        i1 = min(n_pts - 1, i + 1)
        tang = centers[i1] - centers[i0]
        t_len = float(np.linalg.norm(tang))
        tang = tang / t_len if t_len > 1e-8 else np.array([1.0, 0.0, 0.0], dtype=np.float32)
        if abs(float(np.dot(tang, ref_up))) > 0.95:
            ref = np.array([0.0, 0.0, 1.0], dtype=np.float32)
        else:
            ref = ref_up
        side = np.cross(ref, tang)
        side /= max(1e-8, float(np.linalg.norm(side)))
        up = np.cross(tang, side)
        rad = radii[i]
        circle_n = cos_a[:, None] * side[None, :] + sin_a[:, None] * up[None, :]
        ring_norms.append(circle_n)
        rings.append(centers[i][None, :] + rad * circle_n)

    pos_list = list(rings)
    norm_list = list(ring_norms)
    # Add end cap centers
    c_start = centers[0][None, :]
    c_end = centers[-1][None, :]
    t_start = -(centers[1] - centers[0])
    t_start /= max(1e-8, float(np.linalg.norm(t_start)))
    t_end = centers[-1] - centers[-2]
    t_end /= max(1e-8, float(np.linalg.norm(t_end)))

    pos = np.vstack(pos_list + [c_start, c_end]).astype(np.float32)
    norms = np.vstack(norm_list + [t_start[None, :], t_end[None, :]]).astype(np.float32)

    tris: list[tuple[int, int, int]] = []
    for i in range(n_pts - 1):
        b0 = i * ring_k
        b1 = (i + 1) * ring_k
        for j in range(ring_k):
            jn = (j + 1) % ring_k
            tris.append((b0 + j, b0 + jn, b1 + jn))
            tris.append((b0 + j, b1 + jn, b1 + j))

    start_cap = n_pts * ring_k
    end_cap = start_cap + 1
    last_b = (n_pts - 1) * ring_k
    for j in range(ring_k):
        jn = (j + 1) % ring_k
        tris.append((start_cap, jn, j))
        tris.append((end_cap, last_b + j, last_b + jn))

    return pos, norms, np.array(tris, dtype=np.uint32).ravel()


# ---------------------------------------------------------------------------
# Binary FBX Parser
# ---------------------------------------------------------------------------

_ARRAY_DTYPES = {
    "f": np.dtype("<f4"),
    "d": np.dtype("<f8"),
    "l": np.dtype("<i8"),
    "i": np.dtype("<i4"),
    "b": np.dtype("u1"),
    "c": np.dtype("u1"),
}

_SKIP_TOP_LEVEL = frozenset({"FBXHeaderExtension", "FileId", "CreationTime", "Creator", "Documents", "References", "Definitions", "Takes"})


def _read_fbx_nodes(data: bytes) -> dict[str, tuple[list, list]]:
    if len(data) < 32 or not data.startswith(b"Kaydara FBX Binary  \x00"):
        raise ValueError("Not a valid binary FBX file")
    version = struct.unpack_from("<I", data, 23)[0]
    is64 = version >= 7500
    sentinel_len = 25 if is64 else 13
    sentinel = b"\x00" * sentinel_len

    pos = 27
    mv = memoryview(data)

    def read_prop():
        nonlocal pos
        t = chr(data[pos])
        pos += 1
        if t == "Y":
            v = struct.unpack_from("<h", data, pos)[0]
            pos += 2
            return v
        if t == "C":
            v = data[pos] != 0
            pos += 1
            return v
        if t == "I":
            v = struct.unpack_from("<i", data, pos)[0]
            pos += 4
            return v
        if t == "F":
            v = struct.unpack_from("<f", data, pos)[0]
            pos += 4
            return v
        if t == "D":
            v = struct.unpack_from("<d", data, pos)[0]
            pos += 8
            return v
        if t == "L":
            v = struct.unpack_from("<q", data, pos)[0]
            pos += 8
            return v
        if t == "S":
            ln = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            s = data[pos : pos + ln].decode("utf-8", errors="replace").replace("\x00\x01", "::")
            pos += ln
            return s
        if t == "R":
            ln = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            raw = bytes(mv[pos : pos + ln])
            pos += ln
            return raw
        if t in _ARRAY_DTYPES:
            arr_len, enc, comp_len = struct.unpack_from("<III", data, pos)
            pos += 12
            payload = mv[pos : pos + comp_len]
            pos += comp_len
            return (t, arr_len, enc, payload)
        raise ValueError(f"Unsupported FBX property type {t!r} at {pos}")

    def read_node(skip_children: bool = False):
        nonlocal pos
        if is64:
            end_off, num_props, _prop_list_len = struct.unpack_from("<QQQ", data, pos)
            pos += 24
        else:
            end_off, num_props, _prop_list_len = struct.unpack_from("<III", data, pos)
            pos += 12
        name_len = data[pos]
        pos += 1
        if end_off == 0:
            return None
        name = data[pos : pos + name_len].decode("utf-8", errors="replace")
        pos += name_len

        if skip_children or name in _SKIP_TOP_LEVEL:
            pos = end_off
            return (name, [], [])

        props = [read_prop() for _ in range(num_props)]
        children = []
        while pos < end_off:
            if pos + sentinel_len <= end_off and mv[pos : pos + sentinel_len] == sentinel:
                pos += sentinel_len
                break
            ch = read_node(skip_children=(name == "Objects" and False))
            if ch is None:
                break
            children.append(ch)
        pos = end_off
        return (name, props, children)

    top: dict[str, tuple[list, list]] = {}
    limit = len(data) - 16
    while pos < limit:
        node = read_node()
        if node is None:
            break
        top[node[0]] = (node[1], node[2])
    return top


def _decode_arr(arr_tuple: tuple[str, int, int, memoryview]) -> np.ndarray:
    t, arr_len, enc, payload = arr_tuple
    dt = _ARRAY_DTYPES[t]
    if enc == 1:
        raw = zlib.decompress(payload)
        return np.frombuffer(raw, dtype=dt, count=arr_len)
    return np.frombuffer(payload, dtype=dt, count=arr_len)


def _euler_xyz_mat3(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx = math.radians(rx_deg)
    ry = math.radians(ry_deg)
    rz = math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    return np.array(
        [
            [cy * cz, cz * sy * sx - cx * sz, cx * cz * sy + sx * sz],
            [cy * sz, cx * cz + sy * sx * sz, cx * sy * sz - cz * sx],
            [-sy, cy * sx, cx * cy],
        ],
        dtype=np.float64,
    )


def _fbx_local_mat4(props: dict[str, tuple]) -> np.ndarray:
    m = np.eye(4, dtype=np.float64)
    r_pre = props.get("PreRotation")
    r_lcl = props.get("Lcl Rotation")
    s_lcl = props.get("Lcl Scaling")
    t_lcl = props.get("Lcl Translation")

    rot = _euler_xyz_mat3(*(float(v) for v in r_lcl[:3])) if r_lcl is not None else np.eye(3, dtype=np.float64)
    if r_pre is not None:
        rot = _euler_xyz_mat3(*(float(v) for v in r_pre[:3])) @ rot
    if s_lcl is not None:
        scl = np.diag([float(s_lcl[0]), float(s_lcl[1]), float(s_lcl[2])])
        m[:3, :3] = rot @ scl
    else:
        m[:3, :3] = rot
    if t_lcl is not None:
        m[0, 3] = float(t_lcl[0])
        m[1, 3] = float(t_lcl[1])
        m[2, 3] = float(t_lcl[2])
    return m


# ---------------------------------------------------------------------------
# Fast Polygon Triangulation & Attribute Expansion
# ---------------------------------------------------------------------------

def _triangulate_fbx_geometry(
    verts: np.ndarray,
    pvi: np.ndarray,
    norms_arr: np.ndarray | None,
    norms_idx: np.ndarray | None,
    norm_mapping: str,
    norm_ref: str,
    cols_arr: np.ndarray | None,
    cols_idx: np.ndarray | None,
    col_mapping: str,
    col_ref: str,
    poly_mats: np.ndarray | None,
    mat_mapping: str,
    uvs_arr: np.ndarray | None = None,
    uvs_idx: np.ndarray | None = None,
    uv_mapping: str = "ByPolygonVertex",
    uv_ref: str = "Direct",
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Triangulate FBX polygons and return `(pos, norm, col, uv, orig_v_idx, tri_indices, tri_mat_slot)`."""
    n_pv = len(pvi)
    poly_ends = np.flatnonzero(pvi < 0)
    n_polys = len(poly_ends)
    if n_polys == 0:
        empty_f3 = np.zeros((0, 3), dtype=np.float32)
        return (
            empty_f3,
            empty_f3,
            np.zeros((0, 4), dtype=np.float32),
            np.zeros((0, 2), dtype=np.float32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.uint32),
            np.zeros(0, dtype=np.int32),
        )

    poly_starts = np.empty(n_polys, dtype=np.int32)
    poly_starts[0] = 0
    if n_polys > 1:
        poly_starts[1:] = poly_ends[:-1] + 1
    poly_sizes = poly_ends - poly_starts + 1

    pv_vert = pvi.copy()
    pv_vert[poly_ends] = -pv_vert[poly_ends] - 1

    # Resolve per-polygon-vertex normal vector & color vector
    if norms_arr is not None and len(norms_arr) > 0:
        if norm_mapping == "ByPolygonVertex":
            if norm_ref == "IndexToDirect" and norms_idx is not None:
                pv_norm = norms_arr[norms_idx]
            else:
                pv_norm = norms_arr[:n_pv]
        else:  # ByVertice
            if norm_ref == "IndexToDirect" and norms_idx is not None:
                v_norm = norms_arr[norms_idx]
            else:
                v_norm = norms_arr
            pv_norm = v_norm[pv_vert]
    else:
        pv_norm = None

    if cols_arr is not None and len(cols_arr) > 0:
        if col_mapping == "ByPolygonVertex":
            if col_ref == "IndexToDirect" and cols_idx is not None:
                pv_col = cols_arr[cols_idx]
            else:
                pv_col = cols_arr[:n_pv]
        else:
            if col_ref == "IndexToDirect" and cols_idx is not None:
                v_col = cols_arr[cols_idx]
            else:
                v_col = cols_arr
            pv_col = v_col[pv_vert]
    else:
        pv_col = None

    if uvs_arr is not None and len(uvs_arr) > 0:
        if uv_mapping == "ByPolygonVertex":
            if uv_ref == "IndexToDirect" and uvs_idx is not None:
                pv_uv = uvs_arr[uvs_idx]
            else:
                pv_uv = uvs_arr[:n_pv]
        else:  # ByVertice
            if uv_ref == "IndexToDirect" and uvs_idx is not None:
                v_uv = uvs_arr[uvs_idx]
            else:
                v_uv = uvs_arr
            pv_uv = v_uv[pv_vert]
    else:
        pv_uv = None

    # Build fan triangle corner lists (in polygon-vertex index space [0..n_pv))
    tri_parts: list[np.ndarray] = []
    mat_parts: list[np.ndarray] = []

    is_tri = poly_sizes == 3
    if np.any(is_tri):
        s3 = poly_starts[is_tri]
        tri_parts.append(np.column_stack([s3, s3 + 1, s3 + 2]))
        if mat_mapping == "ByPolygon" and poly_mats is not None:
            mat_parts.append(poly_mats[is_tri])
        else:
            mat_parts.append(np.zeros(len(s3), dtype=np.int32))

    is_quad = poly_sizes == 4
    if np.any(is_quad):
        s4 = poly_starts[is_quad]
        t4_a = np.column_stack([s4, s4 + 1, s4 + 2])
        t4_b = np.column_stack([s4, s4 + 2, s4 + 3])
        tri_parts.append(t4_a)
        tri_parts.append(t4_b)
        if mat_mapping == "ByPolygon" and poly_mats is not None:
            qm = poly_mats[is_quad]
            mat_parts.append(qm)
            mat_parts.append(qm)
        else:
            zm = np.zeros(len(s4), dtype=np.int32)
            mat_parts.append(zm)
            mat_parts.append(zm)

    is_ngon = poly_sizes > 4
    if np.any(is_ngon):
        ng_idxs = np.flatnonzero(is_ngon)
        ng_tris: list[tuple[int, int, int]] = []
        ng_mats: list[int] = []
        for pi in ng_idxs:
            st = int(poly_starts[pi])
            sz = int(poly_sizes[pi])
            m_slot = int(poly_mats[pi]) if (mat_mapping == "ByPolygon" and poly_mats is not None) else 0
            for k in range(1, sz - 1):
                ng_tris.append((st, st + k, st + k + 1))
                ng_mats.append(m_slot)
        if ng_tris:
            tri_parts.append(np.array(ng_tris, dtype=np.int32))
            mat_parts.append(np.array(ng_mats, dtype=np.int32))

    tri_pv = np.vstack(tri_parts).astype(np.int32)
    tri_mats = np.concatenate(mat_parts).astype(np.int32)

    # Fast path when normals are ByVertice and there are no vertex colors or UVs: keep original vertex indexing
    if norm_mapping == "ByVertice" and pv_col is None and pv_uv is None and norms_arr is not None:
        tri_v = pv_vert[tri_pv].astype(np.uint32)
        if norm_ref == "IndexToDirect" and norms_idx is not None:
            out_norm = norms_arr[norms_idx].astype(np.float32)
        else:
            out_norm = norms_arr[: len(verts)].astype(np.float32)
        out_col = np.ones((len(verts), 4), dtype=np.float32)
        out_uv = np.zeros((len(verts), 2), dtype=np.float32)
        orig_v = np.arange(len(verts), dtype=np.int32)
        return verts.astype(np.float32), out_norm, out_col, out_uv, orig_v, tri_v.ravel(), tri_mats

    # Deduplicate polygon-vertex entries for crisp edges, UVs & compact GPU buffers
    flat_pv = tri_pv.ravel()
    used_pv, inv_tri = np.unique(flat_pv, return_inverse=True)
    u_vert = pv_vert[used_pv].astype(np.int32)
    u_pos = verts[u_vert].astype(np.float32)

    if pv_norm is not None:
        u_norm = pv_norm[used_pv].astype(np.float32)
    else:
        u_norm = _compute_vertex_normals(u_pos, inv_tri.astype(np.uint32))

    if pv_col is not None:
        u_col = pv_col[used_pv].astype(np.float32)
        if u_col.shape[1] == 3:
            u_col = np.hstack([u_col, np.ones((len(u_col), 1), dtype=np.float32)])
        else:
            u_col = u_col.copy()
        # Blender FBX exporter encodes Paint vertex color attributes in sRGB; convert RGB to linear for our linear/ACES shader
        rgb = np.clip(u_col[:, :3], 0.0, 1.0)
        u_col[:, :3] = np.where(rgb <= 0.04045, rgb / 12.92, np.power((rgb + 0.055) / 1.055, 2.4)).astype(np.float32)
    else:
        u_col = np.ones((len(u_pos), 4), dtype=np.float32)

    if pv_uv is not None:
        u_uv = pv_uv[used_pv].astype(np.float32)
    else:
        u_uv = np.zeros((len(u_pos), 2), dtype=np.float32)

    return u_pos, u_norm, u_col, u_uv, u_vert, inv_tri.astype(np.uint32), tri_mats


# ---------------------------------------------------------------------------
# Public Loaded Model Data Structures
# ---------------------------------------------------------------------------

@dataclass
class LoadedMaterial:
    name: str
    base_color: tuple[float, float, float, float]
    roughness: float
    metallic: float
    emissive: tuple[float, float, float]
    is_emissive: bool
    base_color_tex: Path | None = None
    normal_tex: Path | None = None
    roughness_tex: Path | None = None
    metallic_tex: Path | None = None


@dataclass
class LoadedPrimitive:
    pos: np.ndarray  # (N, 3) float32 world bind meters
    norm: np.ndarray  # (N, 3) float32 world normal
    col: np.ndarray  # (N, 4) float32 RGBA
    joints: np.ndarray  # (N, 4) float32 bone indices
    weights: np.ndarray  # (N, 4) float32 bone weights
    indices: np.ndarray  # (3*T,) uint32
    material_idx: int
    is_face: bool = False
    uv: np.ndarray | None = None  # (N, 2) float32 UV coordinates
    face_data: np.ndarray | None = None  # (N, 4) float32 [eye_zone, mouth_mask, mouth_z_delta, blush_zone]


@dataclass
class LoadedFacialPart:
    name: str
    pivot_rel_head: tuple[float, float, float]  # local translation relative to head bone
    primitives: list[LoadedPrimitive]  # vertices in pivot-local space


@dataclass
class LoadedFBXModel:
    bone_specs: tuple[tuple[str, str | None, tuple[float, float, float], tuple[float, float, float]], ...]
    materials: list[LoadedMaterial]
    body_primitives: list[LoadedPrimitive]
    eye_open_primitives: dict[str, list[LoadedPrimitive]]
    facial_parts: dict[str, LoadedFacialPart]
    part_anchors: dict[str, tuple[float, float, float]]  # key world centroids for hit testing
    has_tripo_face: bool = False
    head_origin: tuple[float, float, float] = (0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# Semantic Classification for Roxy_Rigged2.fbx
# ---------------------------------------------------------------------------

# Maps Blender / Mixamo FBX bone name -> canonical VRM/app bone name
FBX_BONE_TO_CANON: dict[str, str] = {
    "root": "root",
    "hips": "hips",
    "spine": "spine",
    "chest": "chest",
    "neck": "neck",
    "head": "head",
    "shoulder.L": "leftShoulder",
    "upper_arm.L": "leftUpperArm",
    "forearm.L": "leftLowerArm",
    "hand.L": "leftHand",
    "shoulder.R": "rightShoulder",
    "upper_arm.R": "rightUpperArm",
    "forearm.R": "rightLowerArm",
    "hand.R": "rightHand",
    "thigh.L": "leftUpperLeg",
    "shin.L": "leftLowerLeg",
    "foot.L": "leftFoot",
    "toe.L": "leftToes",
    "thigh.R": "rightUpperLeg",
    "shin.R": "rightLowerLeg",
    "foot.R": "rightFoot",
    "toe.R": "rightToes",
    # Mixamo rig bone names
    "mixamorig:Hips": "hips",
    "mixamorig:Spine": "spine",
    "mixamorig:Spine1": "spine1",
    "mixamorig:Spine2": "chest",
    "mixamorig:Neck": "neck",
    "mixamorig:Head": "head",
    "mixamorig:LeftShoulder": "leftShoulder",
    "mixamorig:LeftArm": "leftUpperArm",
    "mixamorig:LeftForeArm": "leftLowerArm",
    "mixamorig:LeftHand": "leftHand",
    "mixamorig:RightShoulder": "rightShoulder",
    "mixamorig:RightArm": "rightUpperArm",
    "mixamorig:RightForeArm": "rightLowerArm",
    "mixamorig:RightHand": "rightHand",
    "mixamorig:LeftUpLeg": "leftUpperLeg",
    "mixamorig:LeftLeg": "leftLowerLeg",
    "mixamorig:LeftFoot": "leftFoot",
    "mixamorig:LeftToeBase": "leftToes",
    "mixamorig:RightUpLeg": "rightUpperLeg",
    "mixamorig:RightLeg": "rightLowerLeg",
    "mixamorig:RightFoot": "rightFoot",
    "mixamorig:RightToeBase": "rightToes",
}

_EYE_LEFT_OPEN_MESHES = frozenset({"Sclera", "Liner", "Liner.001", "Liner.002", "Liner.003", "Liner.005"})
_EYE_RIGHT_OPEN_MESHES = frozenset({"Sclera.001", "Liner.009", "Liner.010", "Liner.011", "Liner.012", "Liner.014"})
_IRIS_LEFT_MESHES = frozenset({"Amber", "Pupil", "Reflex", "Reflex.001", "Reflex.002", "Reflex.003", "Reflex.004"})
_IRIS_RIGHT_MESHES = frozenset({"Amber.001", "Pupil.001", "Reflex.005", "Reflex.006", "Reflex.007", "Reflex.008", "Reflex.009"})
_MOUTH_OPEN_MESHES = frozenset({"Open smile", "Tongue", "Teeth", "Lip"})

_PIGTAIL_RIGHT_MESHES = frozenset(f"Curl.{i:03d}" for i in range(11, 19))  # -X (viewer's left)
_PIGTAIL_LEFT_MESHES = frozenset(f"Curl.{i:03d}" for i in range(30, 38))   # +X (viewer's right)

_TOAST_BAG_BASES = frozenset({"D ring", "Link", "Lunchbox", "Crust", "Toast", "Screen", "Pixel", "Crumb"})
_BAGUETTE_BASES = frozenset({"Baguette", "Charging strip", "Clasp", "Rim", "Scabbard", "Score", "Tether"})
_SKIRT_BASES = frozenset({"Fold", "Knife pleat"})


def _base_name(name: str) -> str:
    return re.sub(r"\.\d{3}$", "", name)


def _smoothstep_arr(x: np.ndarray, edge0: float, edge1: float) -> np.ndarray:
    if abs(edge1 - edge0) < 1e-8:
        return (x >= edge1).astype(np.float32)
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return (t * t * (3.0 - 2.0 * t)).astype(np.float32)


def _merge_primitives(raw_list: list[tuple[LoadedPrimitive, ...]] | list[LoadedPrimitive]) -> list[LoadedPrimitive]:
    """Batch primitives with matching `(material_idx, is_face)` into single GPU buffers."""
    buckets: dict[tuple[int, bool], list[LoadedPrimitive]] = defaultdict(list)
    for p in raw_list:
        buckets[(p.material_idx, p.is_face)].append(p)

    merged: list[LoadedPrimitive] = []
    for (mat_idx, is_face), group in buckets.items():
        if len(group) == 1:
            merged.append(group[0])
            continue
        pos_l, norm_l, col_l, uv_l, fd_l, j_l, w_l, idx_l = [], [], [], [], [], [], [], []
        v_off = 0
        for p in group:
            pos_l.append(p.pos)
            norm_l.append(p.norm)
            col_l.append(p.col)
            uv_l.append(p.uv if p.uv is not None else np.zeros((len(p.pos), 2), dtype=np.float32))
            fd_l.append(p.face_data if p.face_data is not None else np.zeros((len(p.pos), 4), dtype=np.float32))
            j_l.append(p.joints)
            w_l.append(p.weights)
            idx_l.append(p.indices + v_off)
            v_off += len(p.pos)
        merged.append(
            LoadedPrimitive(
                pos=np.vstack(pos_l),
                norm=np.vstack(norm_l),
                col=np.vstack(col_l),
                joints=np.vstack(j_l),
                weights=np.vstack(w_l),
                indices=np.concatenate(idx_l).astype(np.uint32),
                material_idx=mat_idx,
                is_face=is_face,
                uv=np.vstack(uv_l),
                face_data=np.vstack(fd_l),
            )
        )
    return merged


def _build_procedural_facial_parts(
    head_pos: tuple[float, float, float],
    mat_index_by_name: dict[str, int],
    face_pos: np.ndarray | None = None,
    face_col: np.ndarray | None = None,
) -> dict[str, LoadedFacialPart]:
    """Synthesize eyelid blink patches, happy ^ ^ eyes, and closed mouth matching Roxy's face surface."""
    skin_mat = mat_index_by_name.get("Airbrush • blush", mat_index_by_name.get("Peach porcelain", 0))
    ink_mat = mat_index_by_name.get("Espresso", 0)

    def _sample_face_colors(pos: np.ndarray) -> np.ndarray:
        n = len(pos)
        if face_pos is None or face_col is None or len(face_pos) == 0:
            return np.ones((n, 4), dtype=np.float32)
        # Match nearest front-facing skin vertex colors so mid-blink eyelids blend seamlessly
        diffs = pos[:, None, :] - face_pos[None, :, :]
        d2 = np.sum(diffs * diffs, axis=2)
        nearest = np.argmin(d2, axis=1)
        return face_col[nearest].astype(np.float32, copy=True)

    def _make_prim(
        pos: np.ndarray,
        norm: np.ndarray,
        idx: np.ndarray,
        pivot: np.ndarray,
        mat_idx: int,
        col: np.ndarray | None = None,
    ) -> LoadedPrimitive:
        n = len(pos)
        return LoadedPrimitive(
            pos=(pos - pivot[None, :]).astype(np.float32),
            norm=norm.astype(np.float32),
            col=col if col is not None else np.ones((n, 4), dtype=np.float32),
            joints=np.zeros((n, 4), dtype=np.float32),
            weights=np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (n, 1)),
            indices=idx.astype(np.uint32),
            material_idx=mat_idx,
            is_face=False,
        )

    hx, hy, hz = head_pos
    parts: dict[str, LoadedFacialPart] = {}

    for side, patch_key, lash_key in (
        (-1, "part_eyelid_patch_left", "part_eyelid_left"),
        (1, "part_eyelid_patch_right", "part_eyelid_right"),
    ):
        pivot = _roxy_to_yup(side * 56.0, _face_y(side * 56.0, 397.0) - 2.4, 397.0)
        xs = [side * (26.0 + (99.0 - 26.0) * j / 14.0) for j in range(15)]
        zs = [397.0 + (457.0 - 397.0) * i / 10.0 for i in range(11)]
        p_pos, p_norm, p_idx = _build_grid_patch(xs, zs, -7.8)
        p_col = _sample_face_colors(p_pos)
        parts[patch_key] = LoadedFacialPart(
            name=patch_key,
            pivot_rel_head=(float(pivot[0] - hx), float(pivot[1] - hy), float(pivot[2] - hz)),
            primitives=[_make_prim(p_pos, p_norm, p_idx, pivot, skin_mat, col=p_col)],
        )

        lash_pts = []
        for j in range(7):
            u = j / 6.0
            x = side * (29.0 + (95.0 - 29.0) * u)
            z = 454.0 - 5.0 * math.sin(u * math.pi)
            r = 0.55 + 0.65 * math.sin(u * math.pi)
            lash_pts.append((x, _face_y(x, z) - 2.4, z, r))
        l_pos, l_norm, l_idx = _build_tube_mesh(lash_pts, 3.8)
        parts[lash_key] = LoadedFacialPart(
            name=lash_key,
            pivot_rel_head=(float(pivot[0] - hx), float(pivot[1] - hy), float(pivot[2] - hz)),
            primitives=[_make_prim(l_pos, l_norm, l_idx, pivot, ink_mat)],
        )

    for side, key in ((-1, "part_eye_happy_left"), (1, "part_eye_happy_right")):
        pivot = _roxy_to_yup(side * 56.0, _face_y(side * 56.0, 425.0) - 2.4, 425.0)
        arc_pts = []
        for j in range(9):
            u = j / 8.0
            x = side * (30.0 + (94.0 - 30.0) * u)
            z = 432.0 - 20.0 * (math.sin(u * math.pi) ** 0.85)
            r = 0.45 + 0.85 * math.sin(u * math.pi)
            arc_pts.append((x, _face_y(x, z) - 2.4, z, r))
        a_pos, a_norm, a_idx = _build_tube_mesh(arc_pts, 4.4)
        parts[key] = LoadedFacialPart(
            name=key,
            pivot_rel_head=(float(pivot[0] - hx), float(pivot[1] - hy), float(pivot[2] - hz)),
            primitives=[_make_prim(a_pos, a_norm, a_idx, pivot, ink_mat)],
        )

    m_pivot = np.array([0.0, 5.12, 0.35], dtype=np.float32)
    m_pts = []
    for j in range(9):
        u = j / 8.0
        x = -26.0 + 52.0 * u
        z = 493.0 + 6.5 * math.sin(u * math.pi)
        r = 0.35 + 0.65 * math.sin(u * math.pi)
        m_pts.append((x, _face_y(x, z) - 5.2, z, r))
    mp, mn, mi = _build_tube_mesh(m_pts, 2.1)
    parts["part_mouth_closed"] = LoadedFacialPart(
        name="part_mouth_closed",
        pivot_rel_head=(float(m_pivot[0] - hx), float(m_pivot[1] - hy), float(m_pivot[2] - hz)),
        primitives=[_make_prim(mp, mn, mi, m_pivot, ink_mat)],
    )
    return parts


def _annotate_tripo_face(prim: LoadedPrimitive, head_pos: tuple[float, float, float]) -> None:
    """Compute per-vertex eye/mouth/blush weights & mouth-closing Z morph for a unified Tripo face mesh."""
    rel = prim.pos - np.array(head_pos, dtype=np.float32)[None, :]
    n_verts = len(rel)
    fd = np.zeros((n_verts, 4), dtype=np.float32)

    # 1) Front eye/face mask (allows fast shader branch on face front only)
    eye_region = (rel[:, 2] > 0.25) & (rel[:, 1] > 0.06) & (rel[:, 1] < 0.29) & (rel[:, 0] > -0.32) & (rel[:, 0] < 0.26)
    fd[eye_region, 0] = 1.0

    # 2) Mouth cavity mask + smooth Z target interpolated from surrounding lip/chin skin rim
    mx, my = -0.035, -0.046
    dx_m = (rel[:, 0] - mx) / 0.104
    dy_m = (rel[:, 1] - my) / 0.066
    r_m = np.hypot(dx_m, dy_m)

    rim_mask = (r_m >= 1.12) & (r_m <= 1.58) & (rel[:, 2] > 0.28)
    in_mask = (r_m < 1.12) & (rel[:, 2] > 0.22)
    if np.any(rim_mask) and np.any(in_mask):
        xr = rel[rim_mask, 0][None, :]
        yr = rel[rim_mask, 1][None, :]
        zr = rel[rim_mask, 2][None, :]
        xi = rel[in_mask, 0][:, None]
        yi = rel[in_mask, 1][:, None]
        dist2 = (xr - xi) ** 2 + (yr - yi) ** 2 + 1e-4
        w = 1.0 / (dist2 * np.sqrt(dist2))
        z_target = (w * zr).sum(axis=1) / w.sum(axis=1)
        fade = _smoothstep_arr(1.12 - r_m[in_mask], 0.0, 0.26)
        fd[in_mask, 1] = fade
        fd[in_mask, 2] = np.maximum(0.0, z_target - rel[in_mask, 2]) * fade

    # 3) Cheek blush zone (symmetric around face center x = -0.033)
    front_cheek = rel[:, 2] > 0.28
    d_blush_l = np.hypot((rel[:, 0] + 0.175) / 0.085, (rel[:, 1] - 0.068) / 0.052)
    d_blush_r = np.hypot((rel[:, 0] - 0.110) / 0.085, (rel[:, 1] - 0.068) / 0.052)
    blush = np.maximum(_smoothstep_arr(1.0 - d_blush_l, 0.0, 0.75), _smoothstep_arr(1.0 - d_blush_r, 0.0, 0.75))
    fd[:, 3] = np.where(front_cheek, blush, 0.0)

    prim.face_data = fd


def _add_crossbody_strap(prim: LoadedPrimitive, bones: dict[str, int]) -> None:
    """Sweep a leather band over the shoulder, behind the hood and around the waist."""
    if prim.uv is None or not {"hips", "spine", "chest", "toastBag"} <= bones.keys():
        return
    # Bind-space centerline, outward normal and progress from chest to hip to pouch.
    knots = np.array([
        (.31,4.39,.30, 0,0,1, 0), (.38,4.56,.425, 0,.3,1, 0),
        (.46,4.71,.38, 0,.7,.7, 0), (.49,4.79,.19, 0,1,.25, 0),
        (.49,4.80,-.08, 0,1,-.2, 0), (.46,4.76,-.28, 0,.6,-1, 0),
        (.365,4.56,-.39, 0,0,-1, 0), (.19,4.31,-.36, 0,0,-1,.45),
        (.04,4.12,-.345, 0,0,-1,.85), (-.14,3.91,-.326, 0,0,-1,1.3),
        (-.32,3.72,-.285, -.4,0,-1,1.7), (-.49,3.61,-.19, -.8,0,-.6,2),
        (-.57,3.56,.01, -1,0,0,2), (-.59,3.49,.22, -1,0,.4,2.4),
        (-.60,3.39,.337, -.7,0,.7,3)
    ])
    padded = np.pad(knots, ((1,1),(0,0)), mode="edge")
    path = []
    for i in range(len(knots)-1):
        a,b,c,d = padded[i:i+4]
        for t in np.arange(6)/6:
            path.append(b + .5*t*((c-a)+t*((2*a-5*b+4*c-d)+t*(3*b-a-3*c+d))))
    path = np.array(path + [knots[-1]])
    tangent = np.gradient(path[:,:3], axis=0)
    width = np.cross(tangent,path[:,3:6])
    width /= np.linalg.norm(width,axis=1,keepdims=True)
    normal = np.cross(width,tangent)
    normal /= np.linalg.norm(normal,axis=1,keepdims=True)
    chain = [bones[n] for n in ("chest","spine","hips","toastBag")]
    verts, norms, uv, joints, weights, faces = [], [], [], [], [], []
    start = len(prim.pos)
    section = [(-.054,.005),(-.048,.011),(.048,.011),(.054,.005),(.054,-.008),(-.054,-.008)]
    distance = 0.
    for i,row in enumerate(path):
        if i:
            distance += np.linalg.norm(row[:3]-path[i-1,:3])
        u = np.clip(row[6],0,3)
        k = min(int(u),2)
        for j,(w,h) in enumerate(section):
            verts.append(row[:3]+width[i]*w+normal[i]*h)
            norms.append(normal[i] if j<4 else -normal[i])
            uv.append((-2+w,distance))  # negative U identifies the sewn leather material
            joints.append((chain[k],chain[k+1],0,0))
            weights.append((1-u+k,u-k,0,0))
            if i:
                a = start+(i-1)*6+j
                b = start+(i-1)*6+(j+1)%6
                faces.extend((a,b,a+6,b,b+6,a+6))
    for attr, values in (("pos",verts),("norm",norms),("uv",uv),("joints",joints),
                         ("weights",weights),("col",np.ones((len(verts),4))),
                         ("face_data",np.zeros((len(verts),4)))):
        data = getattr(prim,attr)
        if data is not None:
            setattr(prim,attr,np.vstack((data,np.asarray(values,dtype=data.dtype))))
    prim.indices = np.append(prim.indices,np.asarray(faces,dtype=prim.indices.dtype))


def _reskin_tripo_toast_bag(
    prim: LoadedPrimitive,
    bone_index_by_name: dict[str, int],
    tex_path: Path | None,
) -> None:
    """Detach the crossbody toast bag & strap from arm/leg bones and bind them to `toastBag` physics."""
    if "toastBag" not in bone_index_by_name or "hips" not in bone_index_by_name:
        return
    pos = prim.pos
    if tex_path is not None and tex_path.is_file() and prim.uv is not None:
        from PIL import Image

        img = Image.open(tex_path).convert("RGB")
        tw, th = img.size
        tarr = np.array(img)
        tx = np.clip((prim.uv[:, 0] * tw).astype(int), 0, tw - 1)
        ty = np.clip(((1.0 - prim.uv[:, 1]) * th).astype(int), 0, th - 1)
        cols = tarr[ty, tx]
    else:
        cols = np.full((len(pos), 3), 150, dtype=np.uint8)

    r, g, b = cols[:, 0], cols[:, 1], cols[:, 2]

    # 1) Toast bag mask (front of skirt, detached from right sleeve cuff & skirt pleats)
    # Tilted left/bottom bounds follow the bag's natural angle so lower-left crust isn't left on the arm
    # and skirt pleats below y=2.94 aren't dragged along.
    x_bag_left = -0.754 + 0.225 * np.clip(pos[:, 1] - 3.04, 0.0, 0.40)
    y_bag_bot = 2.940 + 0.045 * np.clip((-0.35 - pos[:, 0]) / 0.35, 0.0, 1.0)
    z_bag_min = np.where(pos[:, 1] < 3.16, 0.205, np.where(pos[:, 1] < 3.34, 0.218, 0.232))
    # Exclude only the outer cream sleeve edge if it pokes slightly inside x_bag_left on the back side
    is_sleeve = (
        (pos[:, 1] >= 3.18)
        & (pos[:, 0] < (x_bag_left + 0.014))
        & (pos[:, 2] < 0.265)
        & (r > 180)
        & (g > 150)
        & (b > 95)
    )
    z_skirt_front = 0.26 + 0.14 * np.clip((pos[:, 0] + 0.62) / 0.44, 0.0, 1.0)
    is_skirt_dark = (pos[:, 0] > -0.54) & (r < 95) & (g < 72) & (b < 55) & (pos[:, 2] < z_skirt_front)
    bag_box = (
        (pos[:, 0] > x_bag_left)
        & (pos[:, 0] < -0.175)
        & (pos[:, 1] > y_bag_bot)
        & (pos[:, 1] < 3.49)
        & (pos[:, 2] > z_bag_min)
    )
    bag_mask = bag_box & ~is_sleeve & ~is_skirt_dark

    # 2) Diagonal crossbody strap from D-ring (-0.17, 3.42) up to left shoulder (+0.47, 4.62)
    dx = pos[:, 0] - (-0.17)
    dy = pos[:, 1] - 3.42
    ux, uy = 0.64, 1.20
    t_strap = (dx * ux + dy * uy) / (ux * ux + uy * uy)
    perp = np.hypot(dx - t_strap * ux, dy - t_strap * uy)
    is_jacket_or_skin = (r > 195) & (g > 165) & (b > 125)
    strap_mask = (
        (~bag_mask)
        & (t_strap >= -0.06)
        & (t_strap <= 0.94)
        & (perp < 0.075)
        & (pos[:, 2] > (0.45 - 0.11 * t_strap))
        & ~is_jacket_or_skin
    )

    toast_idx = float(bone_index_by_name["toastBag"])
    hips_idx = float(bone_index_by_name["hips"])
    spine_idx = float(bone_index_by_name.get("spine", hips_idx))
    chest_idx = float(bone_index_by_name.get("chest", spine_idx))

    # Strip any stray arm weights across ALL 4 slots on torso/skirt/bag vertices (front & back)
    # where Mixamo proximity spilled rightUpperArm/rightLowerArm onto the hip, skirt pleats, and bag.
    arm_ids = [
        bone_index_by_name[n]
        for n in ("rightShoulder", "rightUpperArm", "rightLowerArm", "rightHand")
        if n in bone_index_by_name
    ]
    if arm_ids:
        cream_sleeve_keep = (
            (~bag_mask)
            & (~strap_mask)
            & (pos[:, 1] > 3.10)
            & (pos[:, 1] < 3.58)
            & (pos[:, 0] < -0.55)
            & (pos[:, 2] < 0.24)
            & (r > 180)
            & (g > 145)
            & (b > 90)
        )
        torso_hip_zone = (
            ((pos[:, 0] > -0.62) & (pos[:, 1] > 2.55) & (pos[:, 1] < 3.56))
            | ((pos[:, 0] > -0.55) & (pos[:, 1] >= 3.56) & (pos[:, 1] < 3.66))
            | ((pos[:, 0] > -0.74) & (pos[:, 1] > 2.55) & (pos[:, 1] < 3.02))
            | ((pos[:, 0] > -0.53) & (pos[:, 0] < 0.32) & (pos[:, 1] < 3.9) & (pos[:, 1] > 3.5))
            | bag_mask
            | strap_mask
        ) & ~cream_sleeve_keep
        arm_slot_mask = np.isin(prim.joints.astype(int), arm_ids) & torso_hip_zone[:, None]
        if np.any(arm_slot_mask):
            prim.weights = np.where(arm_slot_mask, 0.0, prim.weights)
            row_sum = prim.weights.sum(axis=1)
            zero_rows = torso_hip_zone & (row_sum < 1e-6)
            if np.any(zero_rows):
                prim.joints[zero_rows, 0] = hips_idx
                prim.weights[zero_rows, 0] = 1.0
                row_sum[zero_rows] = 1.0
            need_norm = torso_hip_zone & (row_sum > 1e-6)
            prim.weights[need_norm] /= row_sum[need_norm, None]

    if np.any(bag_mask):
        n_b = int(bag_mask.sum())
        prim.joints[bag_mask] = np.column_stack(
            [
                np.full(n_b, toast_idx, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
            ]
        )
        prim.weights[bag_mask] = np.column_stack(
            [
                np.ones(n_b, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
                np.zeros(n_b, dtype=np.float32),
            ]
        )

    if np.any(strap_mask):
        n_s = int(strap_mask.sum())
        w_sb = 1.0 - _smoothstep_arr(t_strap[strap_mask], 0.04, 0.84)
        ys = pos[strap_mask, 1]
        torso_idx = np.where(ys < 3.70, hips_idx, np.where(ys < 4.18, spine_idx, chest_idx)).astype(np.float32)
        prim.joints[strap_mask] = np.column_stack(
            [
                np.full(n_s, toast_idx, dtype=np.float32),
                torso_idx,
                np.zeros(n_s, dtype=np.float32),
                np.zeros(n_s, dtype=np.float32),
            ]
        )
        prim.weights[strap_mask] = np.column_stack(
            [
                w_sb,
                1.0 - w_sb,
                np.zeros(n_s, dtype=np.float32),
                np.zeros(n_s, dtype=np.float32),
            ]
        )

    # Sever hidden bridge triangles shared between the right arm/sleeve and the toast bag/strap or lower torso/skirt
    if arm_ids and len(prim.indices) >= 3:
        tris = prim.indices.reshape(-1, 3)
        arm_w_all = np.where(np.isin(prim.joints.astype(int), arm_ids), prim.weights, 0.0).sum(axis=1)
        v_is_bag_or_strap = bag_mask | strap_mask
        tri_has_bag = np.any(v_is_bag_or_strap[tris], axis=1)
        tri_has_arm = np.any((arm_w_all > 0.01)[tris], axis=1)
        bridge = tri_has_bag & tri_has_arm
        arm_skirt_bridge = (
            np.any((arm_w_all > 0.01)[tris], axis=1)
            & np.any(((arm_w_all <= 0.01) & ~v_is_bag_or_strap)[tris], axis=1)
            & (pos[tris, 1].mean(axis=1) < 3.78)
            & (pos[tris, 0].mean(axis=1) > -0.78)
            & (pos[tris, 0].mean(axis=1) < -0.40)
        )
        # Preserve sleeve-side seam triangles (2 arm verts + 1 bag vert) by splitting their bag vertex onto the arm
        # tucked slightly behind (-Z) so neither the bag nor the sleeve gets a missing cutout.
        if np.any(bridge):
            r_col, g_col, b_col = cols[:, 0], cols[:, 1], cols[:, 2]
            cream_mask_uv = (
                (r_col > 210)
                & (g_col > 175)
                & (b_col > 115)
                & (pos[:, 0] > -0.84)
                & (pos[:, 0] < -0.68)
                & (pos[:, 1] > 3.18)
                & (pos[:, 1] < 3.48)
                & (pos[:, 2] > 0.14)
            )
            uv_cream_ref = (
                prim.uv[int(np.where(cream_mask_uv)[0][0])].copy()
                if prim.uv is not None and np.any(cream_mask_uv)
                else None
            )
            clone_pos: list[np.ndarray] = []
            clone_norm: list[np.ndarray] = []
            clone_uv: list[np.ndarray] = []
            clone_j: list[np.ndarray] = []
            clone_w: list[np.ndarray] = []
            base_c = len(prim.pos)
            keep_converted = np.zeros(len(tris), dtype=bool)
            for ti in np.where(bridge)[0]:
                t = tris[ti]
                arm_slots = [k for k in range(3) if arm_w_all[t[k]] > 0.5]
                bag_slots = [k for k in range(3) if v_is_bag_or_strap[t[k]]]
                if len(arm_slots) == 2 and len(bag_slots) == 1:
                    av = t[arm_slots[0]]
                    bv = t[bag_slots[0]]
                    if pos[av, 1] > 3.10 and pos[av, 0] < -0.58:
                        np_pos = pos[bv].copy()
                        np_pos[2] -= 0.010
                        clone_pos.append(np_pos)
                        clone_norm.append(prim.norm[av].copy())
                        if prim.uv is not None:
                            if r_col[bv] > 190 and g_col[bv] > 155 and b_col[bv] > 95:
                                clone_uv.append(prim.uv[bv].copy())
                            elif uv_cream_ref is not None:
                                clone_uv.append(uv_cream_ref)
                            else:
                                clone_uv.append(prim.uv[av].copy())
                        clone_j.append(prim.joints[av].copy())
                        clone_w.append(prim.weights[av].copy())
                        tris[ti, bag_slots[0]] = base_c + len(clone_pos) - 1
                        keep_converted[ti] = True
            if clone_pos:
                n_cl = len(clone_pos)
                prim.pos = np.vstack([prim.pos, np.asarray(clone_pos, dtype=np.float32)])
                prim.norm = np.vstack([prim.norm, np.asarray(clone_norm, dtype=np.float32)])
                prim.col = np.vstack([prim.col, np.ones((n_cl, 4), dtype=np.float32)])
                prim.joints = np.vstack([prim.joints, np.asarray(clone_j, dtype=np.float32)])
                prim.weights = np.vstack([prim.weights, np.asarray(clone_w, dtype=np.float32)])
                if prim.uv is not None:
                    prim.uv = np.vstack([prim.uv, np.asarray(clone_uv, dtype=np.float32)])
                if prim.face_data is not None:
                    prim.face_data = np.vstack([prim.face_data, np.zeros((n_cl, 4), dtype=np.float32)])
                cols = np.vstack([cols, np.tile(np.array([[220, 190, 128]], dtype=np.uint8), (n_cl, 1))])
                bridge &= ~keep_converted
        drop = bridge | arm_skirt_bridge
        if np.any(drop):
            prim.indices = tris[~drop].ravel().astype(np.uint32)
        else:
            prim.indices = tris.ravel().astype(np.uint32)
        # Split the rigid pouch from the skirt at the triangle level. Keep
        # the strap flexible and preserve the original UVs on both sides.
        faces = prim.indices.reshape(-1, 3)
        bag_weight = np.where(prim.joints == toast_idx, prim.weights, 0).sum(axis=1)
        w = bag_weight[faces]
        mixed = (np.ptp(w, axis=1) > 0.65) & (prim.pos[faces, 1].mean(axis=1) < 3.49)
        if mixed.any():
            rows = np.flatnonzero(mixed)
            corners = faces[rows]
            rigid = w[rows] > 0.5
            minority = rigid != (rigid.sum(axis=1, keepdims=True) >= 2)
            row, slot = np.nonzero(minority)
            source = corners[row, slot]
            # Copy skinning from the nearest of the two majority corners.
            dist = np.linalg.norm(prim.pos[corners] - prim.pos[source, None], axis=2)
            dist[minority] = np.inf
            donor = corners[row, dist.argmin(axis=1)]
            faces[rows, slot] = len(prim.pos) + row
            for attr in ("pos", "norm", "col", "uv", "face_data", "joints", "weights"):
                data = getattr(prim, attr)
                if data is not None:
                    ids = donor if attr in ("joints", "weights") else source
                    setattr(prim, attr, np.concatenate((data, data[ids])))
            cols = np.concatenate((cols, cols[source]))
        _cap_sleeve_seam_holes(prim, arm_ids, cols, bone_index_by_name)
        # Seal the exposed jacket underneath separately so its center follows the hips.
        torso = [bone_index_by_name[n] for n in ("hips", "spine", "spine1", "chest")
                 if n in bone_index_by_name]
        _cap_sleeve_seam_holes(prim, torso, cols, bone_index_by_name, lining=True)
        if {"hips","spine","chest"} <= bone_index_by_name.keys():
            _smooth_jacket(prim, bone_index_by_name)


def _smooth_jacket(prim: LoadedPrimitive, bones: dict[str, int]) -> None:
    """Diffuse isolated automatic weights along fabric, welding UV splits only."""
    x,y,z = prim.pos.T
    # Mixamo assigned arm influence to the jacket front and back. Match
    # the spinal chain of the strap so the coat stays beneath it in a twist.
    torso = (y>3.54) & (y<4.68) & (x>-.417) & (x<.717)
    torso &= (z>-.52) & (z<.60)
    chain = [bones[n] for n in ("hips","spine","chest")]
    u = np.interp(y[torso], [3.6,4.04,4.56], [0,1,2])
    prim.joints[torso] = [*chain,0]
    prim.weights[torso] = np.column_stack((np.maximum(1-u,0),1-abs(u-1),np.maximum(u-1,0),np.zeros_like(u)))
    region = (y>3.44) & (y<4.74) & (x>-.82) & (x<1.09)
    tris = prim.indices.reshape(-1,3)
    tris = tris[region[tris].all(axis=1)]
    if not len(tris):
        return
    ids, corners = np.unique(tris.ravel(), return_inverse=True)
    _, weld = np.unique(np.round(prim.pos[ids],5), axis=0, return_inverse=True)
    triangles = weld[corners].reshape(-1,3)
    a = triangles.ravel()
    b = np.roll(triangles,1,axis=1).ravel()
    count = np.bincount(weld)
    degree = np.bincount(a) + np.bincount(b)
    active = np.unique(prim.joints[ids][prim.weights[ids]>0]).astype(int)
    if len(active) < 4:
        return
    weights = []
    for joint in active:
        w = (prim.weights[ids]*(prim.joints[ids]==joint)).sum(axis=1)
        w = np.bincount(weld,w)/count
        for _ in range(5):
            w = .4*w+.6*(np.bincount(a,w[b])+np.bincount(b,w[a]))/degree
        weights.append(w)
    matrix = np.stack(weights,axis=1)
    top = np.argsort(-matrix,axis=1)[:,:4]
    w = np.take_along_axis(matrix,top,axis=1)
    prim.joints[ids] = active[top[weld]]
    prim.weights[ids] = (w/w.sum(axis=1,keepdims=True))[weld]
    # A lining triangle must never share skin influences across the gap
    # between cuff and pouch, even where their bind coordinates coincide.
    faces = prim.indices.reshape(-1,3)
    arm_ids = [bones[name] for name in ("rightUpperArm","rightLowerArm","rightHand") if name in bones]
    arm = (np.isin(prim.joints,arm_ids)*prim.weights).sum(axis=1) > .5
    seam = (y<3.83) & (y>3.08) & (x<-.4) & (x>-.82)
    mixed = faces[seam[faces].all(axis=1) & arm[faces].any(axis=1) & ~arm[faces].all(axis=1)]
    if len(mixed):
        minority = arm[mixed] != (arm[mixed].sum(axis=1,keepdims=True) >= 2)
        donor = mixed[np.arange(len(mixed)),(~minority).argmax(axis=1)]
        prim.joints[mixed[minority]] = prim.joints[donor]
        prim.weights[mixed[minority]] = prim.weights[donor]


def _cap_sleeve_seam_holes(
    prim: LoadedPrimitive,
    arm_ids: list[int],
    cols: np.ndarray,
    bone_index_by_name: dict[str, int],
    *, lining: bool = False,
) -> None:
    """Seal open boundary loops on the right sleeve left where Tripo fused it to the bag/torso."""
    from collections import Counter, defaultdict

    tris = prim.indices.reshape(-1, 3)
    arm_w = np.where(np.isin(prim.joints.astype(int), arm_ids), prim.weights, 0.0).sum(axis=1)
    # Count both sides of the actual cut, including blended elbow vertices.
    # Filtering by weight first creates false boundaries inside intact fabric.
    local = (prim.pos[:, 0] < -0.35) & (prim.pos[:, 1] > 3.07) & (prim.pos[:, 1] < 3.83)
    arm_tris = tris[np.any(local[tris], axis=1)]
    if len(arm_tris) < 3:
        return

    keys = np.round(prim.pos * 10000.0).astype(np.int64)
    _, uid_rep, v_to_uid = np.unique(keys, axis=0, return_index=True, return_inverse=True)

    edge_cnt: Counter[tuple[int, int]] = Counter()
    edge_dir: dict[tuple[int, int], tuple[int, int]] = {}
    for t in arm_tris:
        u0, u1, u2 = int(v_to_uid[t[0]]), int(v_to_uid[t[1]]), int(v_to_uid[t[2]])
        if u0 == u1 or u1 == u2 or u2 == u0:
            continue
        for ua, ub in ((u0, u1), (u1, u2), (u2, u0)):
            key = (ua, ub) if ua < ub else (ub, ua)
            edge_cnt[key] += 1
            edge_dir[key] = (ua, ub)

    seam_edges: list[tuple[int, int]] = []
    adj: dict[int, list[int]] = defaultdict(list)
    for key, cnt in edge_cnt.items():
        if cnt != 1:
            continue
        ua, ub = edge_dir[key]
        pa = prim.pos[uid_rep[ua]]
        pb = prim.pos[uid_rep[ub]]
        if not (
            -0.84 < pa[0] < -0.36
            and -0.84 < pb[0] < -0.36
            and 3.08 < pa[1] < 3.82
            and 3.08 < pb[1] < 3.82
            and -0.28 < pa[2] < 0.34
            and -0.28 < pb[2] < 0.34
        ):
            continue
        if not lining and min(arm_w[uid_rep[ua]], arm_w[uid_rep[ub]]) < 0.01:
            continue
        seam_edges.append((ua, ub))
        adj[ua].append(ub)
        adj[ub].append(ua)

    if len(seam_edges) < 3:
        return

    seen: set[int] = set()
    edge_comps: list[list[tuple[int, int]]] = []
    for start in list(adj):
        if start in seen:
            continue
        comp_nodes: set[int] = set()
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            comp_nodes.add(cur)
            for nb in adj[cur]:
                if nb not in seen:
                    stack.append(nb)
        comp_edges = [e for e in seam_edges if e[0] in comp_nodes]
        if len(comp_edges) >= 3:
            edge_comps.append(comp_edges)

    if not edge_comps:
        return

    if len(cols) < len(prim.pos):
        cols = np.pad(cols, ((0, len(prim.pos) - len(cols)), (0, 0)))
    r, g, b = cols[:, 0], cols[:, 1], cols[:, 2]
    cream_mask = (
        (r > 210)
        & (g > 175)
        & (b > 115)
        & (prim.pos[:, 0] > -0.84)
        & (prim.pos[:, 0] < -0.68)
        & (prim.pos[:, 1] > 3.18)
        & (prim.pos[:, 1] < 3.48)
        & (prim.pos[:, 2] > 0.14)
    )
    if prim.uv is not None and np.any(cream_mask):
        uv_ref = prim.uv[int(np.where(cream_mask)[0][0])].copy()
    elif prim.uv is not None:
        uv_ref = prim.uv[uid_rep[seam_edges[0][0]]].copy()
    else:
        uv_ref = np.array([0.0, 0.0], dtype=np.float32)

    lower_arm_idx = float(arm_ids[0] if lining else bone_index_by_name.get("rightLowerArm", arm_ids[0]))
    new_pos: list[np.ndarray] = []
    new_norm: list[np.ndarray] = []
    new_uv: list[np.ndarray] = []
    new_joints: list[np.ndarray] = []
    new_weights: list[np.ndarray] = []
    new_tris: list[tuple[int, int, int]] = []
    base_v = len(prim.pos)

    def _cream_uv(vidx: int) -> np.ndarray:
        if prim.uv is None:
            return uv_ref
        if r[vidx] > 190 and g[vidx] > 155 and b[vidx] > 95:
            return prim.uv[vidx]
        return uv_ref

    for comp_edges in edge_comps:
        u_list = sorted({u for e in comp_edges for u in e})
        reps = uid_rep[u_list]
        pts = prim.pos[reps]
        y_min = float(pts[:, 1].min())
        y_max = float(pts[:, 1].max())
        y_span = y_max - y_min
        mean_n = prim.norm[reps].mean(axis=0).astype(np.float32)
        n_len = float(np.linalg.norm(mean_n))
        if n_len > 1e-5:
            mean_n /= n_len
        else:
            mean_n = np.array([1.0, 0.0, 0.2], dtype=np.float32)
            mean_n /= float(np.linalg.norm(mean_n))

        n_bands = 1 if lining or y_span < 0.14 else max(2, min(6, int(round(y_span / 0.09))))
        u_to_band: dict[int, int] = {}
        band_nodes: list[list[int]] = [[] for _ in range(n_bands)]
        for u_val, r_idx in zip(u_list, reps):
            if n_bands == 1 or y_span < 1e-5:
                b_idx = 0
            else:
                b_idx = min(n_bands - 1, max(0, int(((float(prim.pos[r_idx, 1]) - y_min) / y_span) * n_bands)))
            u_to_band[u_val] = b_idx
            band_nodes[b_idx].append(int(r_idx))

        # Ensure every band has valid position and arm-only skinning weights matching local vertices
        band_cpos: list[np.ndarray] = []
        band_cj: list[np.ndarray] = []
        band_cw: list[np.ndarray] = []
        all_center = pts.mean(axis=0).astype(np.float32)
        for bi in range(n_bands):
            grp = band_nodes[bi]
            if not grp:
                # Borrow nearest populated band
                nearest = min((k for k in range(n_bands) if band_nodes[k]), key=lambda k: abs(k - bi))
                grp = band_nodes[nearest]
            g_arr = np.asarray(grp, dtype=np.int32)
            cp = prim.pos[g_arr].mean(axis=0).astype(np.float32)
            if n_bands == 1:
                cp = cp + mean_n * 0.012 if not lining else cp
            elif float(pts[:, 2].min()) < 0.05:
                # Gently tuck inner-wall spine slightly inward inside the sleeve tube so it stays clean behind the bag
                cp[0] = min(float(cp[0]), float(prim.pos[g_arr, 0].mean()) - 0.008)
                if float(cp[1]) < 3.55:
                    cp[0] = min(float(cp[0]), -0.64)
                cp[2] = float(prim.pos[g_arr, 2].mean()) * 0.65 + float(all_center[2]) * 0.35
            band_cpos.append(cp)

            w_acc: dict[int, float] = {}
            for rv in grp:
                for jv, wv in zip(prim.joints[rv], prim.weights[rv]):
                    ji = int(jv)
                    if wv > 1e-4 and ji in arm_ids:
                        w_acc[ji] = w_acc.get(ji, 0.0) + float(wv)
            if w_acc:
                top4 = sorted(w_acc.items(), key=lambda kv: kv[1], reverse=True)[:4]
                tot = sum(v for _, v in top4)
                j4 = [float(k) for k, _ in top4] + [0.0] * (4 - len(top4))
                w4 = [float(v / tot) for _, v in top4] + [0.0] * (4 - len(top4))
            else:
                j4 = [lower_arm_idx, 0.0, 0.0, 0.0]
                w4 = [1.0, 0.0, 0.0, 0.0]
            band_cj.append(np.asarray(j4, dtype=np.float32))
            band_cw.append(np.asarray(w4, dtype=np.float32))

        def _emit_tri(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray,
                      uv0: np.ndarray, uv1: np.ndarray, uv2: np.ndarray,
                      j0: np.ndarray, j1: np.ndarray, j2: np.ndarray,
                      w0: np.ndarray, w1: np.ndarray, w2: np.ndarray) -> None:
            tri_n = np.cross(p1 - p0, p2 - p0).astype(np.float32)
            tn_len = float(np.linalg.norm(tri_n))
            if tn_len > 1e-6:
                tri_n /= tn_len
                if float(np.dot(tri_n, mean_n)) < 0.0:
                    tri_n = -tri_n
            else:
                tri_n = mean_n
            sn = tri_n * 0.45 + mean_n * 0.55
            sn /= max(1e-6, float(np.linalg.norm(sn)))
            i0 = base_v + len(new_pos)
            new_pos.extend([p0, p1, p2])
            new_norm.extend([sn, sn, sn])
            new_uv.extend([uv0, uv1, uv2])
            new_joints.extend([j0, j1, j2])
            new_weights.extend([w0, w1, w2])
            new_tris.append((i0, i0 + 1, i0 + 2))

        for ua, ub in comp_edges:
            ra = int(uid_rep[ua])
            rb = int(uid_rep[ub])
            ba = u_to_band[ua]
            bb = u_to_band[ub]
            _emit_tri(
                prim.pos[rb], prim.pos[ra], band_cpos[ba],
                uv_ref, uv_ref, uv_ref,
                prim.joints[rb], prim.joints[ra], band_cj[ba],
                prim.weights[rb], prim.weights[ra], band_cw[ba],
            )
            if ba != bb:
                step = 1 if bb > ba else -1
                for m_idx in range(ba, bb, step):
                    n_idx = m_idx + step
                    _emit_tri(
                        prim.pos[rb], band_cpos[m_idx], band_cpos[n_idx],
                        uv_ref, uv_ref, uv_ref,
                        prim.joints[rb], band_cj[m_idx], band_cj[n_idx],
                        prim.weights[rb], band_cw[m_idx], band_cw[n_idx],
                    )

    if not new_tris:
        return

    n_add = len(new_pos)
    prim.pos = np.vstack([prim.pos, np.asarray(new_pos, dtype=np.float32)])
    prim.norm = np.vstack([prim.norm, np.asarray(new_norm, dtype=np.float32)])
    prim.col = np.vstack([prim.col, np.ones((n_add, 4), dtype=np.float32)])
    prim.joints = np.vstack([prim.joints, np.asarray(new_joints, dtype=np.float32)])
    prim.weights = np.vstack([prim.weights, np.asarray(new_weights, dtype=np.float32)])
    if prim.uv is not None:
        prim.uv = np.vstack([prim.uv, np.asarray(new_uv, dtype=np.float32)])
    if prim.face_data is not None:
        prim.face_data = np.vstack([prim.face_data, np.zeros((n_add, 4), dtype=np.float32)])
    prim.indices = np.concatenate([prim.indices, np.asarray(new_tris, dtype=np.uint32).ravel()])


def _resolve_fbx_texture(fbx_path: Path, rel_name: str, abs_name: str) -> Path | None:
    """Resolve an FBX Texture file reference relative to the FBX file or its `.fbm` folder."""
    base_dir = fbx_path.parent
    candidates: list[Path] = []
    for raw in (rel_name, abs_name):
        if not raw:
            continue
        cleaned = raw.replace("\\", "/")
        p = Path(cleaned)
        if p.is_absolute():
            candidates.append(p)
        else:
            candidates.append(base_dir / p)
        fname = p.name
        if fname:
            candidates.append(base_dir / f"{fbx_path.stem}.fbm" / fname)
            candidates.append(base_dir / fname)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def load_fbx_model(path: Path) -> LoadedFBXModel:
    """Load a binary FBX character rig (e.g. `Roxy_Rigged2.fbx` or Mixamo/Tripo FBX) into GPU-ready batches."""
    top = _read_fbx_nodes(path.read_bytes())
    _, obj_children = top["Objects"]
    _, conn_children = top["Connections"]

    unit_scale_factor = 1.0
    if "GlobalSettings" in top:
        for sub in top["GlobalSettings"][1]:
            if sub[0] == "Properties70":
                for p in sub[2]:
                    if str(p[1][0]) == "UnitScaleFactor" and len(p[1]) > 4:
                        unit_scale_factor = float(p[1][4])

    models: dict[int, tuple[str, str, dict[str, tuple]]] = {}
    geoms: dict[int, tuple[str, list]] = {}
    mats_raw: dict[int, tuple[str, dict[str, tuple]]] = {}
    deformers: dict[int, tuple[str, str, list]] = {}
    textures_raw: dict[int, tuple[str, str, str]] = {}

    for cname, cprops, cch in obj_children:
        oid = int(cprops[0])
        if cname == "Model":
            pdict: dict[str, tuple] = {}
            for sub in cch:
                if sub[0] == "Properties70":
                    for p in sub[2]:
                        pdict[str(p[1][0])] = tuple(p[1][4:])
            models[oid] = (str(cprops[1]).removesuffix("::Model"), str(cprops[2]), pdict)
        elif cname == "Geometry":
            geoms[oid] = (str(cprops[1]).removesuffix("::Geometry"), cch)
        elif cname == "Material":
            mpdict: dict[str, tuple] = {}
            for sub in cch:
                if sub[0] == "Properties70":
                    for p in sub[2]:
                        mpdict[str(p[1][0])] = tuple(p[1][4:])
            mats_raw[oid] = (str(cprops[1]).removesuffix("::Material"), mpdict)
        elif cname == "Deformer":
            deformers[oid] = (str(cprops[1]).removesuffix("::SubDeformer").removesuffix("::Deformer"), str(cprops[2]), cch)
        elif cname == "Texture":
            rel_f = ""
            abs_f = ""
            for sub in cch:
                if sub[0] == "RelativeFilename" and sub[1]:
                    rel_f = str(sub[1][0])
                elif sub[0] == "FileName" and sub[1]:
                    abs_f = str(sub[1][0])
            textures_raw[oid] = (str(cprops[1]).removesuffix("::Texture"), rel_f, abs_f)

    parent_of: dict[int, int] = {}
    children_of: dict[int, list[int]] = defaultdict(list)
    geom_to_model: dict[int, int] = {}
    model_to_mats: dict[int, list[int]] = defaultdict(list)
    geom_to_skin: dict[int, int] = {}
    skin_to_clusters: dict[int, list[int]] = defaultdict(list)
    cluster_to_bone: dict[int, int] = {}
    mat_textures: dict[int, dict[str, Path]] = defaultdict(dict)

    for _, cp, _ in conn_children:
        ctype = cp[0]
        if ctype == "OP" and len(cp) >= 4:
            src, dst, prop_name = int(cp[1]), int(cp[2]), str(cp[3])
            if src in textures_raw and dst in mats_raw:
                _tname, rel_f, abs_f = textures_raw[src]
                resolved = _resolve_fbx_texture(path, rel_f, abs_f)
                if resolved is not None:
                    mat_textures[dst][prop_name] = resolved
            continue
        if ctype != "OO":
            continue
        src, dst = int(cp[1]), int(cp[2])
        if src in models and (dst in models or dst == 0):
            parent_of[src] = dst
            children_of[dst].append(src)
        elif src in geoms and dst in models:
            geom_to_model[src] = dst
        elif src in mats_raw and dst in models:
            model_to_mats[dst].append(src)
        elif src in deformers and dst in geoms:
            geom_to_skin[dst] = src
        elif src in deformers and dst in deformers:
            skin_to_clusters[dst].append(src)
        elif src in models and dst in deformers:
            cluster_to_bone[dst] = src

    # Evaluate world matrices in raw FBX units
    world_mats: dict[int, np.ndarray] = {}

    def _eval_world(oid: int) -> np.ndarray:
        if oid in world_mats:
            return world_mats[oid]
        if oid == 0:
            return np.eye(4, dtype=np.float64)
        _, _, pdict = models[oid]
        local = _fbx_local_mat4(pdict)
        w = _eval_world(parent_of.get(oid, 0)) @ local
        world_mats[oid] = w
        return w

    for oid in models:
        _eval_world(oid)

    is_roxy_rig = any(m[0] == "Roxy" for m in models.values())

    # Determine coordinate normalization (Roxy_Rigged2 uses fixed 0.01 cm->m; generic/Mixamo models auto-fit to ~6.20 height)
    if is_roxy_rig:
        coord_scale = 0.01
        coord_offset = np.zeros(3, dtype=np.float64)
    else:
        raw_scale = 0.01 if unit_scale_factor <= 1.5 else 1.0
        bb_min = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
        bb_max = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)
        for gid, (_gname, gcch) in geoms.items():
            mid = geom_to_model.get(gid)
            if mid is None:
                continue
            for sub in gcch:
                if sub[0] == "Vertices":
                    v = _decode_arr(sub[1][0]).reshape(-1, 3)
                    if len(v) > 0:
                        mw = world_mats[mid]
                        vw = ((v @ mw[:3, :3].T) + mw[:3, 3][None, :]) * raw_scale
                        bb_min = np.minimum(bb_min, vw.min(axis=0))
                        bb_max = np.maximum(bb_max, vw.max(axis=0))
                    break
        raw_h = float(bb_max[1] - bb_min[1])
        if math.isfinite(raw_h) and raw_h > 1e-4:
            target_h = 6.20
            norm_s = target_h / raw_h
            coord_scale = raw_scale * norm_s
            cx = 0.5 * float(bb_min[0] + bb_max[0])
            cz = 0.5 * float(bb_min[2] + bb_max[2])
            coord_offset = np.array([-cx * norm_s, -float(bb_min[1]) * norm_s, -cz * norm_s], dtype=np.float64)
        else:
            coord_scale = raw_scale
            coord_offset = np.zeros(3, dtype=np.float64)

    # Build ordered materials list + vertex-colored clones (for Cycles Paint materials)
    materials: list[LoadedMaterial] = []
    mat_id_to_idx: dict[int, int] = {}
    mat_idx_by_name: dict[str, int] = {}
    for mid_fbx, (mname, mp) in mats_raw.items():
        diff = mp.get("DiffuseColor", (1.0, 1.0, 1.0))
        em_col = mp.get("EmissiveColor", (0.0, 0.0, 0.0))
        em_fac = float(mp.get("EmissiveFactor", (0.0,))[0])
        sh_exp = float(mp.get("ShininessExponent", (25.0,))[0])
        ref_fac = float(mp.get("ReflectionFactor", (0.0,))[0])

        roughness = max(0.05, min(1.0, 1.0 - math.sqrt(max(0.0, sh_exp)) / 10.0))
        is_em = em_fac > 0.01 and any(float(v) > 0.01 for v in em_col[:3])
        emissive = (float(em_col[0]), float(em_col[1]), float(em_col[2])) if is_em else (0.0, 0.0, 0.0)

        tmap = mat_textures.get(mid_fbx, {})
        base_tex = tmap.get("DiffuseColor") or tmap.get("BaseColor")
        norm_tex = tmap.get("NormalMap") or tmap.get("Bump")
        rough_tex = tmap.get("ShininessExponent") or tmap.get("Roughness")
        metal_tex = tmap.get("ReflectionFactor") or tmap.get("Metallic")

        # When a baseColor texture is bound, keep base_color white so diffuse tint doesn't darken the texture
        bc = (1.0, 1.0, 1.0, 1.0) if base_tex is not None else (float(diff[0]), float(diff[1]), float(diff[2]), 1.0)

        idx = len(materials)
        materials.append(
            LoadedMaterial(
                name=mname,
                base_color=bc,
                roughness=roughness,
                metallic=max(0.0, min(1.0, ref_fac)),
                emissive=emissive,
                is_emissive=is_em,
                base_color_tex=base_tex,
                normal_tex=norm_tex,
                roughness_tex=rough_tex,
                metallic_tex=metal_tex,
            )
        )
        mat_id_to_idx[mid_fbx] = idx
        mat_idx_by_name[mname] = idx

    if not materials:
        materials.append(LoadedMaterial("default", (1.0, 1.0, 1.0, 1.0), 0.5, 0.0, (0.0, 0.0, 0.0), False))

    paint_mat_cache: dict[int, int] = {}

    def _get_paint_mat_idx(base_mat_idx: int) -> int:
        if base_mat_idx in paint_mat_cache:
            return paint_mat_cache[base_mat_idx]
        src = materials[base_mat_idx]
        new_idx = len(materials)
        materials.append(
            LoadedMaterial(
                name=src.name,
                base_color=(1.0, 1.0, 1.0, 1.0),
                roughness=src.roughness,
                metallic=src.metallic,
                emissive=src.emissive,
                is_emissive=src.is_emissive,
                base_color_tex=src.base_color_tex,
                normal_tex=src.normal_tex,
                roughness_tex=src.roughness_tex,
                metallic_tex=src.metallic_tex,
            )
        )
        paint_mat_cache[base_mat_idx] = new_idx
        return new_idx

    # Build canonical bone hierarchy from FBX LimbNodes + optional virtual secondary bones
    limb_oids = [oid for oid, (_n, mtype, _p) in models.items() if mtype == "LimbNode"]
    limb_oid_set = set(limb_oids)

    # Order bones top-down via BFS from root
    ordered_fbx_bones: list[int] = []
    root_limbs = [oid for oid in limb_oids if parent_of.get(oid, 0) not in limb_oid_set]
    queue = list(root_limbs)
    while queue:
        cur = queue.pop(0)
        ordered_fbx_bones.append(cur)
        for ch in children_of.get(cur, []):
            if ch in limb_oid_set:
                queue.append(ch)

    fbx_pos_m: dict[str, tuple[float, float, float]] = {}
    fbx_parent_canon: dict[str, str | None] = {}
    fbx_oid_to_canon: dict[int, str] = {}
    for oid in ordered_fbx_bones:
        raw_name = models[oid][0]
        cname = FBX_BONE_TO_CANON.get(raw_name, raw_name)
        fbx_oid_to_canon[oid] = cname
        pos = (world_mats[oid][:3, 3] * coord_scale + coord_offset).tolist()
        fbx_pos_m[cname] = (float(pos[0]), float(pos[1]), float(pos[2]))
        pid = parent_of.get(oid, 0)
        fbx_parent_canon[cname] = fbx_oid_to_canon.get(pid) if pid in limb_oid_set else None

    # Compute child-based tails for FBX bones
    children_canon: dict[str, list[str]] = defaultdict(list)
    for cname, pname in fbx_parent_canon.items():
        if pname is not None:
            children_canon[pname].append(cname)

    def _tail_for(cname: str) -> tuple[float, float, float]:
        hx, hy, hz = fbx_pos_m[cname]
        if cname == "head":
            if "mixamorig:HeadTop_End" in fbx_pos_m:
                return fbx_pos_m["mixamorig:HeadTop_End"]
            return (hx, hy + 0.72, hz)
        if cname == "hand":
            return (hx, hy - 0.25, hz)
        chs = children_canon.get(cname, [])
        if len(chs) == 1:
            return fbx_pos_m[chs[0]]
        if cname == "root":
            return (0.0, 0.55, 0.0)
        if cname == "hips":
            return fbx_pos_m.get("spine", (hx, hy + 0.35, hz))
        if cname == "chest":
            return fbx_pos_m.get("neck", (hx, hy + 0.50, hz))
        if cname == "leftHand":
            return fbx_pos_m.get("f_middle_01.L", fbx_pos_m.get("mixamorig:LeftHandMiddle1", (hx + 0.12, hy + 0.22, hz)))
        if cname == "rightHand":
            return fbx_pos_m.get("f_middle_01.R", fbx_pos_m.get("mixamorig:RightHandMiddle1", (hx - 0.20, hy - 0.18, hz + 0.05)))
        if cname.endswith(".L") and "f_middle_02.L" in fbx_pos_m and cname.endswith("_01.L"):
            return fbx_pos_m[cname.replace("_01.L", "_02.L")]
        if cname.endswith("_02.L") or cname.endswith("_02.R"):
            p = fbx_pos_m.get(fbx_parent_canon.get(cname, "") or "", (hx, hy, hz))
            return (hx + (hx - p[0]) * 0.7, hy + (hy - p[1]) * 0.7, hz + (hz - p[2]) * 0.7)
        if cname == "leftToes":
            return fbx_pos_m.get("mixamorig:LeftToe_End", (hx, hy - 0.04, hz + 0.20))
        if cname == "rightToes":
            return fbx_pos_m.get("mixamorig:RightToe_End", (hx, hy - 0.04, hz + 0.20))
        return (hx, hy + 0.18, hz)

    bone_specs_list: list[tuple[str, str | None, tuple[float, float, float], tuple[float, float, float]]] = []
    if "root" not in fbx_pos_m:
        bone_specs_list.append(("root", None, (0.0, 0.0, 0.0), (0.0, 0.55, 0.0)))
    for oid in ordered_fbx_bones:
        cname = fbx_oid_to_canon[oid]
        parent_name = fbx_parent_canon[cname]
        if parent_name is None and cname != "root":
            parent_name = "root"
        bone_specs_list.append((cname, parent_name, fbx_pos_m[cname], _tail_for(cname)))

    # Append 8 virtual secondary bones only for the legacy Roxy rig
    head_p = fbx_pos_m.get("head", (0.0, 5.04, 0.0))
    if is_roxy_rig:
        virtual_specs: tuple[tuple[str, str, tuple[float, float, float], tuple[float, float, float]], ...] = (
            ("leftPigtail1", "head", (0.42, 5.71, -0.05), (0.72, 5.15, -0.09)),
            ("leftPigtail2", "leftPigtail1", (0.72, 5.15, -0.09), (0.82, 4.42, -0.15)),
            ("rightPigtail1", "head", (-0.42, 5.71, -0.05), (-0.72, 5.15, -0.09)),
            ("rightPigtail2", "rightPigtail1", (-0.72, 5.15, -0.09), (-0.82, 4.42, -0.15)),
            ("halo", "head", (0.0, 6.05, 0.326), (0.0, 6.28, 0.326)),
            ("skirt", "hips", (0.0, 3.55, 0.0), (0.0, 2.65, 0.0)),
            ("toastBag", "hips", (-0.55, 3.60, 0.53), (-0.68, 3.25, 0.70)),
            ("baguette", "hips", (0.52, 3.40, 0.42), (0.68, 3.00, 0.45)),
        )
        bone_specs_list.extend(virtual_specs)
    elif "hips" in fbx_pos_m:
        # Virtual secondary bone anchored at the D-ring so the toast bag & strap swing freely
        bone_specs_list.append(("toastBag", "hips", (-0.18, 3.44, 0.54), (-0.45, 3.15, 0.55)))
    bone_specs = tuple(bone_specs_list)
    bone_index_by_name = {b[0]: i for i, b in enumerate(bone_specs)}

    # Decode geometries, bind weights, and distribute into body / open-eyes / facial parts
    body_raw: list[LoadedPrimitive] = []
    eye_open_raw: dict[str, list[LoadedPrimitive]] = {"left": [], "right": []}
    facial_buckets: dict[str, list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]]] = defaultdict(list)

    for gid, (_gname, gcch) in geoms.items():
        mid = geom_to_model.get(gid)
        if mid is None:
            continue
        mname, _, _ = models[mid]
        pid = parent_of.get(mid, 0)
        parent_raw = models[pid][0] if pid in models else "root"
        parent_canon = FBX_BONE_TO_CANON.get(parent_raw, parent_raw)

        verts_raw: np.ndarray | None = None
        pvi_raw: np.ndarray | None = None
        norms_arr: np.ndarray | None = None
        norms_idx: np.ndarray | None = None
        norm_mapping = "ByVertice"
        norm_ref = "Direct"
        cols_arr: np.ndarray | None = None
        cols_idx: np.ndarray | None = None
        col_mapping = "ByPolygonVertex"
        col_ref = "Direct"
        uvs_arr: np.ndarray | None = None
        uvs_idx: np.ndarray | None = None
        uv_mapping = "ByPolygonVertex"
        uv_ref = "Direct"
        poly_mats: np.ndarray | None = None
        mat_mapping = "AllSame"

        for sub in gcch:
            sname = sub[0]
            if sname == "Vertices":
                verts_raw = _decode_arr(sub[1][0]).reshape(-1, 3)
            elif sname == "PolygonVertexIndex":
                pvi_raw = _decode_arr(sub[1][0])
            elif sname == "LayerElementNormal":
                for s2 in sub[2]:
                    if s2[0] == "Normals":
                        norms_arr = _decode_arr(s2[1][0]).reshape(-1, 3)
                    elif s2[0] == "NormalsIndex":
                        norms_idx = _decode_arr(s2[1][0])
                    elif s2[0] == "MappingInformationType":
                        norm_mapping = str(s2[1][0])
                    elif s2[0] == "ReferenceInformationType":
                        norm_ref = str(s2[1][0])
            elif sname == "LayerElementColor":
                for s2 in sub[2]:
                    if s2[0] == "Colors":
                        cols_arr = _decode_arr(s2[1][0]).reshape(-1, 4)
                    elif s2[0] == "ColorIndex":
                        cols_idx = _decode_arr(s2[1][0])
                    elif s2[0] == "MappingInformationType":
                        col_mapping = str(s2[1][0])
                    elif s2[0] == "ReferenceInformationType":
                        col_ref = str(s2[1][0])
            elif sname == "LayerElementUV" and uvs_arr is None:
                for s2 in sub[2]:
                    if s2[0] == "UV":
                        uvs_arr = _decode_arr(s2[1][0]).reshape(-1, 2)
                    elif s2[0] == "UVIndex":
                        uvs_idx = _decode_arr(s2[1][0])
                    elif s2[0] == "MappingInformationType":
                        uv_mapping = str(s2[1][0])
                    elif s2[0] == "ReferenceInformationType":
                        uv_ref = str(s2[1][0])
            elif sname == "LayerElementMaterial":
                for s2 in sub[2]:
                    if s2[0] == "Materials":
                        poly_mats = _decode_arr(s2[1][0])
                    elif s2[0] == "MappingInformationType":
                        mat_mapping = str(s2[1][0])

        if verts_raw is None or pvi_raw is None or len(verts_raw) == 0:
            continue

        # Transform mesh vertices & normals into canonical Y-up world bind meters
        mw = world_mats[mid]
        rot_m = mw[:3, :3]
        pos_w = ((verts_raw @ rot_m.T) + mw[:3, 3][None, :]) * coord_scale + coord_offset[None, :]
        if norms_arr is not None and len(norms_arr) > 0:
            n_w = norms_arr @ rot_m.T
            n_len = np.linalg.norm(n_w, axis=1, keepdims=True)
            n_w = n_w / np.where(n_len < 1e-8, 1.0, n_len)
        else:
            n_w = None

        u_pos, u_norm, u_col, u_uv, orig_v, tri_idx, tri_mats = _triangulate_fbx_geometry(
            pos_w,
            pvi_raw,
            n_w,
            norms_idx,
            norm_mapping,
            norm_ref,
            cols_arr,
            cols_idx,
            col_mapping,
            col_ref,
            poly_mats,
            mat_mapping,
            uvs_arr,
            uvs_idx,
            uv_mapping,
            uv_ref,
        )
        if len(tri_idx) == 0:
            continue

        n_u = len(u_pos)
        has_vcol = cols_arr is not None and len(cols_arr) > 0

        # Resolve per-vertex bone skinning (real FBX Skin deformers OR bone-parent/virtual secondary)
        if gid in geom_to_skin:
            skin_id = geom_to_skin[gid]
            n_orig = len(verts_raw)
            v_inf: list[list[tuple[int, float]]] = [[] for _ in range(n_orig)]
            for cl_id in skin_to_clusters.get(skin_id, []):
                bone_oid = cluster_to_bone.get(cl_id)
                if bone_oid is None:
                    continue
                b_canon = fbx_oid_to_canon.get(bone_oid)
                if b_canon is None or b_canon not in bone_index_by_name:
                    continue
                b_idx = bone_index_by_name[b_canon]
                c_idxs = c_wts = None
                for sub in deformers[cl_id][2]:
                    if sub[0] == "Indexes":
                        c_idxs = _decode_arr(sub[1][0])
                    elif sub[0] == "Weights":
                        c_wts = _decode_arr(sub[1][0])
                if c_idxs is None or c_wts is None:
                    continue
                for vi, wt in zip(c_idxs.tolist(), c_wts.tolist()):
                    if wt > 1e-6:
                        v_inf[vi].append((b_idx, wt))

            orig_j = np.zeros((n_orig, 4), dtype=np.float32)
            orig_w = np.zeros((n_orig, 4), dtype=np.float32)
            fallback_idx = float(bone_index_by_name.get(parent_canon, bone_index_by_name.get("hips", 0)))
            for vi, lst in enumerate(v_inf):
                if not lst:
                    orig_j[vi, 0] = fallback_idx
                    orig_w[vi, 0] = 1.0
                    continue
                if len(lst) > 4:
                    lst.sort(key=lambda x: -x[1])
                    lst = lst[:4]
                tot = sum(w for _, w in lst)
                inv_tot = 1.0 / tot if tot > 1e-8 else 1.0
                for slot, (bi, wt) in enumerate(lst):
                    orig_j[vi, slot] = float(bi)
                    orig_w[vi, slot] = float(wt * inv_tot)
            joints = orig_j[orig_v]
            weights = orig_w[orig_v]
        else:
            bname = _base_name(mname)
            joints = np.zeros((n_u, 4), dtype=np.float32)
            weights = np.zeros((n_u, 4), dtype=np.float32)

            if is_roxy_rig and mname in _PIGTAIL_RIGHT_MESHES:
                i1 = bone_index_by_name["rightPigtail1"]
                i2 = bone_index_by_name["rightPigtail2"]
                w2 = 1.0 - _smoothstep_arr(u_pos[:, 1], 4.92, 5.52)
                joints[:, 0], joints[:, 1] = float(i1), float(i2)
                weights[:, 0], weights[:, 1] = 1.0 - w2, w2
            elif is_roxy_rig and mname in _PIGTAIL_LEFT_MESHES:
                i1 = bone_index_by_name["leftPigtail1"]
                i2 = bone_index_by_name["leftPigtail2"]
                w2 = 1.0 - _smoothstep_arr(u_pos[:, 1], 4.92, 5.52)
                joints[:, 0], joints[:, 1] = float(i1), float(i2)
                weights[:, 0], weights[:, 1] = 1.0 - w2, w2
            elif is_roxy_rig and bname == "Light • outline":
                joints[:, 0] = float(bone_index_by_name["halo"])
                weights[:, 0] = 1.0
            elif is_roxy_rig and parent_canon == "hips" and (bname in _SKIRT_BASES or mname == "Lining.001"):
                i_hips = bone_index_by_name["hips"]
                i_skirt = bone_index_by_name["skirt"]
                w_sk = 1.0 - _smoothstep_arr(u_pos[:, 1], 3.30, 3.55)
                joints[:, 0], joints[:, 1] = float(i_hips), float(i_skirt)
                weights[:, 0], weights[:, 1] = 1.0 - w_sk, w_sk
            elif is_roxy_rig and parent_canon == "hips" and bname in _TOAST_BAG_BASES:
                joints[:, 0] = float(bone_index_by_name["toastBag"])
                weights[:, 0] = 1.0
            elif is_roxy_rig and parent_canon == "hips" and (bname in _BAGUETTE_BASES or mname in ("Pretzel.001", "Trim.002")):
                joints[:, 0] = float(bone_index_by_name["baguette"])
                weights[:, 0] = 1.0
            else:
                joints[:, 0] = float(bone_index_by_name.get(parent_canon, 0))
                weights[:, 0] = 1.0

        # Split triangles by material slot on this mesh
        m_list = model_to_mats.get(mid, [])
        tris_2d = tri_idx.reshape(-1, 3)
        for slot in np.unique(tri_mats):
            slot_i = int(slot)
            sub_tris = tris_2d[tri_mats == slot_i] if len(np.unique(tri_mats)) > 1 else tris_2d
            mat_fbx_id = m_list[slot_i] if slot_i < len(m_list) else (m_list[0] if m_list else -1)
            mat_idx = mat_id_to_idx.get(mat_fbx_id, 0)
            if has_vcol:
                mat_idx = _get_paint_mat_idx(mat_idx)

            flat_sub = sub_tris.ravel()
            # Compact vertex buffer if multi-material split
            if len(np.unique(tri_mats)) > 1:
                used_v, remapped = np.unique(flat_sub, return_inverse=True)
                p_pos, p_norm, p_col, p_uv = u_pos[used_v], u_norm[used_v], u_col[used_v], u_uv[used_v]
                p_j, p_w = joints[used_v], weights[used_v]
                p_idx = remapped.astype(np.uint32)
            else:
                p_pos, p_norm, p_col, p_uv, p_j, p_w, p_idx = (
                    u_pos,
                    u_norm,
                    u_col,
                    u_uv,
                    joints,
                    weights,
                    flat_sub.astype(np.uint32),
                )

            if is_roxy_rig and mname in _IRIS_LEFT_MESHES:
                facial_buckets["part_iris_left"].append((p_pos, p_norm, p_col, p_uv, p_idx, mat_idx))
            elif is_roxy_rig and mname in _IRIS_RIGHT_MESHES:
                facial_buckets["part_iris_right"].append((p_pos, p_norm, p_col, p_uv, p_idx, mat_idx))
            elif is_roxy_rig and mname in _MOUTH_OPEN_MESHES:
                facial_buckets["part_mouth_open"].append((p_pos, p_norm, p_col, p_uv, p_idx, mat_idx))
            elif is_roxy_rig and mname in _EYE_LEFT_OPEN_MESHES:
                eye_open_raw["left"].append(
                    LoadedPrimitive(p_pos, p_norm, p_col, p_j, p_w, p_idx, mat_idx, is_face=False, uv=p_uv)
                )
            elif is_roxy_rig and mname in _EYE_RIGHT_OPEN_MESHES:
                eye_open_raw["right"].append(
                    LoadedPrimitive(p_pos, p_norm, p_col, p_j, p_w, p_idx, mat_idx, is_face=False, uv=p_uv)
                )
            else:
                body_raw.append(
                    LoadedPrimitive(p_pos, p_norm, p_col, p_j, p_w, p_idx, mat_idx, is_face=(mname == "Roxy"), uv=p_uv)
                )

    # Build facial overlay parts + procedural eyelids/happy/closed mouth (legacy Roxy rig only)
    facial_parts: dict[str, LoadedFacialPart] = {}
    has_tripo_face = False
    if is_roxy_rig:
        facial_pivots = {
            "part_iris_left": np.array([-0.168, 5.316, 0.35], dtype=np.float32),
            "part_iris_right": np.array([0.168, 5.316, 0.35], dtype=np.float32),
            "part_mouth_open": np.array([0.0, 5.10, 0.35], dtype=np.float32),
        }
        hx, hy, hz = head_p
        for pname, raw_items in facial_buckets.items():
            piv = facial_pivots[pname]
            prims = [
                LoadedPrimitive(
                    pos=(pos - piv[None, :]).astype(np.float32),
                    norm=norm.astype(np.float32),
                    col=col.astype(np.float32),
                    joints=np.zeros((len(pos), 4), dtype=np.float32),
                    weights=np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (len(pos), 1)),
                    indices=idx.astype(np.uint32),
                    material_idx=mat_idx,
                    is_face=False,
                    uv=uv.astype(np.float32),
                )
                for pos, norm, col, uv, idx, mat_idx in raw_items
            ]
            facial_parts[pname] = LoadedFacialPart(
                name=pname,
                pivot_rel_head=(float(piv[0] - hx), float(piv[1] - hy), float(piv[2] - hz)),
                primitives=_merge_primitives(prims),
            )

        face_front_pos = None
        face_front_col = None
        face_prims = [p for p in body_raw if p.is_face and p.material_idx == mat_idx_by_name.get("Airbrush • blush", -1)]
        if face_prims:
            fp_pos = np.vstack([p.pos for p in face_prims])
            fp_col = np.vstack([p.col for p in face_prims])
            f_mask = (fp_pos[:, 2] > 0.15) & (fp_pos[:, 1] > 4.95) & (fp_pos[:, 1] < 5.55)
            if np.any(f_mask):
                face_front_pos = fp_pos[f_mask]
                face_front_col = fp_col[f_mask]

        facial_parts.update(_build_procedural_facial_parts(head_p, mat_idx_by_name, face_front_pos, face_front_col))

        part_anchors = {
            "head_top": (0.0, 1.32, 0.15),
            "eye_center": (0.0, 0.28, 0.35),
            "head_center": (0.0, 0.38, 0.05),
            "hp_left": (-0.45, 0.26, 0.05),
            "hp_right": (0.45, 0.26, 0.05),
            "toast": (-0.68, 3.25, 0.68),
            "baguette": (0.64, 3.05, 0.45),
        }
    else:
        for bp in body_raw:
            _annotate_tripo_face(bp, head_p)
            tex_p = materials[bp.material_idx].base_color_tex if bp.material_idx < len(materials) else None
            _reskin_tripo_toast_bag(bp, bone_index_by_name, tex_p)
            if tex_p and tex_p.name == "anime_girl_3d_model_basecolor.jpg":
                _add_crossbody_strap(bp, bone_index_by_name)
        has_tripo_face = len(body_raw) > 0
        head_top_y = max(0.85, float(_tail_for("head")[1] - head_p[1]) + 0.35) if "head" in fbx_pos_m else 1.2
        part_anchors = {
            "head_top": (-0.033, head_top_y, 0.12),
            "eye_center": (-0.033, 0.174, 0.34),
            "head_center": (-0.033, 0.24, 0.05),
            "toast": (-0.45, 3.16, 0.55),
        }

    return LoadedFBXModel(
        bone_specs=bone_specs,
        materials=materials,
        body_primitives=_merge_primitives(body_raw),
        eye_open_primitives={k: _merge_primitives(v) for k, v in eye_open_raw.items()},
        facial_parts=facial_parts,
        part_anchors=part_anchors,
        has_tripo_face=has_tripo_face,
        head_origin=(float(head_p[0]), float(head_p[1]), float(head_p[2])),
    )
