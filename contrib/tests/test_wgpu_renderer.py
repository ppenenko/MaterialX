"""Unit and integration tests for :mod:`rendertest.wgpu_renderer`.

Covers:
1. Pure-Python std140 uniform packing and shader language/binding reflection
   (runs even without a GPU / under ``--no-render``).
2. Direct **native WGSL** compilation and headless rendering via
   :meth:`WgpuRenderer.create_program_from_wgsl` (ready for upstream
   ``MaterialXGenWgsl`` / ASWF PR #2996).
3. MaterialX :class:`~rendertest.backends.WgslBackend` rendering on the
   standard sphere scene.
"""
from __future__ import annotations

import struct
import numpy as np
import pytest

pytest.importorskip("wgpu")

import MaterialX as mx

from rendertest.wgpu_renderer import (
    DEFAULT_SCREEN_COLOR_SRGB,
    WgpuRenderer,
    _UniformBlockBinding,
    _StructField,
    _pack_uniform_block,
    _parse_stage,
    detect_shader_language,
)
import MaterialX.PyMaterialXGenShader as mx_gen_shader
import MaterialX.PyMaterialXRender as mx_render


# ---------------------------------------------------------------------------
# Pure-Python reflection & std140 packing tests (no GPU needed)
# ---------------------------------------------------------------------------

def test_detect_shader_language():
    glsl = "#version 450\nvoid main() {}\n"
    wgsl = "@vertex fn vs_main() -> @builtin(position) vec4<f32> { return vec4<f32>(0.0); }\n"
    assert detect_shader_language(glsl) == "glsl"
    assert detect_shader_language(wgsl) == "wgsl"


def test_parse_native_wgsl_bindings():
    wgsl = """
    struct CameraUBO {
        u_worldMatrix: mat4x4<f32>,
        u_exposure: f32,
    }
    @group(0) @binding(0) var<uniform> camera: CameraUBO;
    @group(0) @binding(1) var u_envRadiance_texture: texture_2d<f32>;
    @group(0) @binding(2) var u_envRadiance_sampler: sampler;

    struct VertexIn {
        @location(0) i_position: vec3<f32>,
        @location(1) i_normal: vec3<f32>,
    }
    @vertex
    fn vs_main(in: VertexIn) -> @builtin(position) vec4<f32> {
        return camera.u_worldMatrix * vec4<f32>(in.i_position, 1.0);
    }
    """
    parsed = _parse_stage(wgsl, mx_gen_shader.VERTEX_STAGE)
    assert parsed.language == "wgsl"
    assert parsed.entry_point == "vs_main"
    assert len(parsed.uniform_blocks) == 1
    assert parsed.uniform_blocks[0].binding == 0
    assert [f.name for f in parsed.uniform_blocks[0].fields] == [
        "u_worldMatrix", "u_exposure",
    ]
    assert len(parsed.textures) == 1
    assert parsed.textures[0].var_name == "u_envRadiance"
    assert parsed.textures[0].binding == 1
    assert len(parsed.samplers) == 1
    assert parsed.samplers[0].var_name == "u_envRadiance"
    assert parsed.samplers[0].binding == 2
    assert [(v.location, v.name) for v in parsed.vertex_inputs] == [
        (0, "i_position"),
        (1, "i_normal"),
    ]


def test_std140_packing_scalars_structs_and_matrices():
    # Mirrors PublicUniforms_pixel starting with MaterialX built-in structs
    # followed by scalar/vec3/bool-as-int uniforms.
    structs = {
        "surfaceshader": [
            _StructField("color", "vec3"),
            _StructField("transparency", "vec3"),
        ],
        "displacementshader": [
            _StructField("offset", "vec3"),
            _StructField("scale", "float"),
        ],
    }
    block = _UniformBlockBinding(
        group=0,
        binding=0,
        name="TestBlock",
        stage=mx_gen_shader.PIXEL_STAGE,
        fields=[
            _StructField("back", "surfaceshader"),     # offset 0..32
            _StructField("disp", "displacementshader"),  # offset 32..48
            _StructField("base", "float"),             # offset 48..52
            _StructField("base_color", "vec3"),        # offset 64..76
            _StructField("flag", "int"),               # offset 76..80
            _StructField("xform", "mat3"),             # offset 80..128
        ],
    )
    m3 = mx.Matrix33(1, 2, 3, 4, 5, 6, 7, 8, 9)
    packed = _pack_uniform_block(
        block,
        {
            "base": 0.75,
            "base_color": mx.Color3(0.1, 0.2, 0.3),
            "flag": True,
            "xform": m3,
        },
        structs=structs,
        aliases={},
    )
    assert len(packed) == 128
    assert struct.unpack_from("<f", packed, 48)[0] == pytest.approx(0.75)
    assert struct.unpack_from("<3f", packed, 64) == pytest.approx((0.1, 0.2, 0.3))
    assert struct.unpack_from("<i", packed, 76)[0] == 1
    assert struct.unpack_from("<3f", packed, 80) == pytest.approx((1.0, 2.0, 3.0))
    assert struct.unpack_from("<3f", packed, 96) == pytest.approx((4.0, 5.0, 6.0))
    assert struct.unpack_from("<3f", packed, 112) == pytest.approx((7.0, 8.0, 9.0))


