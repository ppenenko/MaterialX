"""Headless WebGPU renderer for MaterialX shaders built on ``wgpu-py``.

Implements the same scene/program/render contract as MaterialX's C++
``ShaderRenderer`` classes so it plugs directly into
:func:`rendertest.scene_setup.setup_raster_scene` and
:class:`rendertest.backends.Backend`.

Shader input support
--------------------
* **Native WGSL** (``@vertex`` / ``@fragment``) is passed directly to
  ``GPUDevice.create_shader_module(code=wgsl)``.  This is the primary API
  for standalone WGSL validation and for upstream ``MaterialXGenWgsl``
  (ASWF PR #2996) once it lands.
* **GLSL 450 with split textures/samplers**, as emitted today by
  ``PyMaterialXGenGlsl.WgslShaderGenerator``, is detected automatically and
  compiled via ``wgpu-native``'s built-in Naga GLSL frontend (no external
  shader compiler binary required).
"""
from __future__ import annotations

import ctypes
import math
import re
import struct
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import wgpu

import MaterialX as mx
import MaterialX.PyMaterialXGenShader as mx_gen_shader
import MaterialX.PyMaterialXRender as mx_render


# Matches MaterialX::DEFAULT_SCREEN_COLOR_SRGB (0.3, 0.3, 0.32) converted to
# linear Rec.709 (see source/MaterialXRender/Util.cpp).
def _srgb_to_linear_channel(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


DEFAULT_SCREEN_COLOR_SRGB = (0.3, 0.3, 0.32)
DEFAULT_SCREEN_COLOR_LIN_REC709 = tuple(
    _srgb_to_linear_channel(c) for c in DEFAULT_SCREEN_COLOR_SRGB
)


# ---------------------------------------------------------------------------
# Shader reflection (GLSL 450 & native WGSL)
# ---------------------------------------------------------------------------

@dataclass
class _StructField:
    name: str
    type_name: str
    array_size: int | None = None


@dataclass
class _UniformBlockBinding:
    group: int
    binding: int
    name: str
    stage: str
    fields: list[_StructField] = field(default_factory=list)


@dataclass
class _TextureBinding:
    group: int
    binding: int
    var_name: str  # MaterialX uniform name (without _texture suffix)
    stage: str


@dataclass
class _SamplerBinding:
    group: int
    binding: int
    var_name: str  # MaterialX uniform name (without _sampler suffix)
    stage: str


@dataclass
class _VertexInput:
    location: int
    name: str
    type_name: str


@dataclass
class _ParsedStage:
    language: str  # "wgsl" or "glsl"
    entry_point: str
    uniform_blocks: list[_UniformBlockBinding] = field(default_factory=list)
    textures: list[_TextureBinding] = field(default_factory=list)
    samplers: list[_SamplerBinding] = field(default_factory=list)
    vertex_inputs: list[_VertexInput] = field(default_factory=list)
    structs: dict[str, list[_StructField]] = field(default_factory=dict)
    type_aliases: dict[str, str] = field(default_factory=dict)


# MaterialX built-in GLSL/WGSL structs (in case a standalone shader omits them).
_BUILTIN_STRUCTS: dict[str, list[_StructField]] = {
    "BSDF": [_StructField("response", "vec3"), _StructField("throughput", "vec3")],
    "VDF": [_StructField("response", "vec3"), _StructField("throughput", "vec3")],
    "surfaceshader": [
        _StructField("color", "vec3"),
        _StructField("transparency", "vec3"),
    ],
    "volumeshader": [
        _StructField("color", "vec3"),
        _StructField("transparency", "vec3"),
    ],
    "displacementshader": [
        _StructField("offset", "vec3"),
        _StructField("scale", "float"),
    ],
    "lightshader": [
        _StructField("intensity", "vec3"),
        _StructField("direction", "vec3"),
    ],
}

_BUILTIN_ALIASES: dict[str, str] = {
    "EDF": "vec3",
    "material": "surfaceshader",
}

_GLSL_STRUCT_RE = re.compile(r"\bstruct\s+(\w+)\s*\{([^}]*)\}\s*;", re.S)
_GLSL_DEFINE_TYPE_RE = re.compile(r"^\s*#define\s+(\w+)\s+(\w+)\s*$", re.M)
_GLSL_UBO_RE = re.compile(
    r"layout\s*\(([^)]*)\)\s*uniform\s+(\w+)\s*\{([^}]*)\}\s*(?:\w+\s*)?;",
    re.S,
)
_GLSL_TEX_RE = re.compile(
    r"layout\s*\(([^)]*)\)\s*uniform\s+texture2D\s+(\w+)\s*;"
)
_GLSL_SAMPLER_RE = re.compile(
    r"layout\s*\(([^)]*)\)\s*uniform\s+sampler\s+(\w+)\s*;"
)
_GLSL_VERTEX_IN_RE = re.compile(
    r"layout\s*\(\s*location\s*=\s*(\d+)\s*\)\s*in\s+(\w+)\s+(\w+)\s*;"
)
_BINDING_RE = re.compile(r"\bbinding\s*=\s*(\d+)")
_SET_RE = re.compile(r"\bset\s*=\s*(\d+)")

_WGSL_STRUCT_RE = re.compile(r"\bstruct\s+(\w+)\s*\{([^}]*)\}", re.S)
_WGSL_UNIFORM_RE = re.compile(
    r"@group\s*\(\s*(\d+)\s*\)\s*@binding\s*\(\s*(\d+)\s*\)\s*"
    r"var\s*<\s*uniform\s*>\s*(\w+)\s*:\s*([\w<>]+)\s*;"
)
_WGSL_TEXTURE_RE = re.compile(
    r"@group\s*\(\s*(\d+)\s*\)\s*@binding\s*\(\s*(\d+)\s*\)\s*"
    r"var\s+(\w+)\s*:\s*texture_2d\s*<\s*\w+\s*>\s*;"
)
_WGSL_SAMPLER_RE = re.compile(
    r"@group\s*\(\s*(\d+)\s*\)\s*@binding\s*\(\s*(\d+)\s*\)\s*"
    r"var\s+(\w+)\s*:\s*sampler\s*;"
)
_WGSL_ENTRY_RE = re.compile(r"@(vertex|fragment)\s+fn\s+(\w+)")
_WGSL_LOCATION_FIELD_RE = re.compile(
    r"@location\s*\(\s*(\d+)\s*\)\s*(\w+)\s*:\s*([\w<>]+)"
)


def detect_shader_language(source: str) -> str:
    """Return ``'glsl'`` for GLSL source or ``'wgsl'`` for native WGSL."""
    stripped = source.lstrip()
    if stripped.startswith("#version"):
        return "glsl"
    if re.search(r"@(vertex|fragment|compute)\b", source):
        return "wgsl"
    return "glsl"


def _strip_comments(code: str) -> str:
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    return code


def _parse_glsl_fields(body: str) -> list[_StructField]:
    fields: list[_StructField] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for stmt in line.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            # Match: <type> <name>[<N>]
            m = re.match(r"^(\w+)\s+(\w+)(?:\s*\[\s*(\d+)\s*\])?$", stmt)
            if m:
                arr = int(m.group(3)) if m.group(3) else None
                fields.append(_StructField(m.group(2), m.group(1), arr))
    return fields


def _parse_wgsl_fields(body: str) -> list[_StructField]:
    fields: list[_StructField] = []
    for raw_line in body.splitlines():
        line = raw_line.strip().rstrip(",").strip()
        if not line:
            continue
        # Strip attributes like @align(16) or @location(0)
        line = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", line).strip()
        m = re.match(r"^(\w+)\s*:\s*(.+)$", line)
        if not m:
            continue
        name, ty = m.group(1), m.group(2).strip()
        arr_m = re.match(r"^array\s*<\s*([\w<>]+)\s*,\s*(\d+)\s*>$", ty)
        if arr_m:
            fields.append(_StructField(name, arr_m.group(1), int(arr_m.group(2))))
        else:
            fields.append(_StructField(name, ty, None))
    return fields


def _parse_glsl_stage(source: str, stage: str) -> _ParsedStage:
    clean = _strip_comments(source)
    parsed = _ParsedStage(
        language="glsl",
        entry_point="main",
        structs=dict(_BUILTIN_STRUCTS),
        type_aliases=dict(_BUILTIN_ALIASES),
    )

    for m in _GLSL_DEFINE_TYPE_RE.finditer(clean):
        parsed.type_aliases[m.group(1)] = m.group(2)

    for m in _GLSL_STRUCT_RE.finditer(clean):
        parsed.structs[m.group(1)] = _parse_glsl_fields(m.group(2))

    for m in _GLSL_UBO_RE.finditer(clean):
        qual, name, body = m.group(1), m.group(2), m.group(3)
        bm = _BINDING_RE.search(qual)
        if not bm:
            continue
        sm = _SET_RE.search(qual)
        group = int(sm.group(1)) if sm else 0
        binding = int(bm.group(1))
        parsed.uniform_blocks.append(
            _UniformBlockBinding(
                group=group,
                binding=binding,
                name=name,
                stage=stage,
                fields=_parse_glsl_fields(body),
            )
        )

    for m in _GLSL_TEX_RE.finditer(clean):
        qual, name = m.group(1), m.group(2)
        bm = _BINDING_RE.search(qual)
        if not bm:
            continue
        sm = _SET_RE.search(qual)
        var_name = name.removesuffix("_texture")
        parsed.textures.append(
            _TextureBinding(
                group=int(sm.group(1)) if sm else 0,
                binding=int(bm.group(1)),
                var_name=var_name,
                stage=stage,
            )
        )

    for m in _GLSL_SAMPLER_RE.finditer(clean):
        qual, name = m.group(1), m.group(2)
        bm = _BINDING_RE.search(qual)
        if not bm:
            continue
        sm = _SET_RE.search(qual)
        var_name = name.removesuffix("_sampler")
        parsed.samplers.append(
            _SamplerBinding(
                group=int(sm.group(1)) if sm else 0,
                binding=int(bm.group(1)),
                var_name=var_name,
                stage=stage,
            )
        )

    if stage == mx_gen_shader.VERTEX_STAGE:
        for m in _GLSL_VERTEX_IN_RE.finditer(clean):
            parsed.vertex_inputs.append(
                _VertexInput(
                    location=int(m.group(1)),
                    type_name=m.group(2),
                    name=m.group(3),
                )
            )
        parsed.vertex_inputs.sort(key=lambda vi: vi.location)

    return parsed


def _parse_wgsl_stage(source: str, stage: str) -> _ParsedStage:
    clean = _strip_comments(source)
    target_attr = "vertex" if stage == mx_gen_shader.VERTEX_STAGE else "fragment"
    entry_point = "main"
    for m in _WGSL_ENTRY_RE.finditer(clean):
        if m.group(1) == target_attr:
            entry_point = m.group(2)
            break

    parsed = _ParsedStage(
        language="wgsl",
        entry_point=entry_point,
        structs=dict(_BUILTIN_STRUCTS),
        type_aliases=dict(_BUILTIN_ALIASES),
    )

    for m in _WGSL_STRUCT_RE.finditer(clean):
        parsed.structs[m.group(1)] = _parse_wgsl_fields(m.group(2))

    for m in _WGSL_UNIFORM_RE.finditer(clean):
        group, binding = int(m.group(1)), int(m.group(2))
        var_name, type_name = m.group(3), m.group(4)
        fields = parsed.structs.get(type_name, [_StructField(var_name, type_name)])
        parsed.uniform_blocks.append(
            _UniformBlockBinding(
                group=group,
                binding=binding,
                name=var_name,
                stage=stage,
                fields=fields,
            )
        )

    for m in _WGSL_TEXTURE_RE.finditer(clean):
        parsed.textures.append(
            _TextureBinding(
                group=int(m.group(1)),
                binding=int(m.group(2)),
                var_name=m.group(3).removesuffix("_texture"),
                stage=stage,
            )
        )

    for m in _WGSL_SAMPLER_RE.finditer(clean):
        parsed.samplers.append(
            _SamplerBinding(
                group=int(m.group(1)),
                binding=int(m.group(2)),
                var_name=m.group(3).removesuffix("_sampler"),
                stage=stage,
            )
        )

    if stage == mx_gen_shader.VERTEX_STAGE:
        # Look for @location(...) inputs on either the vertex input struct or
        # the @vertex function parameter list.
        vs_sig = re.search(
            rf"@vertex\s+fn\s+{re.escape(entry_point)}\s*\(([^)]*)\)",
            clean,
            re.S,
        )
        if vs_sig:
            params = vs_sig.group(1)
            for fm in _WGSL_LOCATION_FIELD_RE.finditer(params):
                parsed.vertex_inputs.append(
                    _VertexInput(
                        location=int(fm.group(1)),
                        name=fm.group(2),
                        type_name=fm.group(3),
                    )
                )
            if not parsed.vertex_inputs:
                # Check if a single struct parameter carries @location fields
                sm = re.search(r":\s*(\w+)", params)
                if sm:
                    struct_name = sm.group(1)
                    body_m = re.search(
                        rf"\bstruct\s+{re.escape(struct_name)}\s*\{{([^}}]*)\}}",
                        clean,
                        re.S,
                    )
                    if body_m:
                        for fm in _WGSL_LOCATION_FIELD_RE.finditer(body_m.group(1)):
                            parsed.vertex_inputs.append(
                                _VertexInput(
                                    location=int(fm.group(1)),
                                    name=fm.group(2),
                                    type_name=fm.group(3),
                                )
                            )
        parsed.vertex_inputs.sort(key=lambda vi: vi.location)

    return parsed


def _parse_stage(source: str, stage: str) -> _ParsedStage:
    lang = detect_shader_language(source)
    if lang == "wgsl":
        return _parse_wgsl_stage(source, stage)
    return _parse_glsl_stage(source, stage)


# ---------------------------------------------------------------------------
# std140 / WGSL uniform buffer packing
# ---------------------------------------------------------------------------

def _align_up(offset: int, alignment: int) -> int:
    return (offset + alignment - 1) & ~(alignment - 1)


# Canonical type -> (alignment, size) in std140 / WGSL uniform address space.
_CANONICAL_TYPE_MAP: dict[str, str] = {
    # GLSL types
    "float": "f32",
    "int": "i32",
    "uint": "u32",
    "bool": "i32",
    "vec2": "vec2f",
    "vec3": "vec3f",
    "vec4": "vec4f",
    "ivec2": "vec2i",
    "ivec3": "vec3i",
    "ivec4": "vec4i",
    "uvec2": "vec2u",
    "uvec3": "vec3u",
    "uvec4": "vec4u",
    "bvec2": "vec2i",
    "bvec3": "vec3i",
    "bvec4": "vec4i",
    "mat3": "mat3f",
    "mat4": "mat4f",
    # WGSL types
    "f32": "f32",
    "i32": "i32",
    "u32": "u32",
    "vec2<f32>": "vec2f",
    "vec3<f32>": "vec3f",
    "vec4<f32>": "vec4f",
    "vec2f": "vec2f",
    "vec3f": "vec3f",
    "vec4f": "vec4f",
    "vec2<i32>": "vec2i",
    "vec3<i32>": "vec3i",
    "vec4<i32>": "vec4i",
    "vec2i": "vec2i",
    "vec3i": "vec3i",
    "vec4i": "vec4i",
    "vec2<u32>": "vec2u",
    "vec3<u32>": "vec3u",
    "vec4<u32>": "vec4u",
    "vec2u": "vec2u",
    "vec3u": "vec3u",
    "vec4u": "vec4u",
    "mat3x3<f32>": "mat3f",
    "mat4x4<f32>": "mat4f",
    "mat3x3f": "mat3f",
    "mat4x4f": "mat4f",
}

_STD140_PRIMITIVE_LAYOUT: dict[str, tuple[int, int]] = {
    "f32": (4, 4),
    "i32": (4, 4),
    "u32": (4, 4),
    "vec2f": (8, 8),
    "vec3f": (16, 12),
    "vec4f": (16, 16),
    "vec2i": (8, 8),
    "vec3i": (16, 12),
    "vec4i": (16, 16),
    "vec2u": (8, 8),
    "vec3u": (16, 12),
    "vec4u": (16, 16),
    "mat3f": (16, 48),  # 3 columns of vec3, each padded to 16 bytes
    "mat4f": (16, 64),  # 4 columns of vec4
}


def _resolve_type(type_name: str, aliases: dict[str, str]) -> str:
    seen: set[str] = set()
    cur = type_name
    while cur in aliases and cur not in seen:
        seen.add(cur)
        cur = aliases[cur]
    return cur


def _type_layout(
    type_name: str,
    structs: dict[str, list[_StructField]],
    aliases: dict[str, str],
) -> tuple[int, int]:
    """Return ``(alignment, size)`` in bytes under std140 layout rules."""
    resolved = _resolve_type(type_name, aliases)
    canon = _CANONICAL_TYPE_MAP.get(resolved)
    if canon is not None:
        return _STD140_PRIMITIVE_LAYOUT[canon]
    if resolved in structs:
        offset = 0
        max_align = 16  # std140 rounds struct base alignment up to 16
        for f in structs[resolved]:
            f_align, f_size = _field_layout(f, structs, aliases)
            max_align = max(max_align, f_align)
            offset = _align_up(offset, f_align) + f_size
        return max_align, _align_up(offset, max_align)
    # Fallback for unknown types: treat as 16-byte aligned 16-byte slot
    return 16, 16


def _field_layout(
    f: _StructField,
    structs: dict[str, list[_StructField]],
    aliases: dict[str, str],
) -> tuple[int, int]:
    elem_align, elem_size = _type_layout(f.type_name, structs, aliases)
    if f.array_size is None:
        return elem_align, elem_size
    arr_align = _align_up(elem_align, 16)
    stride = _align_up(elem_size, 16)
    return arr_align, stride * f.array_size


def _unwrap_mx_value(value: Any) -> Any:
    """Unwrap a MaterialX ``Value`` / ``TypedValue`` to its native data."""
    if value is not None and hasattr(value, "getData"):
        return value.getData()
    return value


def _encode_primitive(canon: str, value: Any) -> bytes:
    """Serialize a Python/MaterialX value into std140 bytes."""
    value = _unwrap_mx_value(value)
    if value is None:
        return bytes(_STD140_PRIMITIVE_LAYOUT[canon][1])

    if canon == "f32":
        return struct.pack("<f", float(value))
    if canon == "i32":
        return struct.pack("<i", int(value))
    if canon == "u32":
        return struct.pack("<I", int(value))

    if canon in ("vec2f", "vec3f", "vec4f"):
        n = int(canon[3])
        vals = [float(value[i]) for i in range(n)]
        return struct.pack(f"<{n}f", *vals)
    if canon in ("vec2i", "vec3i", "vec4i"):
        n = int(canon[3])
        vals = [int(value[i]) for i in range(n)]
        return struct.pack(f"<{n}i", *vals)
    if canon in ("vec2u", "vec3u", "vec4u"):
        n = int(canon[3])
        vals = [int(value[i]) for i in range(n)]
        return struct.pack(f"<{n}I", *vals)

    if canon == "mat3f":
        # MaterialX Matrix33 rows map directly to GLSL/WGSL mat3 columns,
        # matching glUniformMatrix3fv(..., GL_FALSE, m.data()).
        if isinstance(value, mx.Matrix33):
            out = bytearray(48)
            for row in range(3):
                struct.pack_into(
                    "<3f", out, row * 16,
                    float(value[row, 0]), float(value[row, 1]), float(value[row, 2]),
                )
            return bytes(out)
        arr = np.asarray(value, dtype=np.float32).reshape(3, 3)
        out = bytearray(48)
        for row in range(3):
            struct.pack_into("<3f", out, row * 16, *arr[row].tolist())
        return bytes(out)

    if canon == "mat4f":
        # MaterialX Matrix44 rows map directly to GLSL/WGSL mat4 columns,
        # matching glUniformMatrix4fv(..., GL_FALSE, m.data()).
        if isinstance(value, mx.Matrix44):
            floats = [float(value[r, c]) for r in range(4) for c in range(4)]
            return struct.pack("<16f", *floats)
        arr = np.asarray(value, dtype=np.float32).reshape(16)
        return arr.tobytes()

    return bytes(_STD140_PRIMITIVE_LAYOUT[canon][1])


def _pack_value_into(
    buf: bytearray,
    offset: int,
    type_name: str,
    value: Any,
    structs: dict[str, list[_StructField]],
    aliases: dict[str, str],
) -> None:
    resolved = _resolve_type(type_name, aliases)
    canon = _CANONICAL_TYPE_MAP.get(resolved)
    if canon is not None:
        raw = _encode_primitive(canon, value)
        buf[offset : offset + len(raw)] = raw
        return
    if resolved in structs and isinstance(value, dict):
        cur = offset
        for sf in structs[resolved]:
            f_align, f_size = _field_layout(sf, structs, aliases)
            cur = _align_up(cur, f_align)
            if sf.name in value:
                _pack_value_into(
                    buf, cur, sf.type_name, value[sf.name], structs, aliases,
                )
            cur += f_size


def _pack_uniform_block(
    block: _UniformBlockBinding,
    values: dict[str, Any],
    structs: dict[str, list[_StructField]],
    aliases: dict[str, str],
) -> bytes:
    """Pack a uniform block's fields into an aligned std140 byte buffer."""
    offsets: list[tuple[_StructField, int, int]] = []
    cur = 0
    for f in block.fields:
        f_align, f_size = _field_layout(f, structs, aliases)
        cur = _align_up(cur, f_align)
        offsets.append((f, cur, f_size))
        cur += f_size

    total_size = max(16, _align_up(cur, 16))
    buf = bytearray(total_size)

    for f, off, _size in offsets:
        val = values.get(f.name)
        if val is None:
            continue
        if f.array_size is None:
            _pack_value_into(buf, off, f.type_name, val, structs, aliases)
        else:
            _, elem_size = _type_layout(f.type_name, structs, aliases)
            stride = _align_up(elem_size, 16)
            for idx in range(min(f.array_size, len(val))):
                _pack_value_into(
                    buf, off + idx * stride, f.type_name, val[idx],
                    structs, aliases,
                )

    return bytes(buf)


# ---------------------------------------------------------------------------
# Texture conversion & mipmap generation
# ---------------------------------------------------------------------------

def _mx_image_to_rgba_array(
    image: mx_render.Image, *, allow_float32: bool,
) -> tuple[np.ndarray, str]:
    """Convert a MaterialX ``Image`` to a contiguous 4-channel numpy array
    and the matching WebGPU ``TextureFormat`` string."""
    w = image.getWidth()
    h = image.getHeight()
    c = image.getChannelCount()
    base_type = image.getBaseType()
    ptr = image.getResourceBuffer()

    if base_type == mx_render.BaseType.UINT8:
        dtype = np.uint8
        nbytes = w * h * c
        raw = np.frombuffer(
            (ctypes.c_uint8 * nbytes).from_address(ptr), dtype=dtype,
        ).reshape((h, w, c)).copy()
        rgba = _expand_channels(raw, c, alpha_val=255)
        return rgba, "rgba8unorm"

    if base_type == mx_render.BaseType.INT8:
        nbytes = w * h * c
        raw = np.frombuffer(
            (ctypes.c_int8 * nbytes).from_address(ptr), dtype=np.int8,
        ).reshape((h, w, c))
        f32 = np.clip(raw.astype(np.float32) / 127.0, 0.0, 1.0)
        rgba = _expand_channels((f32 * 255.0).astype(np.uint8), c, alpha_val=255)
        return rgba, "rgba8unorm"

    if base_type == mx_render.BaseType.UINT16:
        nbytes = w * h * c * 2
        raw = np.frombuffer(
            (ctypes.c_uint8 * nbytes).from_address(ptr), dtype=np.uint16,
        ).reshape((h, w, c))
        f32 = raw.astype(np.float32) / 65535.0
        return _pack_float_rgba(f32, c, allow_float32=allow_float32)

    if base_type == mx_render.BaseType.INT16:
        nbytes = w * h * c * 2
        raw = np.frombuffer(
            (ctypes.c_uint8 * nbytes).from_address(ptr), dtype=np.int16,
        ).reshape((h, w, c))
        f32 = raw.astype(np.float32) / 32767.0
        return _pack_float_rgba(f32, c, allow_float32=allow_float32)

    if base_type == mx_render.BaseType.HALF:
        nbytes = w * h * c * 2
        raw = np.frombuffer(
            (ctypes.c_uint8 * nbytes).from_address(ptr), dtype=np.float16,
        ).reshape((h, w, c)).copy()
        rgba = _expand_channels(raw, c, alpha_val=np.float16(1.0))
        return rgba, "rgba16float"

    if base_type == mx_render.BaseType.FLOAT:
        nbytes = w * h * c * 4
        raw = np.frombuffer(
            (ctypes.c_uint8 * nbytes).from_address(ptr), dtype=np.float32,
        ).reshape((h, w, c)).copy()
        return _pack_float_rgba(raw, c, allow_float32=allow_float32)

    raise ValueError(f"Unsupported MaterialX image base type: {base_type}")


def _pack_float_rgba(
    arr: np.ndarray, channels: int, *, allow_float32: bool,
) -> tuple[np.ndarray, str]:
    rgba_f32 = _expand_channels(arr, channels, alpha_val=np.float32(1.0))
    if allow_float32:
        return np.ascontiguousarray(rgba_f32, dtype=np.float32), "rgba32float"
    clamped = np.clip(rgba_f32, -65504.0, 65504.0).astype(np.float16)
    return np.ascontiguousarray(clamped), "rgba16float"


def _expand_channels(arr: np.ndarray, channels: int, alpha_val: Any) -> np.ndarray:
    h, w, _ = arr.shape
    if channels == 4:
        return np.ascontiguousarray(arr)
    out = np.empty((h, w, 4), dtype=arr.dtype)
    if channels == 3:
        out[:, :, :3] = arr
        out[:, :, 3] = alpha_val
    elif channels == 2:
        out[:, :, :2] = arr
        out[:, :, 2] = 0
        out[:, :, 3] = alpha_val
    elif channels == 1:
        # Match GLTextureHandler's GL_TEXTURE_SWIZZLE_RGBA = (R, R, R, 1).
        out[:, :, 0] = arr[:, :, 0]
        out[:, :, 1] = arr[:, :, 0]
        out[:, :, 2] = arr[:, :, 0]
        out[:, :, 3] = alpha_val
    else:
        raise ValueError(f"Unsupported channel count: {channels}")
    return out


def _generate_mip_chain(base: np.ndarray) -> list[np.ndarray]:
    """Generate a full 2x2 box-filtered mip chain starting from *base*."""
    mips = [base]
    cur = base
    is_uint8 = base.dtype == np.uint8
    while cur.shape[0] > 1 or cur.shape[1] > 1:
        h, w, ch = cur.shape
        nh = max(1, h // 2)
        nw = max(1, w // 2)
        work = cur.astype(np.float32) if is_uint8 or cur.dtype == np.float16 else cur
        # Crop odd trailing pixel if needed, then 2x2 average
        sh = nh * 2 if h >= 2 else 1
        sw = nw * 2 if w >= 2 else 1
        cropped = work[:sh, :sw, :]
        if h >= 2 and w >= 2:
            down = (
                cropped[0::2, 0::2]
                + cropped[1::2, 0::2]
                + cropped[0::2, 1::2]
                + cropped[1::2, 1::2]
            ) * 0.25
        elif h >= 2:
            down = (cropped[0::2, :] + cropped[1::2, :]) * 0.5
        else:
            down = (cropped[:, 0::2] + cropped[:, 1::2]) * 0.5
        if is_uint8:
            cur = np.clip(np.round(down), 0, 255).astype(np.uint8)
        elif base.dtype == np.float16:
            cur = np.clip(down, -65504.0, 65504.0).astype(np.float16)
        else:
            cur = down.astype(np.float32)
        cur = np.ascontiguousarray(cur)
        mips.append(cur)
    return mips


# ---------------------------------------------------------------------------
# Camera & coordinate space helpers
# ---------------------------------------------------------------------------

def _gl_to_wgpu_projection(proj: mx.Matrix44) -> mx.Matrix44:
    """Remap an OpenGL projection matrix (NDC z in [-1, 1]) to WebGPU
    clip-space depth (NDC z in [0, 1]) under MaterialX's row-vector
    matrix convention (``v_clip = v_view * proj``)."""
    z_remap = mx.Matrix44(
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 0.5, 0.0,
        0.0, 0.0, 0.5, 1.0,
    )
    return proj * z_remap


# ---------------------------------------------------------------------------
# Compiled program state
# ---------------------------------------------------------------------------

@dataclass
class _CompiledProgram:
    shader: mx_gen_shader.Shader | None
    vs_module: wgpu.GPUShaderModule
    fs_module: wgpu.GPUShaderModule
    vs_parsed: _ParsedStage
    fs_parsed: _ParsedStage
    transparent: bool
    bind_group_layouts: dict[int, wgpu.GPUBindGroupLayout]
    pipeline_layout: wgpu.GPUPipelineLayout
    pipelines: dict[str, wgpu.GPURenderPipeline] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# WgpuRenderer
# ---------------------------------------------------------------------------

_VERTEX_FORMAT_MAP: dict[str, tuple[str, int]] = {
    "float": ("float32", 4),
    "f32": ("float32", 4),
    "int": ("sint32", 4),
    "i32": ("sint32", 4),
    "uint": ("uint32", 4),
    "u32": ("uint32", 4),
    "vec2": ("float32x2", 8),
    "vec2<f32>": ("float32x2", 8),
    "vec2f": ("float32x2", 8),
    "vec3": ("float32x3", 12),
    "vec3<f32>": ("float32x3", 12),
    "vec3f": ("float32x3", 12),
    "vec4": ("float32x4", 16),
    "vec4<f32>": ("float32x4", 16),
    "vec4f": ("float32x4", 16),
}

# MaterialX AddressMode / FilterType integer enums (ImageHandler.h)
_ADDRESS_MODE_MAP: dict[int, str] = {
    0: "clamp-to-edge",   # CONSTANT (core WebGPU lacks clamp-to-border)
    1: "clamp-to-edge",   # CLAMP
    2: "repeat",          # PERIODIC
    3: "mirror-repeat",   # MIRROR
}


class WgpuRenderer:
    """Headless WebGPU renderer backed by ``wgpu-py`` (Vulkan/Lavapipe, Metal, DX12).

    Mirrors the ``ShaderRenderer`` API used by ``contrib/tests/rendertest/``:
    ``initialize()``, ``createProgram(shader)``, ``render()``,
    ``captureImage()``, and scene handler accessors.  Also exposes
    :meth:`create_program_from_wgsl` to compile and render native WGSL strings
    directly without requiring a MaterialX ``Shader`` object.
    """

    def __init__(
        self,
        width: int = 512,
        height: int = 512,
        base_type: mx_render.BaseType = mx_render.BaseType.UINT8,
        *,
        power_preference: str = "low-power",
        force_fallback_adapter: bool = False,
    ) -> None:
        self._width = int(width)
        self._height = int(height)
        self._base_type = base_type
        self._power_preference = power_preference
        self._force_fallback_adapter = force_fallback_adapter

        self._screen_color = DEFAULT_SCREEN_COLOR_LIN_REC709
        self._camera = mx_render.Camera.create()
        self._geometry_handler = mx_render.GeometryHandler.create()
        self._geometry_handler.addLoader(mx_render.TinyObjLoader.create())
        self._image_handler: mx_render.ImageHandler | None = None
        self._light_handler: mx_render.LightHandler | None = None

        self._adapter: wgpu.GPUAdapter | None = None
        self._device: wgpu.GPUDevice | None = None
        self._float32_filterable = False
        self._color_texture: wgpu.GPUTexture | None = None
        self._depth_texture: wgpu.GPUTexture | None = None

        self._program: _CompiledProgram | None = None
        self._uniform_overrides: dict[str, Any] = {}

        # GPU resource caches keyed by Python object id / sampling key
        self._texture_cache: dict[int, tuple[wgpu.GPUTexture, wgpu.GPUTextureView, int]] = {}
        self._sampler_cache: dict[tuple, wgpu.GPUSampler] = {}
        self._mesh_buffers: dict[int, dict[str, wgpu.GPUBuffer]] = {}
        self._index_buffers: dict[int, tuple[wgpu.GPUBuffer, int]] = {}
        self._fallback_vertex_buffers: dict[tuple[int, int], wgpu.GPUBuffer] = {}
        self._default_texture: tuple[wgpu.GPUTexture, wgpu.GPUTextureView] | None = None
        self._default_sampler: wgpu.GPUSampler | None = None

    @classmethod
    def create(
        cls,
        width: int = 512,
        height: int = 512,
        base_type: mx_render.BaseType = mx_render.BaseType.UINT8,
        **kwargs,
    ) -> WgpuRenderer:
        return cls(width, height, base_type, **kwargs)

    # -- Lifecycle ----------------------------------------------------------

    def initialize(self) -> None:
        """Create the headless ``wgpu`` device and offscreen render targets."""
        if self._device is not None:
            return

        adapter = wgpu.gpu.request_adapter_sync(
            power_preference=self._power_preference,
            force_fallback_adapter=self._force_fallback_adapter,
        )
        if adapter is None and not self._force_fallback_adapter:
            adapter = wgpu.gpu.request_adapter_sync(force_fallback_adapter=True)
        if adapter is None:
            raise RuntimeError(
                "Failed to acquire a headless wgpu adapter. Ensure Vulkan "
                "(e.g. Mesa Lavapipe / mesa-vulkan-drivers) or a compatible "
                "GPU backend is installed."
            )

        required_features: list[str] = []
        if "float32-filterable" in adapter.features:
            required_features.append("float32-filterable")
            self._float32_filterable = True

        self._adapter = adapter
        self._device = adapter.request_device_sync(
            required_features=required_features,
        )
        self._create_render_targets()
        self._create_default_resources()

    @property
    def adapter_summary(self) -> str:
        return self._adapter.summary if self._adapter is not None else "uninitialized"

    def _create_render_targets(self) -> None:
        assert self._device is not None
        self._color_texture = self._device.create_texture(
            label="mx_color_target",
            size=(self._width, self._height, 1),
            format=wgpu.TextureFormat.rgba8unorm_srgb,
            usage=(
                wgpu.TextureUsage.RENDER_ATTACHMENT
                | wgpu.TextureUsage.COPY_SRC
            ),
        )
        self._depth_texture = self._device.create_texture(
            label="mx_depth_target",
            size=(self._width, self._height, 1),
            format=wgpu.TextureFormat.depth24plus,
            usage=wgpu.TextureUsage.RENDER_ATTACHMENT,
        )

    def _create_default_resources(self) -> None:
        assert self._device is not None
        tex = self._device.create_texture(
            label="mx_fallback_black",
            size=(2, 2, 1),
            format=wgpu.TextureFormat.rgba8unorm,
            usage=wgpu.TextureUsage.TEXTURE_BINDING | wgpu.TextureUsage.COPY_DST,
        )
        self._device.queue.write_texture(
            {"texture": tex, "mip_level": 0, "origin": (0, 0, 0)},
            bytes(2 * 2 * 4),
            {"bytes_per_row": 2 * 4, "rows_per_image": 2},
            (2, 2, 1),
        )
        self._default_texture = (tex, tex.create_view())
        self._default_sampler = self._device.create_sampler(
            label="mx_default_sampler",
            address_mode_u="repeat",
            address_mode_v="repeat",
            mag_filter="linear",
            min_filter="linear",
            mipmap_filter="linear",
        )

    def setSize(self, width: int, height: int) -> None:
        if width != self._width or height != self._height:
            self._width = int(width)
            self._height = int(height)
            if self._device is not None:
                self._create_render_targets()

    # -- Scene handler accessors (MaterialX ShaderRenderer contract) --------

    def getCamera(self) -> mx_render.Camera:
        return self._camera

    def setCamera(self, camera: mx_render.Camera) -> None:
        self._camera = camera

    def getGeometryHandler(self) -> mx_render.GeometryHandler:
        return self._geometry_handler

    def setGeometryHandler(self, handler: mx_render.GeometryHandler) -> None:
        self._geometry_handler = handler

    def getImageHandler(self) -> mx_render.ImageHandler | None:
        return self._image_handler

    def setImageHandler(self, handler: mx_render.ImageHandler) -> None:
        self._image_handler = handler

    def getLightHandler(self) -> mx_render.LightHandler | None:
        return self._light_handler

    def setLightHandler(self, handler: mx_render.LightHandler) -> None:
        self._light_handler = handler

    # -- Program compilation ------------------------------------------------

    def createProgram(self, shader: mx_gen_shader.Shader) -> None:
        """Compile a MaterialX ``Shader`` into a WebGPU render pipeline."""
        if self._device is None:
            self.initialize()

        vs_source = shader.getSourceCode(mx_gen_shader.VERTEX_STAGE)
        fs_source = shader.getSourceCode(mx_gen_shader.PIXEL_STAGE)
        if not vs_source or not fs_source:
            raise LookupError("Shader is missing vertex or pixel stage source")

        transparent = bool(shader.hasAttribute("transparent"))
        self._compile_stages(
            vs_source=vs_source,
            fs_source=fs_source,
            shader=shader,
            transparent=transparent,
            label=shader.getName(),
        )

    def create_program_from_wgsl(
        self,
        vertex_wgsl: str,
        fragment_wgsl: str | None = None,
        *,
        transparent: bool = False,
        label: str = "wgsl",
    ) -> None:
        """Compile native WGSL shader source directly into a WebGPU pipeline.

        *fragment_wgsl* may be omitted when both ``@vertex`` and ``@fragment``
        entry points live in a single WGSL module.
        """
        if self._device is None:
            self.initialize()

        fs_code = fragment_wgsl if fragment_wgsl is not None else vertex_wgsl
        self._compile_stages(
            vs_source=vertex_wgsl,
            fs_source=fs_code,
            shader=None,
            transparent=transparent,
            label=label,
        )

    def updateUniform(self, name: str, value: Any) -> None:
        """Override a uniform value for subsequent :meth:`render` calls."""
        self._uniform_overrides[name] = value

    def _compile_stages(
        self,
        *,
        vs_source: str,
        fs_source: str,
        shader: mx_gen_shader.Shader | None,
        transparent: bool,
        label: str,
    ) -> None:
        assert self._device is not None
        vs_parsed = _parse_stage(vs_source, mx_gen_shader.VERTEX_STAGE)
        fs_parsed = _parse_stage(fs_source, mx_gen_shader.PIXEL_STAGE)

        # wgpu-py's GLSL frontend detects stage from keywords in `label`.
        vs_label = f"{label}_vert"
        fs_label = f"{label}_frag"
        try:
            vs_module = self._device.create_shader_module(
                label=vs_label, code=vs_source,
            )
            fs_module = (
                vs_module
                if fs_source == vs_source and vs_parsed.language == "wgsl"
                else self._device.create_shader_module(label=fs_label, code=fs_source)
            )
        except Exception as err:
            raise LookupError(f"wgpu shader compilation failed: {err}") from err

        # Build explicit bind group layouts from parsed bindings.
        group_entries: dict[int, dict[int, dict]] = {}

        def _add_entry(group: int, binding: int, vis: int, spec: dict) -> None:
            entries = group_entries.setdefault(group, {})
            if binding in entries:
                entries[binding]["visibility"] |= vis
            else:
                entries[binding] = {
                    "binding": binding,
                    "visibility": vis,
                    **spec,
                }

        for parsed, vis in (
            (vs_parsed, wgpu.ShaderStage.VERTEX),
            (fs_parsed, wgpu.ShaderStage.FRAGMENT),
        ):
            for ub in parsed.uniform_blocks:
                _add_entry(ub.group, ub.binding, vis, {"buffer": {"type": "uniform"}})
            for tb in parsed.textures:
                _add_entry(
                    tb.group,
                    tb.binding,
                    vis,
                    {"texture": {"sample_type": "float", "view_dimension": "2d"}},
                )
            for sb in parsed.samplers:
                _add_entry(sb.group, sb.binding, vis, {"sampler": {"type": "filtering"}})

        max_group = max(group_entries.keys(), default=-1)
        bgl_map: dict[int, wgpu.GPUBindGroupLayout] = {}
        bgl_list: list[wgpu.GPUBindGroupLayout] = []
        for g in range(max_group + 1):
            entries = sorted(
                group_entries.get(g, {}).values(), key=lambda e: e["binding"],
            )
            bgl = self._device.create_bind_group_layout(
                label=f"{label}_bgl_{g}", entries=entries,
            )
            bgl_map[g] = bgl
            bgl_list.append(bgl)

        pipeline_layout = self._device.create_pipeline_layout(
            label=f"{label}_layout", bind_group_layouts=bgl_list,
        )

        program = _CompiledProgram(
            shader=shader,
            vs_module=vs_module,
            fs_module=fs_module,
            vs_parsed=vs_parsed,
            fs_parsed=fs_parsed,
            transparent=transparent,
            bind_group_layouts=bgl_map,
            pipeline_layout=pipeline_layout,
        )

        # Build pipeline(s) eagerly so validation/link errors surface in
        # createProgram(), matching GlslRenderer.createProgram().
        try:
            self._build_pipeline(program, cull_mode="none")
            if transparent:
                self._build_pipeline(program, cull_mode="front")
        except Exception as err:
            raise LookupError(f"wgpu pipeline creation failed: {err}") from err

        self._program = program
        self._uniform_overrides.clear()

    def _build_pipeline(
        self, program: _CompiledProgram, *, cull_mode: str,
    ) -> wgpu.GPURenderPipeline:
        assert self._device is not None
        if cull_mode in program.pipelines:
            return program.pipelines[cull_mode]

        vertex_buffers = []
        for vi in program.vs_parsed.vertex_inputs:
            fmt, stride = _VERTEX_FORMAT_MAP.get(vi.type_name, ("float32x3", 12))
            vertex_buffers.append(
                {
                    "array_stride": stride,
                    "step_mode": "vertex",
                    "attributes": [
                        {
                            "format": fmt,
                            "offset": 0,
                            "shader_location": vi.location,
                        }
                    ],
                }
            )

        color_target: dict[str, Any] = {
            "format": wgpu.TextureFormat.rgba8unorm_srgb,
            "write_mask": wgpu.ColorWrite.ALL,
        }
        if program.transparent:
            color_target["blend"] = {
                "color": {
                    "src_factor": "src-alpha",
                    "dst_factor": "one-minus-src-alpha",
                    "operation": "add",
                },
                "alpha": {
                    "src_factor": "one",
                    "dst_factor": "one-minus-src-alpha",
                    "operation": "add",
                },
            }

        pipeline = self._device.create_render_pipeline(
            label=f"mx_pipeline_{cull_mode}",
            layout=program.pipeline_layout,
            vertex={
                "module": program.vs_module,
                "entry_point": program.vs_parsed.entry_point,
                "buffers": vertex_buffers,
            },
            primitive={
                "topology": wgpu.PrimitiveTopology.triangle_list,
                "front_face": wgpu.FrontFace.ccw,
                "cull_mode": cull_mode,
            },
            depth_stencil={
                "format": wgpu.TextureFormat.depth24plus,
                "depth_write_enabled": True,
                "depth_compare": wgpu.CompareFunction.less,
            },
            multisample={"count": 1},
            fragment={
                "module": program.fs_module,
                "entry_point": program.fs_parsed.entry_point,
                "targets": [color_target],
            },
        )
        program.pipelines[cull_mode] = pipeline
        return pipeline

    # -- Uniform & resource binding -----------------------------------------

    def _collect_uniform_values(
        self, program: _CompiledProgram,
    ) -> tuple[dict[str, Any], dict[str, str], dict[str, dict[str, Any]]]:
        """Collect all uniform values, filename paths, and sampling properties.

        Returns ``(uniform_values, filename_values, public_port_values)``.
        """
        values: dict[str, Any] = {}
        filenames: dict[str, str] = {}
        public_ports: dict[str, Any] = {}

        # 1. Defaults from MaterialX Shader VariableBlocks
        if program.shader is not None:
            for st_name in (mx_gen_shader.VERTEX_STAGE, mx_gen_shader.PIXEL_STAGE):
                stage = program.shader.getStage(st_name)
                for blk_name, block in stage.getUniformBlocks().items():
                    for i in range(len(block)):
                        port = block[i]
                        var = port.getVariable()
                        port_type = port.getType().getName()
                        if port_type == "filename":
                            filenames[var] = port.getValueString()
                            continue
                        val = _unwrap_mx_value(port.getValue())
                        if val is not None:
                            values[var] = val
                            if blk_name == "PublicUniforms":
                                public_ports[var] = val

        # 2. Camera / view matrices (matching GlslProgram::bindViewInformation)
        if self._camera is not None:
            world = self._camera.getWorldMatrix()
            world_inv = world.getInverse()
            view = self._camera.getViewMatrix()
            view_inv = view.getInverse()
            proj_gl = self._camera.getProjectionMatrix()
            proj = _gl_to_wgpu_projection(proj_gl)
            proj_inv = proj.getInverse()
            view_proj = view * proj
            world_view_proj = world * view_proj

            values.update({
                "u_viewPosition": self._camera.getViewPosition(),
                "u_viewDirection": self._camera.getViewDirection(),
                "u_worldMatrix": world,
                "u_worldTransposeMatrix": world.getTranspose(),
                "u_worldInverseMatrix": world_inv,
                "u_worldInverseTransposeMatrix": world_inv.getTranspose(),
                "u_viewMatrix": view,
                "u_viewTransposeMatrix": view.getTranspose(),
                "u_viewInverseMatrix": view_inv,
                "u_viewInverseTransposeMatrix": view_inv.getTranspose(),
                "u_projectionMatrix": proj,
                "u_projectionTransposeMatrix": proj.getTranspose(),
                "u_projectionInverseMatrix": proj_inv,
                "u_projectionInverseTransposeMatrix": proj_inv.getTranspose(),
                "u_viewProjectionMatrix": view_proj,
                "u_worldViewProjectionMatrix": world_view_proj,
            })

        # 3. Lighting uniforms (matching GlslProgram::bindLighting)
        if self._light_handler is not None:
            lh = self._light_handler
            env_rot = (
                mx.Matrix44.createRotationY(math.pi)
                * lh.getLightTransform().getTranspose()
            )
            values["u_envMatrix"] = env_rot
            values["u_envRadianceSamples"] = int(lh.getEnvSampleCount())
            values["u_envLightIntensity"] = float(
                lh.getEnvLightIntensity()
                if hasattr(lh, "getEnvLightIntensity")
                else 1.0
            )
            values["u_refractionTwoSided"] = 1 if lh.getRefractionTwoSided() else 0
            rad_img = self._resolve_env_radiance_image()
            if rad_img is not None:
                values["u_envRadianceMips"] = int(rad_img.getMaxMipCount())
            values["u_numActiveLightSources"] = (
                len(lh.getLightSources()) if lh.getDirectLighting() else 0
            )

        # 4. Time / frame defaults
        values.setdefault("u_frame", 0.0)
        values.setdefault("u_time", 0.0)
        values.setdefault("u_alphaThreshold", 0.001)

        # 5. User uniform overrides
        values.update(self._uniform_overrides)

        return values, filenames, public_ports

    def _resolve_env_radiance_image(self) -> mx_render.Image | None:
        if self._light_handler is None:
            return None
        if not self._light_handler.getIndirectLighting():
            return self._image_handler.getZeroImage() if self._image_handler else None
        if (
            hasattr(self._light_handler, "getUsePrefilteredMap")
            and self._light_handler.getUsePrefilteredMap()
        ):
            return self._light_handler.getEnvPrefilteredMap()
        return self._light_handler.getEnvRadianceMap()

    def _resolve_env_irradiance_image(self) -> mx_render.Image | None:
        if self._light_handler is None:
            return None
        if not self._light_handler.getIndirectLighting():
            return self._image_handler.getZeroImage() if self._image_handler else None
        return self._light_handler.getEnvIrradianceMap()

    def _get_or_upload_texture(
        self, image: mx_render.Image | None,
    ) -> tuple[wgpu.GPUTextureView, int]:
        assert self._device is not None and self._default_texture is not None
        if image is None or image.getResourceBuffer() == 0:
            return self._default_texture[1], 1

        # Key on the underlying C++ buffer address + dimensions so repeated
        # frames reuse uploaded HDR/material textures without re-mipmapping.
        key = (
            image.getResourceBuffer(),
            image.getWidth(),
            image.getHeight(),
            image.getChannelCount(),
            int(image.getBaseType()),
        )
        cached = self._texture_cache.get(key)
        if cached is not None:
            return cached[1], cached[2]

        rgba, fmt = _mx_image_to_rgba_array(
            image, allow_float32=self._float32_filterable,
        )
        mips = _generate_mip_chain(rgba)
        h, w, _ = rgba.shape
        tex = self._device.create_texture(
            size=(w, h, 1),
            mip_level_count=len(mips),
            format=fmt,
            usage=wgpu.TextureUsage.TEXTURE_BINDING | wgpu.TextureUsage.COPY_DST,
        )
        for level, mip in enumerate(mips):
            mh, mw, _ = mip.shape
            bpr = mw * mip.shape[2] * mip.dtype.itemsize
            self._device.queue.write_texture(
                {"texture": tex, "mip_level": level, "origin": (0, 0, 0)},
                mip.tobytes(),
                {"bytes_per_row": bpr, "rows_per_image": mh},
                (mw, mh, 1),
            )
        view = tex.create_view()
        self._texture_cache[key] = (tex, view, len(mips))
        return view, len(mips)

    def _get_or_create_sampler(
        self,
        *,
        address_u: str = "repeat",
        address_v: str = "repeat",
        filter_mode: str = "linear",
        enable_mipmaps: bool = True,
    ) -> wgpu.GPUSampler:
        assert self._device is not None
        mipmap_filter = filter_mode if enable_mipmaps else "nearest"
        max_aniso = (
            16
            if (filter_mode == "linear" and mipmap_filter == "linear")
            else 1
        )
        key = (address_u, address_v, filter_mode, mipmap_filter, max_aniso)
        cached = self._sampler_cache.get(key)
        if cached is not None:
            return cached
        sampler = self._device.create_sampler(
            address_mode_u=address_u,
            address_mode_v=address_v,
            mag_filter=filter_mode,
            min_filter=filter_mode,
            mipmap_filter=mipmap_filter,
            max_anisotropy=max_aniso,
        )
        self._sampler_cache[key] = sampler
        return sampler

    def _resolve_texture_and_sampler(
        self,
        var_name: str,
        filenames: dict[str, str],
        public_ports: dict[str, Any],
    ) -> tuple[wgpu.GPUTextureView, wgpu.GPUSampler]:
        if var_name == "u_envRadiance":
            view, _ = self._get_or_upload_texture(self._resolve_env_radiance_image())
            sampler = self._get_or_create_sampler(
                address_u="repeat", address_v="clamp-to-edge", filter_mode="linear",
            )
            return view, sampler

        if var_name == "u_envIrradiance":
            view, _ = self._get_or_upload_texture(self._resolve_env_irradiance_image())
            sampler = self._get_or_create_sampler(
                address_u="repeat", address_v="clamp-to-edge", filter_mode="linear",
            )
            return view, sampler

        if var_name == "u_albedoTable" and self._light_handler is not None:
            view, _ = self._get_or_upload_texture(self._light_handler.getAlbedoTable())
            sampler = self._get_or_create_sampler(
                address_u="clamp-to-edge", address_v="clamp-to-edge", filter_mode="linear",
            )
            return view, sampler

        # Material texture: extract sampling properties from PublicUniforms
        # (mirrors ImageSamplingProperties::setProperties in ImageHandler.cpp).
        root = var_name.rsplit("_", 1)[0] if "_" in var_name else var_name
        u_addr_val = public_ports.get(f"{root}_uaddressmode")
        v_addr_val = public_ports.get(f"{root}_vaddressmode")
        filt_val = public_ports.get(f"{root}_filtertype")
        default_val = public_ports.get(f"{root}_default")
        if default_val is None:
            default_val = public_ports.get(f"{root}_default_cm_in")

        u_addr = _ADDRESS_MODE_MAP.get(
            int(u_addr_val) if isinstance(u_addr_val, int) else 2, "repeat",
        )
        v_addr = _ADDRESS_MODE_MAP.get(
            int(v_addr_val) if isinstance(v_addr_val, int) else 2, "repeat",
        )
        filt_mode = "nearest" if filt_val == 0 else "linear"

        default_color = _to_color4(default_val)
        file_name = filenames.get(var_name, "")
        image = None
        if self._image_handler is not None:
            image = self._image_handler.acquireImage(file_name, default_color)

        view, _ = self._get_or_upload_texture(image)
        sampler = self._get_or_create_sampler(
            address_u=u_addr, address_v=v_addr, filter_mode=filt_mode,
        )
        return view, sampler

    def _build_bind_groups(
        self, program: _CompiledProgram,
    ) -> tuple[dict[int, wgpu.GPUBindGroup], list[wgpu.GPUBuffer]]:
        assert self._device is not None
        values, filenames, public_ports = self._collect_uniform_values(program)

        # Merge structs & type aliases from both stages
        structs = {**program.vs_parsed.structs, **program.fs_parsed.structs}
        aliases = {**program.vs_parsed.type_aliases, **program.fs_parsed.type_aliases}

        group_bindings: dict[int, dict[int, dict]] = {}
        temp_buffers: list[wgpu.GPUBuffer] = []
        resolved_tex: dict[str, tuple[wgpu.GPUTextureView, wgpu.GPUSampler]] = {}

        for parsed in (program.vs_parsed, program.fs_parsed):
            for ub in parsed.uniform_blocks:
                if ub.binding in group_bindings.get(ub.group, {}):
                    continue
                packed = _pack_uniform_block(ub, values, structs, aliases)
                buf = self._device.create_buffer_with_data(
                    label=f"ubo_{ub.name}",
                    data=packed,
                    usage=wgpu.BufferUsage.UNIFORM,
                )
                temp_buffers.append(buf)
                group_bindings.setdefault(ub.group, {})[ub.binding] = {
                    "binding": ub.binding,
                    "resource": {"buffer": buf, "offset": 0, "size": len(packed)},
                }

            for tb in parsed.textures:
                if tb.binding in group_bindings.get(tb.group, {}):
                    continue
                if tb.var_name not in resolved_tex:
                    resolved_tex[tb.var_name] = self._resolve_texture_and_sampler(
                        tb.var_name, filenames, public_ports,
                    )
                view, _ = resolved_tex[tb.var_name]
                group_bindings.setdefault(tb.group, {})[tb.binding] = {
                    "binding": tb.binding,
                    "resource": view,
                }

            for sb in parsed.samplers:
                if sb.binding in group_bindings.get(sb.group, {}):
                    continue
                if sb.var_name not in resolved_tex:
                    resolved_tex[sb.var_name] = self._resolve_texture_and_sampler(
                        sb.var_name, filenames, public_ports,
                    )
                _, sampler = resolved_tex[sb.var_name]
                group_bindings.setdefault(sb.group, {})[sb.binding] = {
                    "binding": sb.binding,
                    "resource": sampler,
                }

        bind_groups: dict[int, wgpu.GPUBindGroup] = {}
        for g, bgl in program.bind_group_layouts.items():
            entries = sorted(
                group_bindings.get(g, {}).values(), key=lambda e: e["binding"],
            )
            bind_groups[g] = self._device.create_bind_group(
                layout=bgl, entries=entries,
            )
        return bind_groups, temp_buffers

    # -- Geometry buffer management -----------------------------------------

    def _get_vertex_buffer(
        self, mesh: mx_render.Mesh, vi: _VertexInput,
    ) -> wgpu.GPUBuffer:
        assert self._device is not None
        mesh_key = id(mesh)
        cache = self._mesh_buffers.setdefault(mesh_key, {})
        if vi.name in cache:
            return cache[vi.name]

        stream = mesh.getStream(vi.name)
        fmt, expected_stride = _VERTEX_FORMAT_MAP.get(vi.type_name, ("float32x3", 12))
        if stream is not None and len(stream.getData()) > 0:
            raw_floats = np.asarray(stream.getData(), dtype=np.float32)
            # Note: scene_setup.py packs integer geomprop values via float
            # bit-reinterpretation (struct.unpack('f', struct.pack('i', v))),
            # so raw float32 bytes already hold the exact int32 bit pattern!
            buf = self._device.create_buffer_with_data(
                label=f"vbo_{vi.name}",
                data=raw_floats.tobytes(),
                usage=wgpu.BufferUsage.VERTEX,
            )
            cache[vi.name] = buf
            return buf

        # Fallback zero buffer if a shader requests an attribute not on the mesh
        vcount = max(1, mesh.getVertexCount())
        fb_key = (vcount, expected_stride)
        fb = self._fallback_vertex_buffers.get(fb_key)
        if fb is None:
            fb = self._device.create_buffer_with_data(
                label=f"vbo_fallback_{vi.name}",
                data=bytes(vcount * expected_stride),
                usage=wgpu.BufferUsage.VERTEX,
            )
            self._fallback_vertex_buffers[fb_key] = fb
        return fb

    def _get_index_buffer(
        self, partition: mx_render.MeshPartition,
    ) -> tuple[wgpu.GPUBuffer, int]:
        assert self._device is not None
        part_key = id(partition)
        cached = self._index_buffers.get(part_key)
        if cached is not None:
            return cached
        indices = np.asarray(partition.getIndices(), dtype=np.uint32)
        buf = self._device.create_buffer_with_data(
            label="ibo",
            data=indices.tobytes(),
            usage=wgpu.BufferUsage.INDEX,
        )
        result = (buf, len(indices))
        self._index_buffers[part_key] = result
        return result

    # -- Rendering & readback -----------------------------------------------

    def render(self) -> None:
        """Render the loaded scene geometry with the current compiled program."""
        if self._device is None or self._color_texture is None or self._depth_texture is None:
            raise RuntimeError("WgpuRenderer.initialize() must be called before render()")
        if self._program is None:
            raise LookupError("No shader program compiled; call createProgram() first")

        program = self._program
        bind_groups, _temp_buffers = self._build_bind_groups(program)

        encoder = self._device.create_command_encoder(label="mx_render_encoder")
        r, g, b = self._screen_color
        render_pass = encoder.begin_render_pass(
            color_attachments=[
                {
                    "view": self._color_texture.create_view(),
                    "resolve_target": None,
                    "clear_value": (r, g, b, 1.0),
                    "load_op": wgpu.LoadOp.clear,
                    "store_op": wgpu.StoreOp.store,
                }
            ],
            depth_stencil_attachment={
                "view": self._depth_texture.create_view(),
                "depth_clear_value": 1.0,
                "depth_load_op": wgpu.LoadOp.clear,
                "depth_store_op": wgpu.StoreOp.store,
            },
        )

        for group_idx, bg in bind_groups.items():
            render_pass.set_bind_group(group_idx, bg)

        meshes = self._geometry_handler.getMeshes()
        for mesh in meshes:
            for slot, vi in enumerate(program.vs_parsed.vertex_inputs):
                vbo = self._get_vertex_buffer(mesh, vi)
                render_pass.set_vertex_buffer(slot, vbo)

            for part_idx in range(mesh.getPartitionCount()):
                part = mesh.getPartition(part_idx)
                if part.getFaceCount() == 0:
                    continue
                ibo, idx_count = self._get_index_buffer(part)
                render_pass.set_index_buffer(ibo, wgpu.IndexFormat.uint32)

                if program.transparent:
                    # Two-pass back-then-front transparency matching GlslRenderer.
                    render_pass.set_pipeline(program.pipelines["front"])
                    render_pass.draw_indexed(idx_count, 1, 0, 0, 0)

                render_pass.set_pipeline(program.pipelines["none"])
                render_pass.draw_indexed(idx_count, 1, 0, 0, 0)

        render_pass.end()
        self._device.queue.submit([encoder.finish()])

    def capture_rgba_array(self) -> np.ndarray:
        """Read back the rendered framebuffer as a top-down ``(H, W, 4)`` uint8 array."""
        if self._device is None or self._color_texture is None:
            raise RuntimeError("WgpuRenderer is not initialized")

        bytes_per_pixel = 4
        unaligned_bpr = self._width * bytes_per_pixel
        aligned_bpr = _align_up(unaligned_bpr, 256)
        buf_size = aligned_bpr * self._height

        staging = self._device.create_buffer(
            label="mx_readback_staging",
            size=buf_size,
            usage=wgpu.BufferUsage.COPY_DST | wgpu.BufferUsage.MAP_READ,
        )
        encoder = self._device.create_command_encoder(label="mx_readback_encoder")
        encoder.copy_texture_to_buffer(
            {"texture": self._color_texture, "mip_level": 0, "origin": (0, 0, 0)},
            {
                "buffer": staging,
                "offset": 0,
                "bytes_per_row": aligned_bpr,
                "rows_per_image": self._height,
            },
            (self._width, self._height, 1),
        )
        self._device.queue.submit([encoder.finish()])

        staging.map_sync(wgpu.MapMode.READ)
        try:
            mapped = staging.read_mapped()
            raw = np.frombuffer(mapped, dtype=np.uint8).reshape(
                (self._height, aligned_bpr),
            )
            rgba = np.ascontiguousarray(raw[:, :unaligned_bpr]).reshape(
                (self._height, self._width, 4),
            )
        finally:
            staging.unmap()
            staging.destroy()
        return rgba

    def captureImage(self, image: mx_render.Image | None = None) -> mx_render.Image:
        """Read back the rendered framebuffer as a MaterialX ``Image``."""
        rgba = self.capture_rgba_array()
        if (
            image is None
            or image.getWidth() != self._width
            or image.getHeight() != self._height
            or image.getChannelCount() != 4
            or image.getBaseType() != mx_render.BaseType.UINT8
        ):
            image = mx_render.Image.create(
                self._width, self._height, 4, mx_render.BaseType.UINT8,
            )
            image.createResourceBuffer()
        ctypes.memmove(image.getResourceBuffer(), rgba.ctypes.data, rgba.nbytes)
        return image


def _to_color4(val: Any) -> mx.Color4:
    if val is None:
        return mx.Color4(0.0, 0.0, 0.0, 1.0)
    if isinstance(val, mx.Color4):
        return val
    if isinstance(val, (mx.Color3, mx.Vector3)):
        return mx.Color4(val[0], val[1], val[2], 1.0)
    if isinstance(val, mx.Vector4):
        return mx.Color4(val[0], val[1], val[2], val[3])
    if isinstance(val, mx.Vector2):
        return mx.Color4(val[0], val[1], 0.0, 1.0)
    if isinstance(val, (int, float)):
        f = float(val)
        return mx.Color4(f, f, f, 1.0)
    return mx.Color4(0.0, 0.0, 0.0, 1.0)
