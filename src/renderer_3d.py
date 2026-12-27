"""60 FPS OpenGL 3.3 Core renderer for the humanoid-rigged 3D Roxy model."""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shiboken6
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QMatrix4x4,
    QOffscreenSurface,
    QOpenGLContext,
    QPainter,
    QPainterPath,
    QPen,
    QSurfaceFormat,
    QVector3D,
)
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLFunctions_3_3_Core,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)

from .config import MODEL_3D_PATH
from .fbx_loader import load_fbx_model
from .physics import Particle, RigState
from .skeleton import MAX_BONES, Skeleton, SkeletonPose, compute_mesh_skinning

GL_FLOAT = 0x1406
GL_UNSIGNED_INT = 0x1405
GL_TRIANGLES = 0x0004
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100
GL_DEPTH_TEST = 0x0B71
GL_CULL_FACE = 0x0B44
GL_TEXTURE0 = 0x84C0
_ZERO_PTR = shiboken6.VoidPtr(0)

VERT_SRC = """#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec4 aColor;
layout(location = 3) in vec4 aJoints;
layout(location = 4) in vec4 aWeights;
<<<<<<< HEAD
layout(location = 5) in vec2 aUV;
layout(location = 6) in vec4 aFaceData;
=======
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

uniform mat4 uModel;
uniform mat4 uViewProj;
uniform mat3 uNormalMat;
uniform float uUseSkinning;
<<<<<<< HEAD
uniform mat4 uJoints[80];
uniform vec3 uHeadOrigin;
uniform float uMouthClose;
=======
uniform mat4 uJoints[32];
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

out vec3 vWorldPos;
out vec3 vNormal;
out vec4 vColor;
out vec2 vUV;
out vec3 vHeadRel;
out vec4 vFaceData;

void main() {
    vec4 localPos = vec4(aPos, 1.0);
    vec3 localNorm = aNormal;
<<<<<<< HEAD
    if (aFaceData.y > 0.001 && uMouthClose > 0.001) {
        localPos.z += aFaceData.z * uMouthClose;
        localNorm = normalize(mix(localNorm, vec3(0.0, -0.18, 0.98), clamp(aFaceData.y * uMouthClose * 0.92, 0.0, 0.95)));
    }
=======
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
    if (uUseSkinning > 0.5) {
        mat4 skinMat =
            aWeights.x * uJoints[int(aJoints.x + 0.5)] +
            aWeights.y * uJoints[int(aJoints.y + 0.5)] +
            aWeights.z * uJoints[int(aJoints.z + 0.5)] +
            aWeights.w * uJoints[int(aJoints.w + 0.5)];
        localPos = skinMat * localPos;
        localNorm = mat3(skinMat) * localNorm;
    }
    vec4 wp = uModel * localPos;
    vWorldPos = wp.xyz;
    vNormal = normalize(uNormalMat * localNorm);
    vColor = aColor;
    vUV = aUV;
    vHeadRel = aPos - uHeadOrigin;
    vFaceData = aFaceData;
    gl_Position = uViewProj * wp;
}
"""