# ---------------------------------------------------------------------------
# Headless wgpu-py native WGSL rendering test
# ---------------------------------------------------------------------------

_NATIVE_WGSL_TEST_SHADER = """
struct CameraUniforms {
    u_worldMatrix: mat4x4<f32>,
    u_viewProjectionMatrix: mat4x4<f32>,
    u_worldInverseTransposeMatrix: mat4x4<f32>,
}

struct MaterialUniforms {
    u_albedo: vec3<f32>,
    u_gain: f32,
}

@group(0) @binding(0) var<uniform> camera: CameraUniforms;
@group(0) @binding(1) var<uniform> mat: MaterialUniforms;

struct VertexIn {
    @location(0) i_position: vec3<f32>,
    @location(1) i_normal: vec3<f32>,
}

struct VertexOut {
    @builtin(position) clip_pos: vec4<f32>,
    @location(0) normal_world: vec3<f32>,
}

@vertex
fn vs_main(v: VertexIn) -> VertexOut {
    var out: VertexOut;
    let pos_w = camera.u_worldMatrix * vec4<f32>(v.i_position, 1.0);
    out.clip_pos = camera.u_viewProjectionMatrix * pos_w;
    out.normal_world = normalize((camera.u_worldInverseTransposeMatrix * vec4<f32>(v.i_normal, 0.0)).xyz);
    return out;
}

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let n = normalize(in.normal_world);
    let l = normalize(vec3<f32>(0.4, 0.6, 0.7));
    let ndotl = max(dot(n, l), 0.1);
    return vec4<f32>(mat.u_albedo * (ndotl * mat.u_gain), 1.0);
}
"""


@pytest.mark.wgsl
def test_native_wgsl_render_sphere(repo_root, search_path, cli_options):
    """Verify WgpuRenderer compiles and renders a native WGSL shader module."""
    if cli_options.no_render:
        pytest.skip("Skipped under --no-render")

    from rendertest.scene_setup import SceneOptions, setup_raster_scene

    opts = SceneOptions.from_repo(repo_root, env_sample_count=16)
    renderer = WgpuRenderer.create(128, 128, mx_render.BaseType.UINT8)
    renderer.initialize()
    ih = mx_render.ImageHandler.create(mx_render.StbImageLoader.create())
    setup_raster_scene(renderer, ih, search_path, opts)

    renderer.create_program_from_wgsl(_NATIVE_WGSL_TEST_SHADER, label="native_wgsl_sphere")
    renderer.updateUniform("u_albedo", mx.Color3(0.8, 0.25, 0.1))
    renderer.updateUniform("u_gain", 1.0)
    renderer.render()

    rgba = renderer.capture_rgba_array()
    assert rgba.shape == (128, 128, 4)
    assert rgba.dtype == np.uint8

    # Corner background matches MaterialX DEFAULT_SCREEN_COLOR_SRGB (0.3, 0.3, 0.32)
    expected_bg = np.array([round(c * 255) for c in DEFAULT_SCREEN_COLOR_SRGB])
    assert np.all(np.abs(rgba[0, 0, :3].astype(int) - expected_bg) <= 1)

    # Center pixel hits the shaded red-orange sphere (R > G > B)
    center = rgba[64, 64, :3]
    assert int(center[0]) > int(center[1]) > int(center[2])
    assert int(center[0]) > 150