FRAG_SRC = """#version 330 core
in vec3 vWorldPos;
in vec3 vNormal;
in vec4 vColor;
in vec2 vUV;
in vec3 vHeadRel;
in vec4 vFaceData;

uniform vec3 uCamPos;
uniform vec4 uBaseColor;
uniform float uRoughness;
uniform float uMetallic;
uniform float uBlushBoost;
uniform sampler2D uBaseColorTex;
uniform float uHasBaseColorTex;
uniform sampler2D uRoughnessTex;
uniform float uHasRoughnessTex;
uniform sampler2D uMetallicTex;
uniform float uHasMetallicTex;

uniform float uTripoFace;
uniform vec2 uEyeLook;
uniform vec2 uEyeBlink;
uniform float uEyeHappy;
uniform float uIrisScale;
uniform float uMouthClose;
uniform float uMouthMode;

out vec4 FragColor;

vec3 aces_tonemap(vec3 x) {
    float a = 2.51;
    float b = 0.03;
    float c = 2.43;
    float d = 0.59;
    float e = 0.14;
    return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0, 1.0);
}

void apply_tripo_face(inout vec3 srgb_col, inout float rough, out float eye_flat_n) {
    eye_flat_n = 0.0;
    vec3 eye_skin = mix(
        vec3(0.922, 0.752, 0.616),
        vec3(0.930, 0.774, 0.634),
        clamp((vHeadRel.y - 0.105) / 0.145, 0.0, 1.0)
    );
    vec3 mouth_skin = mix(
        vec3(0.937, 0.769, 0.631),
        vec3(0.949, 0.800, 0.647),
        clamp((vHeadRel.y + 0.10) / 0.12, 0.0, 1.0)
    );
    if (uBlushBoost > 0.001 && vFaceData.w > 0.01) {
        vec3 blush_tint = vec3(0.99, 0.50, 0.46);
        float ba = clamp(vFaceData.w * uBlushBoost * 0.45, 0.0, 0.45);
        srgb_col = mix(srgb_col, blush_tint, ba);
        eye_skin = mix(eye_skin, blush_tint, ba);
        mouth_skin = mix(mouth_skin, blush_tint, ba);
    }

    // --- Eyes (gaze + blink + happy/wink/sleepy) ---
    if (vFaceData.x > 0.05 && vHeadRel.y > 0.088 && vHeadRel.y < 0.268) {
        float is_right = step(-0.033, vHeadRel.x);
        float cx = mix(-0.191, 0.125, is_right);
        float dx = (vHeadRel.x - cx) / 0.080;
        float outer_side = mix(-dx, dx, is_right);
        float dx_limit = mix(1.12, 1.46, smoothstep(-0.15, 0.45, outer_side));
        if (abs(dx) < dx_limit + 0.06) {
            float y_bot = 0.108 + 0.042 * dx * dx;
            float y_top = 0.224 - 0.044 * dx * dx;
            float open_m =
                smoothstep(-0.004, 0.003, vHeadRel.y - y_bot) *
                smoothstep(-0.004, 0.003, y_top - vHeadRel.y) *
                smoothstep(1.06, 0.94, abs(dx));

            float tex_luma = dot(srgb_col, vec3(0.299, 0.587, 0.114));
            // Feathered oval covering eye opening + upper eyelid crease + lower lid shadow (stays below hair bangs)
            float r_oval = length(vec2(dx / 1.18, (vHeadRel.y - 0.172) / 0.072));
            float hair_guard = smoothstep(0.248 - 0.022 * dx * dx, 0.232 - 0.022 * dx * dx, vHeadRel.y);
            float oval_cover = smoothstep(1.16, 0.78, r_oval) * hair_guard;
            // Extra dark-lash-wing cleanup for outer corners without touching golden side hair
            float wing_cover =
                smoothstep(-0.020, 0.002, vHeadRel.y - (y_top - 0.035)) *
                hair_guard *
                smoothstep(0.48, 0.22, tex_luma) *
                smoothstep(dx_limit, dx_limit - 0.14, abs(dx));

            vec3 lash_col = vec3(0.14, 0.06, 0.03);

            if (uEyeHappy > 0.5) {
                float cover = clamp(max(max(open_m, oval_cover), wing_cover), 0.0, 1.0);
                srgb_col = mix(srgb_col, eye_skin, cover);
                rough = mix(rough, 0.78, cover);
                eye_flat_n = cover * 0.45;
                float y_arch = 0.188 - 0.052 * dx * dx;
                float lash_w = mix(0.0110, 0.0046, smoothstep(0.0, 1.0, abs(dx)));
                float arch_m =
                    smoothstep(lash_w, lash_w * 0.28, abs(vHeadRel.y - y_arch)) *
                    smoothstep(1.06, 0.84, abs(dx));
                srgb_col = mix(srgb_col, lash_col, arch_m);
            } else {
                if (open_m > 0.001) {
                    vec3 sclera = mix(
                        vec3(0.96, 0.93, 0.91),
                        vec3(0.75, 0.69, 0.70),
                        smoothstep(y_top - 0.026, y_top, vHeadRel.y)
                    );
                    vec2 ic = vec2(cx + uEyeLook.x * 0.028, 0.172 - uEyeLook.y * 0.018);
                    vec2 ip = (vHeadRel.xy - ic) / max(0.5, uIrisScale);
                    ip.x /= 0.050;
                    ip.y /= 0.054;
                    float r_i = length(ip);

                    float iris_alpha = smoothstep(1.04, 0.94, r_i);
                    float ty = clamp((ip.y + 0.85) / 1.70, 0.0, 1.0);
                    vec3 iris_col = mix(vec3(0.97, 0.75, 0.27), vec3(0.30, 0.13, 0.05), smoothstep(0.18, 0.78, ty));
                    float glow_ring = smoothstep(0.86, 0.55, r_i) * smoothstep(0.45, 0.10, ty);
                    iris_col = mix(iris_col, vec3(1.0, 0.89, 0.52), glow_ring * 0.65);

                    float rim_m = smoothstep(0.78, 0.91, r_i);
                    iris_col = mix(iris_col, lash_col, rim_m);

                    float pupil_m = smoothstep(0.46, 0.36, r_i);
                    iris_col = mix(iris_col, vec3(0.08, 0.03, 0.02), pupil_m);

                    float hl1 = smoothstep(0.27, 0.18, length(ip - vec2(-0.33, 0.33)));
                    float hl2 = smoothstep(0.13, 0.07, length(ip - vec2(0.31, -0.30)));
                    iris_col = mix(iris_col, vec3(1.0, 0.99, 0.97), clamp(hl1 + hl2, 0.0, 1.0));

                    vec3 eye_col = mix(sclera, iris_col, iris_alpha);
                    srgb_col = mix(srgb_col, eye_col, open_m);
                    rough = mix(rough, mix(0.42, 0.16, iris_alpha), open_m);
                }

                float blink_amt = clamp(mix(uEyeBlink.x, uEyeBlink.y, is_right), 0.0, 1.0);
                if (blink_amt > 0.015) {
                    float y_closed = 0.152 + 0.020 * dx * dx;
                    float lid_y = mix(y_top + 0.002, y_closed, blink_amt);
                    float lower_y = mix(y_bot - 0.004, y_closed, smoothstep(0.32, 0.95, blink_amt));
                    float above_lid = smoothstep(-0.004, 0.004, vHeadRel.y - lid_y);
                    float below_lid = smoothstep(-0.004, 0.004, lower_y - vHeadRel.y);
                    float lid_cover = open_m * max(above_lid, below_lid);
                    // Feather out upper crease & lower lid shadow cleanly as eye closes
                    float full_close_fade = smoothstep(0.45, 0.95, blink_amt);
                    float crease_cover = max(wing_cover * smoothstep(0.01, 0.14, blink_amt), oval_cover * full_close_fade);
                    // Also cover upper lash shadow right above lid during mid-blink
                    float upper_shadow_cover = oval_cover * above_lid * smoothstep(0.01, 0.16, blink_amt);
                    float skin_m = clamp(max(lid_cover, max(crease_cover, upper_shadow_cover)), 0.0, 1.0);
                    srgb_col = mix(srgb_col, eye_skin, skin_m);
                    rough = mix(rough, 0.78, skin_m);
                    eye_flat_n = skin_m * 0.45;

                    float lash_center_w = mix(0.0115, 0.0088, blink_amt);
                    float lash_w = mix(lash_center_w, 0.0042, smoothstep(0.0, 0.98, abs(dx)));
                    float line_m =
                        smoothstep(lash_w, lash_w * 0.28, abs(vHeadRel.y - lid_y)) *
                        smoothstep(1.04, 0.84, abs(dx)) *
                        smoothstep(0.015, 0.10, blink_amt);
                    srgb_col = mix(srgb_col, lash_col, line_m);
                }
            }
        }
    }

    // --- Mouth (close / cat / surprised / sleepy) ---
    if (vFaceData.y > 0.01 && uMouthClose > 0.01) {
        float tex_luma = dot(srgb_col, vec3(0.299, 0.587, 0.114));
        float tex_rg = srgb_col.r - srgb_col.g;
        float mouth_interior = max(smoothstep(0.09, 0.18, tex_rg), smoothstep(0.79, 0.62, tex_luma));
        float mouth_cover = clamp(vFaceData.y * uMouthClose * max(mouth_interior, smoothstep(0.60, 0.92, vFaceData.y)), 0.0, 1.0);
        srgb_col = mix(srgb_col, mouth_skin, mouth_cover);
        rough = mix(rough, 0.78, mouth_cover);

        if (vFaceData.y > 0.20) {
            float mdx = vHeadRel.x + 0.035;
            vec3 line_col = vec3(0.36, 0.15, 0.10);
            float draw_w = smoothstep(0.20, 0.55, vFaceData.y) * uMouthClose;
            if (uMouthMode > 2.5 && uMouthMode < 3.5) {
                // Surprised small 'o' mouth
                float ro = length(vec2(mdx / 0.020, (vHeadRel.y + 0.026) / 0.024));
                float fill_m = smoothstep(1.05, 0.80, ro) * draw_w;
                float rim_m = smoothstep(1.12, 0.92, ro) * smoothstep(0.68, 0.88, ro) * draw_w;
                srgb_col = mix(srgb_col, vec3(0.82, 0.38, 0.35), fill_m);
                srgb_col = mix(srgb_col, line_col, rim_m);
            } else if (uMouthMode > 1.5 && uMouthMode < 2.5) {
                // Playful ':3' cat mouth (center peak, twin lobes, upturned corners)
                float cy = -0.025 + 0.005 * cos(mdx * 3.14159 / 0.021);
                float line_m = smoothstep(0.0050, 0.0016, abs(vHeadRel.y - cy)) * smoothstep(0.044, 0.035, abs(mdx)) * draw_w;
                srgb_col = mix(srgb_col, line_col, line_m);
            } else if (uMouthMode > 3.5) {
                // Soft sleepy mouth line
                float sy = -0.026 + 0.5 * mdx * mdx;
                float line_m = smoothstep(0.0046, 0.0016, abs(vHeadRel.y - sy)) * smoothstep(0.028, 0.020, abs(mdx)) * draw_w;
                srgb_col = mix(srgb_col, line_col, line_m);
            } else {
                // Neutral closed gentle smile
                float my = -0.026 + 3.2 * mdx * mdx;
                float line_m = smoothstep(0.0052, 0.0018, abs(vHeadRel.y - my)) * smoothstep(0.044, 0.033, abs(mdx)) * draw_w;
                srgb_col = mix(srgb_col, line_col, line_m);
            }
        }
    }
}

void main() {
    vec2 uv = vec2(vUV.x, 1.0 - vUV.y);
    float rough = uRoughness;
    if (uHasRoughnessTex > 0.5) {
        rough = texture(uRoughnessTex, uv).r;
    }
    vec3 albedo = uBaseColor.rgb * vColor.rgb;
    float eye_flat_n = 0.0;
    if (uHasBaseColorTex > 0.5) {
        vec3 tex_srgb = texture(uBaseColorTex, uv).rgb;
        if (uTripoFace > 0.5) {
            // Recover fine lines lost to trilinear filtering, retaining mipmaps.
            vec3 detail = texture(uBaseColorTex, uv, -0.55).rgb;
            vec3 coarse = texture(uBaseColorTex, uv, 0.75).rgb;
            tex_srgb = clamp(detail + clamp((detail - coarse) * 0.32, -0.045, 0.045), 0.0, 1.0);
            apply_tripo_face(tex_srgb, rough, eye_flat_n);
        }
        albedo *= pow(max(tex_srgb, vec3(0.0)), vec3(2.2));
    }
    if (uBlushBoost > 0.001 && uTripoFace < 0.5) {
        float pinkness = max(0.0, vColor.r - vColor.b);
        vec3 warm_blush = vec3(1.0, 0.34, 0.30);
        albedo = mix(albedo, warm_blush, clamp(pinkness * 2.2 * uBlushBoost, 0.0, 0.55));
    }

    float metal = uMetallic;
    if (uHasMetallicTex > 0.5) {
        metal = texture(uMetallicTex, uv).r;
    }

    vec3 N = normalize(vNormal);
    if (!gl_FrontFacing) N = -N;
    if (eye_flat_n > 0.001) {
        vec3 smooth_eye_n = normalize(vNormal + vec3(0.0, 0.22, 0.25));
        N = normalize(mix(N, smooth_eye_n, eye_flat_n));
    }
    vec3 V = normalize(uCamPos - vWorldPos);

    vec3 L1 = normalize(vec3(-0.55, 0.45, 0.72));
    vec3 C1 = vec3(1.0, 0.87, 0.76) * 0.96;
    vec3 L2 = normalize(vec3(0.65, 0.18, 0.68));
    vec3 C2 = vec3(0.76, 0.85, 1.0) * 0.44;
    vec3 L3 = normalize(vec3(0.55, 0.55, -0.65));
    vec3 C3 = vec3(1.0, 0.75, 0.38) * 1.05;
    vec3 L4 = normalize(vec3(-0.62, 0.35, -0.65));
    vec3 C4 = vec3(0.74, 0.68, 1.0) * 0.55;

    vec3 diffuse_base = albedo * (1.0 - metal * 0.75);
    vec3 f0 = mix(vec3(0.04), albedo, metal);
    float spec_pow = mix(96.0, 8.0, clamp(rough, 0.05, 1.0));
    float spec_strength = mix(0.45, 0.06, clamp(rough, 0.05, 1.0));

    vec3 lit = albedo * vec3(0.22, 0.17, 0.22);

    float ndl1 = dot(N, L1);
    float wrap1 = smoothstep(-0.28, 0.88, ndl1) * 0.85 + max(ndl1, 0.0) * 0.15;
    vec3 H1 = normalize(L1 + V);
    float sp1 = pow(max(dot(N, H1), 0.0), spec_pow) * spec_strength;
    lit += diffuse_base * C1 * wrap1 + mix(f0, vec3(1.0), 0.35) * C1 * sp1 * max(ndl1 + 0.2, 0.0);

    float ndl2 = dot(N, L2);
    float wrap2 = smoothstep(-0.35, 0.9, ndl2);
    lit += diffuse_base * C2 * wrap2;

    float fresnel = pow(1.0 - max(dot(N, V), 0.0), 3.2);
    float rim3 = max(dot(N, L3), 0.0) * 0.55 + fresnel * max(dot(V, -L3) * 0.5 + 0.5, 0.0) * 0.75;
    float rim4 = max(dot(N, L4), 0.0) * 0.45 + fresnel * max(dot(V, -L4) * 0.5 + 0.5, 0.0) * 0.60;
    lit += (diffuse_base * 0.7 + f0 * 0.6) * (C3 * rim3 + C4 * rim4);

    float luma = dot(lit, vec3(0.2126, 0.7152, 0.0722));
    lit = mix(lit, vec3(luma) * vec3(1.0, 0.97, 0.90), smoothstep(1.1, 3.8, luma) * 0.55);
    vec3 tone = aces_tonemap(lit);
    vec3 srgb = pow(tone, vec3(1.0 / 2.2));
    FragColor = vec4(srgb, 1.0);
}
"""

_SKINNED_NODE_NAMES = frozenset(
    {
        "body_mesh",
        "arm_left_mesh",
        "arm_right_mesh",
        "pigtail_left_mesh",
        "pigtail_right_mesh",
        "head_mesh",
        "Roxy",
        "halo_mesh",
        "toast_bag_mesh",
        "baguette_mesh",
    }
<<<<<<< HEAD
)
=======
    FragColor = vec4(col, 1.0);
}
"""

COMPOSITE_FRAG_SRC = """#version 330 core
in vec2 vUv;
uniform sampler2D uSceneTex;
uniform sampler2D uBloomTex;
uniform float uBloomStrength;
out vec4 FragColor;

void main() {
    vec4 scene = texture(uSceneTex, vUv);
    vec3 bloom = texture(uBloomTex, vUv).rgb * uBloomStrength;
    vec3 bloom_srgb = pow(clamp(bloom, 0.0, 1.0), vec3(1.0 / 2.2));
    float bloom_a = max(bloom_srgb.r, max(bloom_srgb.g, bloom_srgb.b)) * 0.50;
    float out_a = clamp(scene.a + bloom_a * (1.0 - scene.a), 0.0, 1.0);
    // Output valid premultiplied RGBA matching Format_ARGB32_Premultiplied
    vec3 out_rgb = scene.rgb * scene.a + bloom_srgb * 0.50 * (1.0 - scene.a * 0.45);
    FragColor = vec4(clamp(out_rgb, vec3(0.0), vec3(out_a)), out_a);
}
"""
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687


@dataclass
class _MaterialData:
    name: str
    base_color: tuple[float, float, float, float]
    roughness: float
    metallic: float
    base_color_tex_path: Path | None = None
    roughness_tex_path: Path | None = None
    metallic_tex_path: Path | None = None
    base_color_tex: QOpenGLTexture | None = None
    roughness_tex: QOpenGLTexture | None = None
    metallic_tex: QOpenGLTexture | None = None


@dataclass
class _PrimitiveGPU:
    vao: QOpenGLVertexArrayObject
    vbo: QOpenGLBuffer
    ibo: QOpenGLBuffer
    index_count: int
    material_idx: int


_SKINNED_NODE_NAMES = frozenset(
    {
        "body_mesh",
        "arm_left_mesh",
        "arm_right_mesh",
        "pigtail_left_mesh",
        "pigtail_right_mesh",
        "head_mesh",
        "Roxy",
        "halo_mesh",
        "toast_bag_mesh",
        "baguette_mesh",
    }
)


@dataclass
class _NodeData:
    name: str
    translation: tuple[float, float, float]
    children: list[int]
    mesh_idx: int | None


class Character3DRenderer:
<<<<<<< HEAD
    """Loads the rigged 3D Roxy model (FBX/GLB), builds its humanoid skeleton, and renders 60 FPS via OpenGL."""
=======
    """Loads rigged roxy_v2.glb, builds skeletal skinning, and renders 60 FPS frames via OpenGL."""
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

    canvas_w: int = 864
    canvas_h: int = 1152

    def __init__(self, model_path: Path = MODEL_3D_PATH) -> None:
        self.model_path = model_path
        self.feet_anchor = QPointF(self.canvas_w * 0.5, self.canvas_h * 0.932)
        self.skeleton = Skeleton()
        self.show_bones: bool = False

        self._materials: list[_MaterialData] = []
        self._nodes: list[_NodeData] = []
        self._root_nodes: list[int] = []
        self._node_by_name: dict[str, int] = {}
        self._mesh_primitives: dict[int, list[_PrimitiveGPU]] = {}
        self._raw_meshes: list[list[tuple[np.ndarray, np.ndarray, int]]] = []
<<<<<<< HEAD
        self._eye_open_raw: dict[str, list[tuple[np.ndarray, np.ndarray, int]]] = {"left": [], "right": []}
        self._eye_open_prims: dict[str, list[_PrimitiveGPU]] = {"left": [], "right": []}
        self._skinned_meshes: list[tuple[str, int]] = []
        self._facial_root_idx: int | None = None
        self._has_tripo_face: bool = False
        self._head_origin: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._part_anchors: dict[str, tuple[float, float, float]] = {
            "head_top": (0.0, 1.32, 0.15),
            "eye_center": (0.0, 0.28, 0.35),
            "head_center": (0.0, 0.38, 0.05),
            "hp_left": (-0.45, 0.26, 0.05),
            "hp_right": (0.45, 0.26, 0.05),
            "toast": (-0.68, 3.25, 0.68),
            "baguette": (0.64, 3.05, 0.45),
        }
        self._textures: list[QOpenGLTexture] = []
=======
        self._skinned_meshes: list[tuple[str, int]] = []
        self._facial_root_idx: int | None = None
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

        if model_path.suffix.lower() == ".fbx":
            self._load_fbx(model_path)
        else:
            self._load_glb(model_path)

        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setAlphaBufferSize(8)
        fmt.setDepthBufferSize(24)

        self._ctx = QOpenGLContext()
        self._ctx.setFormat(fmt)
        if not self._ctx.create():
            raise RuntimeError("Failed to create OpenGL 3.3 Core context for 3D companion")

        self._surface = QOffscreenSurface()
        self._surface.setFormat(self._ctx.format())
        self._surface.create()

        self._gl = QOpenGLFunctions_3_3_Core()
        self._prog_main: QOpenGLShaderProgram | None = None
        self._u_joints: list[int] = []

        self._fbo_size: tuple[int, int] = (0, 0)
        self._fbo_msaa: QOpenGLFramebufferObject | None = None
        self._fbo_scene: QOpenGLFramebufferObject | None = None

        self._last_vp = QMatrix4x4()
        self._last_body_mat = QMatrix4x4()
        self._last_head_mat = QMatrix4x4()
        self._last_toast_mat = QMatrix4x4()
        self._last_bag_mat = QMatrix4x4()
        self._last_bone_worlds: list[QMatrix4x4] = []
        self._last_render_size = (self.canvas_w, self.canvas_h)

        self._init_gl()

    def _load_fbx(self, path: Path) -> None:
        loaded = load_fbx_model(path)
        self.skeleton = Skeleton(loaded.bone_specs)
        self._part_anchors = dict(loaded.part_anchors)

        for mat in loaded.materials:
            self._materials.append(
                _MaterialData(
                    name=mat.name,
                    base_color=mat.base_color,
                    roughness=mat.roughness,
                    metallic=mat.metallic,
                    base_color_tex_path=mat.base_color_tex,
                    roughness_tex_path=mat.roughness_tex,
                    metallic_tex_path=mat.metallic_tex,
                )
            )

        self._has_tripo_face = bool(loaded.has_tripo_face)
        self._head_origin = loaded.head_origin

        def _pack_prims(prims) -> list[tuple[np.ndarray, np.ndarray, int]]:
            packed: list[tuple[np.ndarray, np.ndarray, int]] = []
            for p in prims:
                uv = p.uv if p.uv is not None else np.zeros((len(p.pos), 2), dtype=np.float32)
                fd = p.face_data if p.face_data is not None else np.zeros((len(p.pos), 4), dtype=np.float32)
                interleaved = np.hstack([p.pos, p.norm, p.col, p.joints, p.weights, uv, fd]).astype(np.float32)
                packed.append((interleaved, p.indices, p.material_idx))
            return packed

        non_face_prims = [p for p in loaded.body_primitives if not p.is_face]
        face_prims = [p for p in loaded.body_primitives if p.is_face]

        self._raw_meshes.append(_pack_prims(non_face_prims))
        self._skinned_meshes.append(("body_mesh", 0))
        if face_prims:
            self._raw_meshes.append(_pack_prims(face_prims))
            self._skinned_meshes.append(("Roxy", len(self._raw_meshes) - 1))

        for side_key in ("left", "right"):
            self._eye_open_raw[side_key] = _pack_prims(loaded.eye_open_primitives.get(side_key, []))

        if loaded.facial_parts and "head" in self.skeleton.by_name:
            head_idx = len(self._nodes)
            head_child_indices: list[int] = []
            for pname, fpart in loaded.facial_parts.items():
                mesh_idx = len(self._raw_meshes)
                self._raw_meshes.append(_pack_prims(fpart.primitives))
                node_idx = len(self._nodes)
                self._nodes.append(
                    _NodeData(
                        name=pname,
                        translation=fpart.pivot_rel_head,
                        children=[],
                        mesh_idx=mesh_idx,
                    )
                )
                self._node_by_name[pname] = node_idx
                head_child_indices.append(node_idx)

            self._nodes.append(
                _NodeData(
                    name="part_head",
                    translation=self.skeleton.by_name["head"].head_pos,
                    children=head_child_indices,
                    mesh_idx=None,
                )
            )
            self._node_by_name["part_head"] = head_idx + len(head_child_indices)
            self._facial_root_idx = self._node_by_name["part_head"]
            self._root_nodes = [self._facial_root_idx]
        else:
            self._facial_root_idx = None
            self._root_nodes = []

    def _load_glb(self, path: Path) -> None:
        raw = path.read_bytes()
        magic, _ver, _length = struct.unpack_from("<III", raw, 0)
        if magic != 0x46546C67:
            raise ValueError(f"Invalid GLB file: {path}")
        c0_len, _ = struct.unpack_from("<II", raw, 12)
        gltf = json.loads(raw[20 : 20 + c0_len].decode("utf-8"))
        c1_len, _ = struct.unpack_from("<II", raw, 20 + c0_len)
        bin_buf = raw[28 + c0_len : 28 + c0_len + c1_len]

        accs = gltf["accessors"]
        bvs = gltf["bufferViews"]
        comp_dtype = {
            5120: np.int8,
            5121: np.uint8,
            5122: np.int16,
            5123: np.uint16,
            5125: np.uint32,
            5126: np.float32,
        }
        type_count = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}

        def read_accessor(idx: int) -> np.ndarray:
            acc = accs[idx]
            bv = bvs[acc["bufferView"]]
            offset = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
            n = acc["count"]
            k = type_count[acc["type"]]
            dt = comp_dtype[acc["componentType"]]
            arr = np.frombuffer(bin_buf, dtype=dt, count=n * k, offset=offset)
            return arr.reshape(n, k) if k > 1 else arr

        for mat in gltf.get("materials", []):
            pbr = mat.get("pbrMetallicRoughness", {})
            bc = pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0])
            self._materials.append(
                _MaterialData(
                    name=mat.get("name", ""),
                    base_color=(float(bc[0]), float(bc[1]), float(bc[2]), float(bc[3])),
                    roughness=float(pbr.get("roughnessFactor", 0.5)),
                    metallic=float(pbr.get("metallicFactor", 0.0)),
                )
            )
        if not self._materials:
            self._materials.append(_MaterialData("default", (1, 1, 1, 1), 0.5, 0.0))

<<<<<<< HEAD
        arm_left_mesh_idx: int | None = None
        arm_right_mesh_idx: int | None = None
=======
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        for idx, node in enumerate(gltf.get("nodes", [])):
            t = node.get("translation", [0.0, 0.0, 0.0])
            nd = _NodeData(
                name=node.get("name", f"node_{idx}"),
                translation=(float(t[0]), float(t[1]), float(t[2])),
                children=list(node.get("children", [])),
                mesh_idx=node.get("mesh"),
            )
            self._nodes.append(nd)
            self._node_by_name[nd.name] = idx
<<<<<<< HEAD
            if nd.mesh_idx is not None:
                if nd.name == "arm_left_mesh":
                    arm_left_mesh_idx = nd.mesh_idx
                elif nd.name == "arm_right_mesh":
                    arm_right_mesh_idx = nd.mesh_idx
=======
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

        scenes = gltf.get("scenes", [])
        scene_idx = gltf.get("scene", 0)
        self._root_nodes = list(scenes[scene_idx].get("nodes", [])) if scenes else [0]
        self._facial_root_idx = self._node_by_name.get("part_head")

<<<<<<< HEAD
=======
        # Map each mesh index to its node name and bind-pose world translation
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        mesh_node_info: dict[int, tuple[str, np.ndarray]] = {}

        def _walk_offsets(node_idx: int, acc_offset: np.ndarray) -> None:
            nd = self._nodes[node_idx]
            cur = acc_offset + np.array(nd.translation, dtype=np.float32)
            if nd.mesh_idx is not None:
                mesh_node_info[nd.mesh_idx] = (nd.name, cur)
                if nd.name in _SKINNED_NODE_NAMES:
                    self._skinned_meshes.append((nd.name, nd.mesh_idx))
            for ch in nd.children:
                _walk_offsets(ch, cur)

        for r_idx in self._root_nodes:
            _walk_offsets(r_idx, np.zeros(3, dtype=np.float32))

<<<<<<< HEAD
        # Step 1: decode raw geometry arrays per mesh
        decoded_meshes: list[list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]]] = []
        for mesh in gltf.get("meshes", []):
=======
        for mesh_idx, mesh in enumerate(gltf.get("meshes", [])):
            node_name, world_off = mesh_node_info.get(mesh_idx, ("", np.zeros(3, dtype=np.float32)))
            is_skinned = node_name in _SKINNED_NODE_NAMES
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
            prims = []
            for p in mesh.get("primitives", []):
                attrs = p["attributes"]
                pos = read_accessor(attrs["POSITION"]).astype(np.float32)
                if is_skinned:
                    pos = pos + world_off
                n_verts = len(pos)
                if "NORMAL" in attrs:
                    norm = read_accessor(attrs["NORMAL"]).astype(np.float32)
                else:
                    norm = np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float32), (n_verts, 1))

                if "COLOR_0" in attrs:
                    raw_col = read_accessor(attrs["COLOR_0"])
                    if raw_col.dtype == np.uint8:
                        col_f = raw_col.astype(np.float32) / 255.0
                    elif raw_col.dtype == np.uint16:
                        col_f = raw_col.astype(np.float32) / 65535.0
                    else:
                        col_f = raw_col.astype(np.float32)
                    if col_f.shape[1] == 3:
                        col = np.hstack([col_f, np.ones((n_verts, 1), dtype=np.float32)])
                    else:
                        col = col_f
                else:
                    col = np.ones((n_verts, 4), dtype=np.float32)

                if "indices" in p:
                    indices = read_accessor(p["indices"]).astype(np.uint32).ravel()
                else:
                    indices = np.arange(n_verts, dtype=np.uint32)
                mat_idx = int(p.get("material", 0))
<<<<<<< HEAD
                prims.append((pos, norm, col, indices, mat_idx))
            decoded_meshes.append(prims)

        # Step 2: replace peace-sign +X arm with relaxed mirrored -X arm (no backwards sleeve text)
        if arm_left_mesh_idx is not None and arm_right_mesh_idx is not None:
            relaxed_plus_x: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]] = []
            for pos, norm, col, indices, mat_idx in decoded_meshes[arm_left_mesh_idx]:
                mat_name = self._materials[mat_idx].name if mat_idx < len(self._materials) else ""
                if mat_name == "Catchlight":
                    continue
                tris = indices.reshape(-1, 3)
                if mat_name == "Tangerine":
                    tri_y = pos[tris, 1].mean(axis=1)
                    tris = tris[tri_y < -1.32]
                    if len(tris) == 0:
                        continue
                m_pos = pos.copy()
                m_pos[:, 0] = -m_pos[:, 0]
                m_norm = norm.copy()
                m_norm[:, 0] = -m_norm[:, 0]
                relaxed_plus_x.append((m_pos, m_norm, col, tris[:, ::-1].ravel().copy(), mat_idx))
            decoded_meshes[arm_right_mesh_idx] = relaxed_plus_x

        # Step 3: transform skinned meshes to bind world space, compute humanoid skin weights, and split open eyes
        for mesh_idx, raw_prims in enumerate(decoded_meshes):
            node_name, world_off = mesh_node_info.get(mesh_idx, ("", np.zeros(3, dtype=np.float32)))
            is_skinned = node_name in _SKINNED_NODE_NAMES
            prims = []
            for pos, norm, col, indices, mat_idx in raw_prims:
                n_verts = len(pos)
                mat_name = self._materials[mat_idx].name if mat_idx < len(self._materials) else ""
                if is_skinned:
                    pos_use = pos + world_off
                    joints, weights = compute_mesh_skinning(self.skeleton, node_name, pos_use, indices, mat_name)
                else:
                    pos_use = pos
=======
                mat_name = self._materials[mat_idx].name if mat_idx < len(self._materials) else ""

                if is_skinned:
                    joints, weights = compute_mesh_skinning(self.skeleton, node_name, pos, indices, mat_name)
                else:
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
                    joints = np.zeros((n_verts, 4), dtype=np.float32)
                    weights = np.zeros((n_verts, 4), dtype=np.float32)
                    weights[:, 0] = 1.0

<<<<<<< HEAD
                uv = np.zeros((n_verts, 2), dtype=np.float32)
                fd = np.zeros((n_verts, 4), dtype=np.float32)
                interleaved = np.hstack([pos_use, norm, col, joints, weights, uv, fd]).astype(np.float32)

                # Separate open-eye sclera & lashes out of head_mesh so they hide cleanly when eyes close
                if node_name == "head_mesh" and mat_name in ("Porcelain", "Espresso"):
                    tris = indices.reshape(-1, 3)
                    tri_x = pos_use[tris, 0].mean(axis=1)
                    for side_key, tri_mask in (("left", tri_x < 0.0), ("right", tri_x >= 0.0)):
                        side_tris = tris[tri_mask]
                        if len(side_tris):
                            self._eye_open_raw[side_key].append((interleaved, side_tris.ravel(), mat_idx))
                    continue

=======
                interleaved = np.hstack([pos, norm, col, joints, weights]).astype(np.float32)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
                prims.append((interleaved, indices, mat_idx))
            self._raw_meshes.append(prims)

    def _compile_prog(self, vsrc: str, fsrc: str) -> QOpenGLShaderProgram:
        prog = QOpenGLShaderProgram()
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vsrc):
            raise RuntimeError(f"Vertex shader error: {prog.log()}")
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fsrc):
            raise RuntimeError(f"Fragment shader error: {prog.log()}")
        if not prog.link():
            raise RuntimeError(f"Shader link error: {prog.log()}")
        return prog

    def _init_gl(self) -> None:
        if not self._ctx.makeCurrent(self._surface):
            raise RuntimeError("Failed to make OpenGL context current")
        try:
            if not self._gl.initializeOpenGLFunctions():
                raise RuntimeError("Failed to initialize OpenGL 3.3 Core functions")

            self._prog_main = self._compile_prog(VERT_SRC, FRAG_SRC)

            self._u_main = {
                n: self._prog_main.uniformLocation(n)
                for n in (
                    "uModel",
                    "uViewProj",
                    "uNormalMat",
                    "uUseSkinning",
                    "uCamPos",
                    "uBaseColor",
                    "uRoughness",
                    "uMetallic",
                    "uBlushBoost",
                    "uBaseColorTex",
                    "uHasBaseColorTex",
                    "uRoughnessTex",
                    "uHasRoughnessTex",
                    "uMetallicTex",
                    "uHasMetallicTex",
                    "uHeadOrigin",
                    "uTripoFace",
                    "uEyeLook",
                    "uEyeBlink",
                    "uEyeHappy",
                    "uIrisScale",
                    "uMouthClose",
                    "uMouthMode",
                )
            }
            self._u_joints = [
                self._prog_main.uniformLocation(f"uJoints[{i}]") for i in range(MAX_BONES)
            ]
<<<<<<< HEAD
=======
            self._u_blur = {
                n: self._prog_blur.uniformLocation(n)
                for n in ("uTex", "uDir")
            }
            self._u_comp = {
                n: self._prog_comp.uniformLocation(n)
                for n in ("uSceneTex", "uBloomTex", "uBloomStrength")
            }
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

            tex_cache: dict[Path, QOpenGLTexture] = {}

<<<<<<< HEAD
            def _load_tex(tpath: Path | None) -> QOpenGLTexture | None:
                if tpath is None or not tpath.is_file():
                    return None
                if tpath in tex_cache:
                    return tex_cache[tpath]
                qimg = QImage(str(tpath))
                if qimg.isNull():
                    return None
                tex = QOpenGLTexture(qimg.convertToFormat(QImage.Format.Format_RGBA8888))
                tex.setMinificationFilter(QOpenGLTexture.Filter.LinearMipMapLinear)
                tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                tex.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
                tex_cache[tpath] = tex
                self._textures.append(tex)
                return tex

            for mat in self._materials:
                mat.base_color_tex = _load_tex(mat.base_color_tex_path)
                mat.roughness_tex = _load_tex(mat.roughness_tex_path)
                mat.metallic_tex = _load_tex(mat.metallic_tex_path)

            stride = 24 * 4  # pos(3) + norm(3) + col(4) + joints(4) + weights(4) + uv(2) + face_data(4)
=======
            # Upload all mesh primitives to GPU
            stride = 18 * 4  # pos(3) + norm(3) + col(4) + joints(4) + weights(4)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
            self._prog_main.bind()
            self._gl.glUniform1i(self._u_main["uBaseColorTex"], 0)
            self._gl.glUniform1i(self._u_main["uRoughnessTex"], 1)
            self._gl.glUniform1i(self._u_main["uMetallicTex"], 2)
            self._gl.glUniform3f(self._u_main["uHeadOrigin"], *self._head_origin)

            def _upload_prims(raw_prims: list[tuple[np.ndarray, np.ndarray, int]]) -> list[_PrimitiveGPU]:
                gpu_prims: list[_PrimitiveGPU] = []
                for interleaved, indices, mat_idx in raw_prims:
                    vao = QOpenGLVertexArrayObject()
                    vao.create()
                    vao.bind()

                    vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
                    vbo.create()
                    vbo.bind()
                    vb = interleaved.tobytes()
                    vbo.allocate(vb, len(vb))

                    ibo = QOpenGLBuffer(QOpenGLBuffer.Type.IndexBuffer)
                    ibo.create()
                    ibo.bind()
                    ib = indices.tobytes()
                    ibo.allocate(ib, len(ib))

                    self._prog_main.enableAttributeArray(0)
                    self._prog_main.setAttributeBuffer(0, GL_FLOAT, 0, 3, stride)
                    self._prog_main.enableAttributeArray(1)
                    self._prog_main.setAttributeBuffer(1, GL_FLOAT, 12, 3, stride)
                    self._prog_main.enableAttributeArray(2)
                    self._prog_main.setAttributeBuffer(2, GL_FLOAT, 24, 4, stride)
                    self._prog_main.enableAttributeArray(3)
                    self._prog_main.setAttributeBuffer(3, GL_FLOAT, 40, 4, stride)
                    self._prog_main.enableAttributeArray(4)
                    self._prog_main.setAttributeBuffer(4, GL_FLOAT, 56, 4, stride)
<<<<<<< HEAD
                    self._prog_main.enableAttributeArray(5)
                    self._prog_main.setAttributeBuffer(5, GL_FLOAT, 72, 2, stride)
                    self._prog_main.enableAttributeArray(6)
                    self._prog_main.setAttributeBuffer(6, GL_FLOAT, 80, 4, stride)
=======
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

                    vao.release()
                    gpu_prims.append(_PrimitiveGPU(vao, vbo, ibo, len(indices), mat_idx))
                return gpu_prims

            for m_idx, prims in enumerate(self._raw_meshes):
                self._mesh_primitives[m_idx] = _upload_prims(prims)
            for side_key, raw_prims in self._eye_open_raw.items():
                self._eye_open_prims[side_key] = _upload_prims(raw_prims)
                raw_prims.clear()
            self._raw_meshes.clear()
        finally:
            self._ctx.doneCurrent()

    def _ensure_fbos(self, w: int, h: int) -> None:
        if self._fbo_size == (w, h) and self._fbo_msaa is not None:
            return
        for attr in ("_fbo_msaa", "_fbo_scene"):
            old = getattr(self, attr)
            if old is not None:
                del old
                setattr(self, attr, None)

        msaa_fmt = QOpenGLFramebufferObjectFormat()
        msaa_fmt.setAttachment(QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
        msaa_fmt.setSamples(4)
        self._fbo_msaa = QOpenGLFramebufferObject(w, h, msaa_fmt)

        plain_fmt = QOpenGLFramebufferObjectFormat()
        plain_fmt.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
        plain_fmt.setSamples(0)
        self._fbo_scene = QOpenGLFramebufferObject(w, h, plain_fmt)
        self._fbo_size = (w, h)

    @staticmethod
    def _np_to_qmat(m: np.ndarray) -> QMatrix4x4:
        return QMatrix4x4(*m.ravel().tolist())

    def _resolve_pose(self, state: RigState, t: float) -> SkeletonPose:
<<<<<<< HEAD
        """Return `state.pose` or synthesize a humanoid pose from legacy `RigState` scalars."""
        if state.pose is not None and state.pose.bones:
            pose = state.pose
            min_thigh_rx = min(pose.get("leftUpperLeg").rot[0], pose.get("rightUpperLeg").rot[0])
            if min_thigh_rx < -3.0 and "skirt" not in pose.bones:
                out = SkeletonPose(bones=dict(pose.bones))
                flare = min(0.18, abs(min_thigh_rx) * 0.003)
                out.set(
                    "skirt",
                    rot=(min_thigh_rx * 0.78, 0.0, 0.0),
                    scale=(1.0 + flare, 1.0, 1.0 + flare),
                )
                return out
            return pose
=======
        """Return `state.pose` when present, or synthesize one from legacy RigState scalars."""
        if state.pose is not None and state.pose.bones:
            return state.pose
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

        pose = SkeletonPose()
        pose.set(
            "hips",
            rot=(0.0, 0.0, -state.body_tilt_deg * 0.5),
            pos=(state.body_sway_x * 0.08, state.body_jump * 0.34, 0.0),
        )
        sy = (1.0 + state.breath * 0.011) * state.body_squash_y
        sxz = (1.0 - state.breath * 0.003) / math.sqrt(max(0.75, state.body_squash_y))
        pose.set("chest", rot=(0.0, 0.0, -state.body_tilt_deg * 0.5), scale=(sxz, sy, sxz))
<<<<<<< HEAD
        # -X = rightUpperArm, +X = leftUpperArm
        pose.set("rightUpperArm", rot=(state.arm_left_fwd_deg, 0.0, -state.arm_left_deg))
        pose.set("rightLowerArm", rot=(state.arm_left_elbow_fwd_deg, 0.0, -state.arm_left_elbow_deg))
        pose.set("leftUpperArm", rot=(state.arm_right_fwd_deg, 0.0, state.arm_right_deg))
        pose.set("leftLowerArm", rot=(state.arm_right_elbow_fwd_deg, 0.0, state.arm_right_elbow_deg))
        pose.set("leftHand", rot=(0.0, 0.0, state.arm_right_wrist_deg))
        pose.set(
            "toastBag",
            rot=(-abs(state.toast_swing_deg) * 0.35 - max(0.0, state.toast_swing_deg) * 1.1, 0.0, state.toast_swing_deg),
        )
=======
        pose.set("shoulder_l", rot=(state.arm_left_fwd_deg, 0.0, -state.arm_left_deg))
        pose.set("shoulder_r", rot=(state.arm_right_fwd_deg, 0.0, state.arm_right_deg))
        pose.set("toast_bag", rot=(state.toast_swing_deg * 0.35, 0.0, state.toast_swing_deg))
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        pose.set("baguette", rot=(0.0, 0.0, state.baguette_swing_deg))
        pose.set(
            "head",
            rot=(state.look_y * 7.5, state.look_x * 11.5, -state.head_tilt_deg),
            pos=(state.head_dx * 0.003, -state.head_dy * 0.003, 0.0),
        )
<<<<<<< HEAD
        pose.set("rightPigtail1", rot=(math.sin(t * 1.6) * 2.2, 0.0, -state.pigtail_left_deg * 0.65))
        pose.set("rightPigtail2", rot=(math.sin(t * 1.6 + 0.4) * 2.0, 0.0, -state.pigtail_left_deg * 0.55))
        pose.set("leftPigtail1", rot=(math.sin(t * 1.6 + 0.5) * 2.2, 0.0, -state.pigtail_right_deg * 0.65))
        pose.set("leftPigtail2", rot=(math.sin(t * 1.6 + 0.9) * 2.0, 0.0, -state.pigtail_right_deg * 0.55))
=======
        pose.set("pigtail_l_1", rot=(math.sin(t * 1.6) * 2.2, 0.0, -state.pigtail_left_deg * 0.65))
        pose.set("pigtail_l_2", rot=(math.sin(t * 1.6 + 0.4) * 2.0, 0.0, -state.pigtail_left_deg * 0.55))
        pose.set("pigtail_r_1", rot=(math.sin(t * 1.6 + 0.5) * 2.2, 0.0, -state.pigtail_right_deg * 0.65))
        pose.set("pigtail_r_2", rot=(math.sin(t * 1.6 + 0.9) * 2.0, 0.0, -state.pigtail_right_deg * 0.55))
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        pose.set("halo", rot=(0.0, math.sin(t * 0.85) * 4.5, 0.0), pos=(0.0, -state.halo_bob * 0.004, 0.0))
        return pose

    def _facial_local_matrix(self, node: _NodeData, state: RigState) -> tuple[QMatrix4x4, bool]:
<<<<<<< HEAD
        """Compute local transform and visibility for facial overlays attached to `head`."""
=======
        """Compute local transform and visibility for facial overlays attached to the head bone."""
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        mat = QMatrix4x4()
        mat.translate(*node.translation)
        visible = True
        name = node.name
        mood = state.mood

        if name in ("part_iris_left", "part_iris_right"):
<<<<<<< HEAD
            if mood in ("happy", "sleepy") or (mood == "wink" and name == "part_iris_right") or state.blink >= 0.72:
=======
            if mood in ("happy", "sleepy") or (mood == "wink" and name == "part_iris_right"):
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
                visible = False
            else:
                # Orbit iris around head curvature center (0, py, 0) so curved iris tracks curved sclera without clipping
                px, py, pz = node.translation
                mat = QMatrix4x4()
                mat.translate(0.0, py, 0.0)
                mat.rotate(state.look_x * 2.4, 0.0, 1.0, 0.0)
                mat.rotate(state.look_y * 2.1, 1.0, 0.0, 0.0)
                mat.translate(px, 0.0, pz + 0.0028)
                if mood == "surprised":
                    mat.scale(0.86, 0.86, 1.0)
        elif name in ("part_eyelid_patch_left", "part_eyelid_patch_right"):
            is_right = name.endswith("_right")
            amt = 0.0 if mood == "happy" else (1.0 if (mood == "sleepy" or (is_right and mood == "wink")) else state.blink)
            if amt <= 0.02 or amt >= 0.72:
                visible = False
            else:
                mat.translate(0.0, 0.0, 0.014)
                mat.scale(1.04, amt, 1.0)
        elif name in ("part_eyelid_left", "part_eyelid_right"):
            is_right = name.endswith("_right")
            amt = 0.0 if mood == "happy" else (1.0 if (mood == "sleepy" or (is_right and mood == "wink")) else state.blink)
            if amt <= 0.02:
                visible = False
            elif amt < 0.72:
                mat.translate(0.0, 0.0, 0.018)
                mat.scale(1.04, amt, 1.0)
            else:
                mat.scale(1.02, 1.0, 1.0)
        elif name in ("part_eye_happy_left", "part_eye_happy_right"):
            visible = mood == "happy"
            if visible:
                mat.scale(1.02, 1.0, 1.0)
        elif name == "part_mouth_open":
            if state.mouth in ("neutral", "sleepy"):
                visible = False
            elif state.mouth == "cat":
                mat.scale(0.88, 0.62, 1.0)
            elif state.mouth == "surprised":
                mat.scale(0.82, 1.08, 1.0)
        elif name == "part_mouth_closed":
            visible = state.mouth in ("neutral", "sleepy")

        return mat, visible

<<<<<<< HEAD
    def _draw_prim_list(
        self,
        prims: list[_PrimitiveGPU],
        blush_boost: float,
    ) -> None:
=======
    def _draw_primitives(self, mesh_idx: int, state: RigState, blush_boost: float, glow_only: bool) -> None:
        prims = self._mesh_primitives.get(mesh_idx, ())
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        um = self._u_main
        self._gl.glUniform1f(um["uBlushBoost"], float(blush_boost))

        for prim in prims:
            mat = self._materials[prim.material_idx]
<<<<<<< HEAD
=======
            if glow_only and not mat.is_emissive:
                continue
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
            self._prog_main.setUniformValue(
                um["uBaseColor"], mat.base_color[0], mat.base_color[1], mat.base_color[2], mat.base_color[3]
            )
            self._gl.glUniform1f(um["uRoughness"], float(mat.roughness))
            self._gl.glUniform1f(um["uMetallic"], float(mat.metallic))
<<<<<<< HEAD

            if mat.base_color_tex is not None:
                mat.base_color_tex.bind(0)
                self._gl.glUniform1f(um["uHasBaseColorTex"], 1.0)
            else:
                self._gl.glUniform1f(um["uHasBaseColorTex"], 0.0)

            if mat.roughness_tex is not None:
                mat.roughness_tex.bind(1)
                self._gl.glUniform1f(um["uHasRoughnessTex"], 1.0)
            else:
                self._gl.glUniform1f(um["uHasRoughnessTex"], 0.0)

            if mat.metallic_tex is not None:
                mat.metallic_tex.bind(2)
                self._gl.glUniform1f(um["uHasMetallicTex"], 1.0)
            else:
                self._gl.glUniform1f(um["uHasMetallicTex"], 0.0)
=======
            self._prog_main.setUniformValue(um["uEmissive"], mat.emissive[0], mat.emissive[1], mat.emissive[2])
            boost = 0.0
            if mat.is_emissive:
                if "Halo" in mat.name:
                    boost = 2.8 + 1.1 * state.halo_glow
                elif "Filament" in mat.name:
                    boost = 2.5
                else:
                    boost = 1.8
            self._gl.glUniform1f(um["uEmissiveBoost"], float(boost))
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

            prim.vao.bind()
            self._gl.glDrawElements(GL_TRIANGLES, prim.index_count, GL_UNSIGNED_INT, _ZERO_PTR)
            prim.vao.release()

    def _draw_facial_recursive(
        self,
        node_idx: int,
        parent_mat: QMatrix4x4,
        state: RigState,
<<<<<<< HEAD
=======
        glow_only: bool,
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
    ) -> None:
        node = self._nodes[node_idx]
        if node.name in _SKINNED_NODE_NAMES:
            return
        local_mat, visible = self._facial_local_matrix(node, state)
        if not visible:
            return
        world_mat = parent_mat * local_mat

        if node.mesh_idx is not None:
            um = self._u_main
            self._prog_main.setUniformValue(um["uModel"], world_mat)
            self._prog_main.setUniformValue(um["uNormalMat"], world_mat.normalMatrix())
<<<<<<< HEAD
            prims = self._mesh_primitives.get(node.mesh_idx, [])
            blush = state.blush_alpha if node.name.startswith("part_eyelid_patch_") else 0.0
            self._draw_prim_list(prims, blush_boost=blush)

        for child_idx in node.children:
            self._draw_facial_recursive(child_idx, world_mat, state)
=======
            self._draw_primitives(node.mesh_idx, state, blush_boost=0.0, glow_only=glow_only)

        for child_idx in node.children:
            self._draw_facial_recursive(child_idx, world_mat, state, glow_only)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

    def _draw_character(
        self,
        root_mat: QMatrix4x4,
        q_skin_mats: list[QMatrix4x4],
        head_world_mat: QMatrix4x4,
        state: RigState,
<<<<<<< HEAD
    ) -> None:
        um = self._u_main
        self._gl.glUniform1f(um["uUseSkinning"], 1.0)
        if self._has_tripo_face:
            blink_val = float(state.blink)
            mouth_close = 0.0 if state.mouth == "happy" else 1.0
            mouth_mode = {
                "neutral": 0.0,
                "happy": 1.0,
                "cat": 2.0,
                "surprised": 3.0,
                "sleepy": 4.0,
            }.get(state.mouth, 0.0)
            self._gl.glUniform1f(um["uTripoFace"], 1.0)
            self._gl.glUniform2f(um["uEyeLook"], float(state.look_x), float(state.look_y))
            self._gl.glUniform2f(um["uEyeBlink"], blink_val, blink_val)
            self._gl.glUniform1f(um["uEyeHappy"], 0.0)
            self._gl.glUniform1f(um["uIrisScale"], 0.86 if state.mood == "surprised" else 1.0)
            self._gl.glUniform1f(um["uMouthClose"], mouth_close)
            self._gl.glUniform1f(um["uMouthMode"], mouth_mode)
        else:
            self._gl.glUniform1f(um["uTripoFace"], 0.0)
            self._gl.glUniform1f(um["uMouthClose"], 0.0)

=======
        glow_only: bool,
    ) -> None:
        um = self._u_main
        self._gl.glUniform1f(um["uUseSkinning"], 1.0)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        for i, qmat in enumerate(q_skin_mats):
            if self._u_joints[i] >= 0:
                self._prog_main.setUniformValue(self._u_joints[i], qmat)
        self._prog_main.setUniformValue(um["uModel"], root_mat)
        self._prog_main.setUniformValue(um["uNormalMat"], root_mat.normalMatrix())

        for node_name, mesh_idx in self._skinned_meshes:
<<<<<<< HEAD
            blush = state.blush_alpha if (node_name == "Roxy" or self._has_tripo_face) else 0.0
            self._draw_prim_list(self._mesh_primitives.get(mesh_idx, []), blush)

        left_closed = state.mood in ("happy", "sleepy") or state.blink >= 0.72
        right_closed = state.mood in ("happy", "sleepy", "wink") or state.blink >= 0.72
        for side_key, is_closed in (("left", left_closed), ("right", right_closed)):
            if not is_closed:
                self._draw_prim_list(self._eye_open_prims[side_key], 0.0)
=======
            blush = state.blush_alpha if node_name == "Roxy" else 0.0
            self._draw_primitives(mesh_idx, state, blush_boost=blush, glow_only=glow_only)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

        if self._facial_root_idx is not None:
            self._gl.glUniform1f(um["uUseSkinning"], 0.0)
            head_mat = root_mat * head_world_mat
            for ch in self._nodes[self._facial_root_idx].children:
<<<<<<< HEAD
                self._draw_facial_recursive(ch, head_mat, state)
=======
                self._draw_facial_recursive(ch, head_mat, state, glow_only)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

    def render_image(self, state: RigState, width: int, height: int, yaw_deg: float, time_sec: float) -> QImage:
        """Render animated 3D model into an RGBA QImage of exact pixel size (width x height)."""
        w = max(120, int(width))
        h = max(160, int(height))
        if not self._ctx.makeCurrent(self._surface):
            return QImage(w, h, QImage.Format.Format_RGBA8888)

        try:
            self._ensure_fbos(w, h)
            gl = self._gl
            um = self._u_main

            cam_pos = QVector3D(0.0, 3.26, 18.8)
            target = QVector3D(0.0, 3.22, 0.0)
            proj = QMatrix4x4()
            proj.perspective(22.5, w / float(h), 0.5, 60.0)
            view = QMatrix4x4()
            view.lookAt(cam_pos, target, QVector3D(0.0, 1.0, 0.0))
            vp = proj * view
            self._last_vp = vp
            self._last_render_size = (w, h)

            pose = self._resolve_pose(state, time_sec)
            use_pose_root_yaw = bool(state.pose is not None and state.pose.bones)
            root_mat = QMatrix4x4()
            root_mat.rotate(yaw_deg if use_pose_root_yaw else (yaw_deg + state.body_yaw_offset_deg), 0.0, 1.0, 0.0)
<<<<<<< HEAD
=======

            world_mats, skin_mats = self.skeleton.compute_transforms(pose)
            q_world_mats = [self._np_to_qmat(m) for m in world_mats]
            q_skin_mats = [self._np_to_qmat(m) for m in skin_mats]
            while len(q_skin_mats) < MAX_BONES:
                q_skin_mats.append(QMatrix4x4())

            self._last_bone_worlds = [root_mat * wm for wm in q_world_mats]
            head_idx = self.skeleton.index_of("head")
            hips_idx = self.skeleton.index_of("hips")
            toast_idx = self.skeleton.index_of("toast_bag")
            bag_idx = self.skeleton.index_of("baguette")
            head_world = q_world_mats[head_idx]
            self._last_head_mat = root_mat * head_world
            self._last_body_mat = root_mat * q_skin_mats[hips_idx]
            self._last_toast_mat = root_mat * q_skin_mats[toast_idx]
            self._last_bag_mat = root_mat * q_skin_mats[bag_idx]
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687

            world_mats, skin_mats = self.skeleton.compute_transforms(pose)
            q_world_mats = [self._np_to_qmat(m) for m in world_mats]
            q_skin_mats = [self._np_to_qmat(m) for m in skin_mats]
            while len(q_skin_mats) < MAX_BONES:
                q_skin_mats.append(QMatrix4x4())

            self._last_bone_worlds = [root_mat * wm for wm in q_world_mats]
            head_bone = self.skeleton.by_name.get("head")
            hips_bone = self.skeleton.by_name.get("hips")
            toast_bone = self.skeleton.by_name.get("toastBag")
            bag_bone = self.skeleton.by_name.get("baguette")
            head_world = q_world_mats[head_bone.index] if head_bone is not None else QMatrix4x4()
            hips_skin = q_skin_mats[hips_bone.index] if hips_bone is not None else QMatrix4x4()
            self._last_head_mat = root_mat * head_world
            self._last_body_mat = root_mat * hips_skin
            self._last_toast_mat = root_mat * (q_skin_mats[toast_bone.index] if toast_bone is not None else hips_skin)
            self._last_bag_mat = root_mat * (q_skin_mats[bag_bone.index] if bag_bone is not None else hips_skin)

            # Render with MSAA and resolve directly into the transparent scene.
            self._fbo_msaa.bind()
            gl.glViewport(0, 0, w, h)
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
            gl.glEnable(GL_DEPTH_TEST)
            gl.glDisable(GL_CULL_FACE)

            self._prog_main.bind()
            self._prog_main.setUniformValue(um["uViewProj"], vp)
            self._prog_main.setUniformValue(um["uCamPos"], cam_pos)
<<<<<<< HEAD
            self._draw_character(root_mat, q_skin_mats, head_world, state)
=======
            gl.glUniform1f(um["uGlowOnly"], 0.0)
            self._draw_character(root_mat, q_skin_mats, head_world, state, glow_only=False)
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
            self._fbo_msaa.release()

            QOpenGLFramebufferObject.blitFramebuffer(
                self._fbo_scene,
                QRect(0, 0, w, h),
                self._fbo_msaa,
                QRect(0, 0, w, h),
            )

<<<<<<< HEAD
            return self._fbo_scene.toImage(True)
=======
            # 2. Render emissive glow pass at 1/3 resolution + separable blur
            gw, gh = self._fbo_glow_a.width(), self._fbo_glow_a.height()
            self._fbo_glow_a.bind()
            gl.glViewport(0, 0, gw, gh)
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(GL_COLOR_BUFFER_BIT)
            gl.glDisable(GL_DEPTH_TEST)

            self._prog_main.bind()
            self._prog_main.setUniformValue(um["uViewProj"], vp)
            self._prog_main.setUniformValue(um["uCamPos"], cam_pos)
            gl.glUniform1f(um["uGlowOnly"], 1.0)
            self._draw_character(root_mat, q_skin_mats, head_world, state, glow_only=True)
            self._fbo_glow_a.release()

            self._quad_vao.bind()
            self._prog_blur.bind()
            self._prog_blur.setUniformValue(ub["uTex"], 0)

            # Horizontal blur: glow_a -> glow_b
            self._fbo_glow_b.bind()
            gl.glActiveTexture(0x84C0)
            gl.glBindTexture(GL_TEXTURE_2D, self._fbo_glow_a.texture())
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            self._prog_blur.setUniformValue(ub["uDir"], 1.8 / gw, 0.0)
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
            self._fbo_glow_b.release()

            # Vertical blur: glow_b -> glow_a
            self._fbo_glow_a.bind()
            gl.glBindTexture(GL_TEXTURE_2D, self._fbo_glow_b.texture())
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            self._prog_blur.setUniformValue(ub["uDir"], 0.0, 1.8 / gh)
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
            self._fbo_glow_a.release()

            # 3. Composite scene + bloom into fbo_out
            self._fbo_out.bind()
            gl.glViewport(0, 0, w, h)
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glClear(GL_COLOR_BUFFER_BIT)
            self._prog_comp.bind()
            gl.glActiveTexture(0x84C0)
            gl.glBindTexture(GL_TEXTURE_2D, self._fbo_scene.texture())
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            gl.glActiveTexture(0x84C1)
            gl.glBindTexture(GL_TEXTURE_2D, self._fbo_glow_a.texture())
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            self._prog_comp.setUniformValue(uc["uSceneTex"], 0)
            self._prog_comp.setUniformValue(uc["uBloomTex"], 1)
            gl.glUniform1f(uc["uBloomStrength"], float(0.75 + 0.25 * state.halo_glow))
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
            self._quad_vao.release()

            img = self._fbo_out.toImage(True)
            self._fbo_out.release()
            return img
>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        finally:
            self._ctx.doneCurrent()

    def _project_to_canvas(self, local_pt: QVector3D, mat: QMatrix4x4) -> QPointF:
        ndc = (self._last_vp * mat).map(local_pt)
        cx = (ndc.x() * 0.5 + 0.5) * self.canvas_w
        cy = (1.0 - (ndc.y() * 0.5 + 0.5)) * self.canvas_h
        return QPointF(cx, cy)

    def head_anchor_canvas(self) -> QPointF:
        pt = self._part_anchors.get("head_top", (0.0, 1.32, 0.15))
        return self._project_to_canvas(QVector3D(*pt), self._last_head_mat)

    def eye_center_canvas(self) -> QPointF:
        pt = self._part_anchors.get("eye_center", (0.0, 0.28, 0.35))
        return self._project_to_canvas(QVector3D(*pt), self._last_head_mat)

    def hit_zone(self, canvas_pt: QPointF) -> str:
        """Identify which 3D body part lies closest to the clicked canvas coordinate."""
<<<<<<< HEAD
=======
        head_c = self._project_to_canvas(QVector3D(0.0, 0.42, 0.05), self._last_head_mat)
        hp_l = self._project_to_canvas(QVector3D(-0.48, 0.28, 0.0), self._last_head_mat)
        hp_r = self._project_to_canvas(QVector3D(0.48, 0.28, 0.0), self._last_head_mat)
        toast_c = self._project_to_canvas(QVector3D(-0.65, 3.25, 0.45), self._last_toast_mat)
        bag_c = self._project_to_canvas(QVector3D(0.68, 3.05, 0.35), self._last_bag_mat)

>>>>>>> 3778126b00fae1b86285d8c22b0fc535b209c687
        def dist(a: QPointF, b: QPointF) -> float:
            return math.hypot(a.x() - b.x(), a.y() - b.y())

        if "hp_left" in self._part_anchors and "hp_right" in self._part_anchors:
            hp_l = self._project_to_canvas(QVector3D(*self._part_anchors["hp_left"]), self._last_head_mat)
            hp_r = self._project_to_canvas(QVector3D(*self._part_anchors["hp_right"]), self._last_head_mat)
            if min(dist(canvas_pt, hp_l), dist(canvas_pt, hp_r)) <= 42.0:
                return "headphones"

        head_c = self._project_to_canvas(
            QVector3D(*self._part_anchors.get("head_center", (0.0, 0.38, 0.05))), self._last_head_mat
        )
        if dist(canvas_pt, head_c) <= 105.0:
            return "head"

        if "toast" in self._part_anchors:
            toast_c = self._project_to_canvas(QVector3D(*self._part_anchors["toast"]), self._last_toast_mat)
            if dist(canvas_pt, toast_c) <= 58.0:
                return "toast"
        if "baguette" in self._part_anchors:
            bag_c = self._project_to_canvas(QVector3D(*self._part_anchors["baguette"]), self._last_bag_mat)
            if dist(canvas_pt, bag_c) <= 68.0:
                return "baguette"
        return "body"

    def _draw_particle(self, painter: QPainter, p: Particle) -> None:
        progress = p.age / max(0.01, p.lifetime)
        alpha = math.sin(min(1.0, progress * 3.5) * math.pi * 0.5) * max(0.0, 1.0 - progress ** 1.6)
        if alpha <= 0.02:
            return

        painter.save()
        painter.setOpacity(alpha)
        painter.translate(p.x, p.y)

        if p.kind == "sparkle":
            s = p.size * (0.7 + 0.3 * math.sin(p.age * 8.0 + p.phase)) * 0.5
            star = QPainterPath()
            star.moveTo(0, -s)
            star.quadTo(0, 0, s, 0)
            star.quadTo(0, 0, 0, s)
            star.quadTo(0, 0, -s, 0)
            star.quadTo(0, 0, 0, -s)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 214, 96))
            painter.drawPath(star)
        elif p.kind == "heart":
            s = p.size * 0.48
            heart = QPainterPath()
            heart.moveTo(0, s * 0.7)
            heart.cubicTo(-s * 1.3, -s * 0.2, -s * 0.65, -s * 1.15, 0, -s * 0.35)
            heart.cubicTo(s * 0.65, -s * 1.15, s * 1.3, -s * 0.2, 0, s * 0.7)
            painter.setPen(QPen(QColor(255, 195, 210), 1.0))
            painter.setBrush(QColor(255, 118, 148))
            painter.drawPath(heart)
        elif p.kind == "note":
            font = QFont("Segoe UI Symbol", int(p.size), QFont.Weight.Bold)
            painter.setFont(font)
            painter.setPen(QColor(255, 200, 80))
            painter.drawText(QRectF(-16, -16, 32, 32), Qt.AlignmentFlag.AlignCenter, "♪")
        elif p.kind == "z":
            font = QFont("Segoe UI", int(p.size * (0.8 + 0.3 * progress)), QFont.Weight.Bold)
            painter.setFont(font)
            painter.setPen(QColor(255, 224, 130))
            painter.drawText(QRectF(-16, -16, 32, 32), Qt.AlignmentFlag.AlignCenter, "z")

        painter.restore()

    def _draw_debug_bones(self, painter: QPainter) -> None:
        """Overlay humanoid skeleton lines and joint dots for authoring/debugging animations."""
        painter.save()
        pts = [self._project_to_canvas(QVector3D(0.0, 0.0, 0.0), m) for m in self._last_bone_worlds]
        painter.setPen(QPen(QColor(80, 235, 255, 220), 2.5))
        for bone in self.skeleton.bones:
            if bone.parent_idx is not None:
                painter.drawLine(pts[bone.parent_idx], pts[bone.index])
            else:
                tail_local = QVector3D(*bone.tail_pos) - QVector3D(*bone.head_pos)
                tail_pt = self._project_to_canvas(tail_local, self._last_bone_worlds[bone.index])
                painter.drawLine(pts[bone.index], tail_pt)
        painter.setPen(QPen(QColor(20, 20, 28, 230), 1.5))
        painter.setBrush(QColor(255, 196, 56, 240))
        for pt in pts:
            painter.drawEllipse(pt, 4.5, 4.5)
        painter.restore()

    def render(
        self,
        painter: QPainter,
        state: RigState,
        scale: float,
        yaw_deg: float = -10.5,
        time_sec: float = 0.0,
    ) -> None:
        """Render the 3D character and 2D particle overlay into painter."""
        target_w = max(120, int(round(self.canvas_w * scale)))
        target_h = max(160, int(round(self.canvas_h * scale)))
        dpr = max(1.0, float(painter.device().devicePixelRatioF()))
        px_w = int(round(target_w * dpr))
        px_h = int(round(target_h * dpr))

        img = self.render_image(state, px_w, px_h, yaw_deg=yaw_deg, time_sec=time_sec)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(QRectF(0.0, 0.0, float(target_w), float(target_h)), img)

        painter.scale(scale, scale)
        if self.show_bones and self._last_bone_worlds:
            self._draw_debug_bones(painter)
        for particle in state.particles:
            self._draw_particle(painter, particle)
        painter.restore()

    def _draw_debug_bones(self, painter: QPainter) -> None:
        """Overlay skeleton bone lines and joint dots for authoring/debugging animations."""
        painter.save()
        pts = [self._project_to_canvas(QVector3D(0.0, 0.0, 0.0), m) for m in self._last_bone_worlds]
        pen_line = QPen(QColor(80, 235, 255, 220), 2.5)
        painter.setPen(pen_line)
        for bone in self.skeleton.bones:
            if bone.parent_idx is not None:
                painter.drawLine(pts[bone.parent_idx], pts[bone.index])
            else:
                # Root to tail
                tail_local = QVector3D(*bone.tail_pos) - QVector3D(*bone.head_pos)
                tail_pt = self._project_to_canvas(tail_local, self._last_bone_worlds[bone.index])
                painter.drawLine(pts[bone.index], tail_pt)
        painter.setPen(QPen(QColor(20, 20, 28, 230), 1.5))
        painter.setBrush(QColor(255, 196, 56, 240))
        for pt in pts:
            painter.drawEllipse(pt, 4.5, 4.5)
        painter.restore()

    def cleanup(self) -> None:
        """Release GPU resources cleanly."""
        if not self._ctx.makeCurrent(self._surface):
            return
        try:
            for attr in ("_fbo_msaa", "_fbo_scene"):
                obj = getattr(self, attr)
                if obj is not None:
                    del obj
                    setattr(self, attr, None)
            for tex in self._textures:
                tex.destroy()
            self._textures.clear()
            for mat in self._materials:
                mat.base_color_tex = None
                mat.roughness_tex = None
                mat.metallic_tex = None
            for prims in list(self._mesh_primitives.values()) + list(self._eye_open_prims.values()):
                for p in prims:
                    p.vao.destroy()
                    p.vbo.destroy()
                    p.ibo.destroy()
            self._mesh_primitives.clear()
            self._eye_open_prims = {"left": [], "right": []}
        finally:
            self._ctx.doneCurrent()
