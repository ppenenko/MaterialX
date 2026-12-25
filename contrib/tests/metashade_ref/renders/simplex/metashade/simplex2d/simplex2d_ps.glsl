#version 400


struct BSDF { vec3 response; vec3 throughput; };
#define EDF vec3
struct VDF { vec3 response; vec3 throughput; };
struct surfaceshader { vec3 color; vec3 transparency; };
struct volumeshader { vec3 color; vec3 transparency; };
struct displacementshader { vec3 offset; float scale; };
struct lightshader { vec3 intensity; vec3 direction; };
#define material surfaceshader

// Uniform block: PublicUniforms
uniform surfaceshader backsurfaceshader;
uniform displacementshader displacementshader1;
uniform int uv_index = 0;
uniform vec2 scaled_uv_in2 = vec2(10.000000, 10.000000);
uniform float noise_half_in2 = 0.500000;
uniform float noise_bias_in2 = 0.500000;
uniform float unlit_emission = 1.000000;
uniform float unlit_transmission = 0.000000;
uniform vec3 unlit_transmission_color = vec3(1.000000, 1.000000, 1.000000);
uniform float unlit_opacity = 1.000000;

in VertexData
{
    vec2 texcoord_0;
} vd;

// Pixel shader outputs
out vec4 out1;

#define M_FLOAT_EPS 1e-8
#define M_PI 3.1415926535897932

#define mx_mod mod
#define mx_inverse inverse
#define mx_inversesqrt inversesqrt
#define mx_sin sin
#define mx_cos cos
#define mx_tan tan
#define mx_asin asin
#define mx_acos acos
#define mx_atan atan
#define mx_radians radians
#define mx_float_bits_to_int floatBitsToInt

vec2 mx_matrix_mul(vec2 v, mat2 m) { return v * m; }
vec3 mx_matrix_mul(vec3 v, mat3 m) { return v * m; }
vec4 mx_matrix_mul(vec4 v, mat4 m) { return v * m; }
vec2 mx_matrix_mul(mat2 m, vec2 v) { return m * v; }
vec3 mx_matrix_mul(mat3 m, vec3 v) { return m * v; }
vec4 mx_matrix_mul(mat4 m, vec4 v) { return m * v; }
mat2 mx_matrix_mul(mat2 m1, mat2 m2) { return m1 * m2; }
mat3 mx_matrix_mul(mat3 m1, mat3 m2) { return m1 * m2; }
mat4 mx_matrix_mul(mat4 m1, mat4 m2) { return m1 * m2; }

float mx_square(float x)
{
    return x*x;
}

vec2 mx_square(vec2 x)
{
    return x*x;
}

vec3 mx_square(vec3 x)
{
    return x*x;
}

vec3 mx_srgb_encode(vec3 color)
{
    bvec3 isAbove = greaterThan(color, vec3(0.0031308));
    vec3 linSeg = color * 12.92;
    vec3 powSeg = 1.055 * pow(max(color, vec3(0.0)), vec3(1.0 / 2.4)) - 0.055;
    return mix(linSeg, powSeg, isAbove);
}

#define AIRY_FRESNEL_ITERATIONS 2

// 2D simplex noise in [-1, 1], matching OSL's noise("simplex", x, y).
// 
// Args:
// texcoord: 2D input coordinates
//
float simplex2d(vec2 texcoord)
{
	float s = (texcoord.x + texcoord.y) * 0.366025403;
	int i = int(floor(texcoord.x + s));
	int j = int(floor(texcoord.y + s));
	float t = float(i + j) * 0.211324865;
	float x0 = texcoord.x - (float(i) - t);
	float y0 = texcoord.y - (float(j) - t);
	int i1 = 0;
	int j1 = 1;
	if (x0 > y0)
	{
		i1 = 1;
		j1 = 0;
	}
	float x1 = (x0 - float(i1)) + 0.211324865;
	float y1 = (y0 - float(j1)) + 0.211324865;
	float x2 = (x0 - 1.0) + 0.42264973;
	float y2 = (y0 - 1.0) + 0.42264973;
	float n = 0.0;
	float t0 = (0.5 - (x0 * x0)) - (y0 * y0);
	if (t0 >= 0.0)
	{
		uint a = uint(i);
		uint b = uint(j);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t0 * t0;
		n += (tsq * tsq) * ((gx * x0) + (gy * y0));
	}
	float t1 = (0.5 - (x1 * x1)) - (y1 * y1);
	if (t1 >= 0.0)
	{
		uint a = uint(i + i1);
		uint b = uint(j + j1);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t1 * t1;
		n += (tsq * tsq) * ((gx * x1) + (gy * y1));
	}
	float t2 = (0.5 - (x2 * x2)) - (y2 * y2);
	if (t2 >= 0.0)
	{
		uint a = uint(i + 1);
		uint b = uint(j + 1);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t2 * t2;
		n += (tsq * tsq) * ((gx * x2) + (gy * y2));
	}
	return n * 64.0;
}

void mx_simplex2d_float(vec2 texcoord, out float out_)
{
	out_ = simplex2d(texcoord);
}

// 3D simplex noise in [-1, 1], matching OSL's noise("simplex", point).
// 
// Args:
// position: 3D input position
//
float simplex3d(vec3 position)
{
	float s = ((position.x + position.y) + position.z) * 0.333333333;
	int i = int(floor(position.x + s));
	int j = int(floor(position.y + s));
	int k = int(floor(position.z + s));
	float t = float((i + j) + k) * 0.166666667;
	float x0 = position.x - (float(i) - t);
	float y0 = position.y - (float(j) - t);
	float z0 = position.z - (float(k) - t);
	int i1 = 0;
	int j1 = 0;
	int k1 = 0;
	int i2 = 0;
	int j2 = 0;
	int k2 = 0;
	if (x0 >= y0)
	{
		if (y0 >= z0)
		{
			i1 = 1;
			i2 = 1;
			j2 = 1;
		}
		else
		{
			if (x0 >= z0)
			{
				i1 = 1;
				i2 = 1;
				k2 = 1;
			}
			else
			{
				k1 = 1;
				i2 = 1;
				k2 = 1;
			}
		}
	}
	else
	{
		if (y0 < z0)
		{
			k1 = 1;
			j2 = 1;
			k2 = 1;
		}
		else
		{
			if (x0 < z0)
			{
				j1 = 1;
				j2 = 1;
				k2 = 1;
			}
			else
			{
				j1 = 1;
				i2 = 1;
				j2 = 1;
			}
		}
	}
	float x1 = (x0 - float(i1)) + 0.166666667;
	float y1 = (y0 - float(j1)) + 0.166666667;
	float z1 = (z0 - float(k1)) + 0.166666667;
	float x2 = (x0 - float(i2)) + 0.333333334;
	float y2 = (y0 - float(j2)) + 0.333333334;
	float z2 = (z0 - float(k2)) + 0.333333334;
	float x3 = (x0 - 1.0) + 0.500000001;
	float y3 = (y0 - 1.0) + 0.500000001;
	float z3 = (z0 - 1.0) + 0.500000001;
	float n = 0.0;
	float t0 = ((0.5 - (x0 * x0)) - (y0 * y0)) - (z0 * z0);
	if (t0 >= 0.0)
	{
		uint a = uint(k);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i);
		b = uint(j);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t0 * t0;
		n += (tsq * tsq) * (((gx * x0) + (gy * y0)) + (gz * z0));
	}
	float t1 = ((0.5 - (x1 * x1)) - (y1 * y1)) - (z1 * z1);
	if (t1 >= 0.0)
	{
		uint a = uint(k + k1);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + i1);
		b = uint(j + j1);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t1 * t1;
		n += (tsq * tsq) * (((gx * x1) + (gy * y1)) + (gz * z1));
	}
	float t2 = ((0.5 - (x2 * x2)) - (y2 * y2)) - (z2 * z2);
	if (t2 >= 0.0)
	{
		uint a = uint(k + k2);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + i2);
		b = uint(j + j2);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t2 * t2;
		n += (tsq * tsq) * (((gx * x2) + (gy * y2)) + (gz * z2));
	}
	float t3 = ((0.5 - (x3 * x3)) - (y3 * y3)) - (z3 * z3);
	if (t3 >= 0.0)
	{
		uint a = uint(k + 1);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + 1);
		b = uint(j + 1);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t3 * t3;
		n += (tsq * tsq) * (((gx * x3) + (gy * y3)) + (gz * z3));
	}
	return n * 68.0;
}

void mx_simplex3d_float(vec3 position, out float out_)
{
	out_ = simplex3d(position);
}

// 2D unsigned simplex noise in [0, 1], matching OSL's noise("usimplex", x, y).
// 
// Args:
// texcoord: 2D input coordinates
//
float usimplex2d(vec2 texcoord)
{
	float s = (texcoord.x + texcoord.y) * 0.366025403;
	int i = int(floor(texcoord.x + s));
	int j = int(floor(texcoord.y + s));
	float t = float(i + j) * 0.211324865;
	float x0 = texcoord.x - (float(i) - t);
	float y0 = texcoord.y - (float(j) - t);
	int i1 = 0;
	int j1 = 1;
	if (x0 > y0)
	{
		i1 = 1;
		j1 = 0;
	}
	float x1 = (x0 - float(i1)) + 0.211324865;
	float y1 = (y0 - float(j1)) + 0.211324865;
	float x2 = (x0 - 1.0) + 0.42264973;
	float y2 = (y0 - 1.0) + 0.42264973;
	float n = 0.0;
	float t0 = (0.5 - (x0 * x0)) - (y0 * y0);
	if (t0 >= 0.0)
	{
		uint a = uint(i);
		uint b = uint(j);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t0 * t0;
		n += (tsq * tsq) * ((gx * x0) + (gy * y0));
	}
	float t1 = (0.5 - (x1 * x1)) - (y1 * y1);
	if (t1 >= 0.0)
	{
		uint a = uint(i + i1);
		uint b = uint(j + j1);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t1 * t1;
		n += (tsq * tsq) * ((gx * x1) + (gy * y1));
	}
	float t2 = (0.5 - (x2 * x2)) - (y2 * y2);
	if (t2 >= 0.0)
	{
		uint a = uint(i + 1);
		uint b = uint(j + 1);
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 7u) << 1u;
		float gx = float((38024u >> shift) & 3u) - 1.0;
		float gy = float((8852u >> shift) & 3u) - 1.0;
		float tsq = t2 * t2;
		n += (tsq * tsq) * ((gx * x2) + (gy * y2));
	}
	return ((n * 64.0) + 1.0) * 0.5;
}

void mx_usimplex2d_float(vec2 texcoord, out float out_)
{
	out_ = usimplex2d(texcoord);
}

// 3D unsigned simplex noise in [0, 1], matching OSL's noise("usimplex", point).
// 
// Args:
// position: 3D input position
//
float usimplex3d(vec3 position)
{
	float s = ((position.x + position.y) + position.z) * 0.333333333;
	int i = int(floor(position.x + s));
	int j = int(floor(position.y + s));
	int k = int(floor(position.z + s));
	float t = float((i + j) + k) * 0.166666667;
	float x0 = position.x - (float(i) - t);
	float y0 = position.y - (float(j) - t);
	float z0 = position.z - (float(k) - t);
	int i1 = 0;
	int j1 = 0;
	int k1 = 0;
	int i2 = 0;
	int j2 = 0;
	int k2 = 0;
	if (x0 >= y0)
	{
		if (y0 >= z0)
		{
			i1 = 1;
			i2 = 1;
			j2 = 1;
		}
		else
		{
			if (x0 >= z0)
			{
				i1 = 1;
				i2 = 1;
				k2 = 1;
			}
			else
			{
				k1 = 1;
				i2 = 1;
				k2 = 1;
			}
		}
	}
	else
	{
		if (y0 < z0)
		{
			k1 = 1;
			j2 = 1;
			k2 = 1;
		}
		else
		{
			if (x0 < z0)
			{
				j1 = 1;
				j2 = 1;
				k2 = 1;
			}
			else
			{
				j1 = 1;
				i2 = 1;
				j2 = 1;
			}
		}
	}
	float x1 = (x0 - float(i1)) + 0.166666667;
	float y1 = (y0 - float(j1)) + 0.166666667;
	float z1 = (z0 - float(k1)) + 0.166666667;
	float x2 = (x0 - float(i2)) + 0.333333334;
	float y2 = (y0 - float(j2)) + 0.333333334;
	float z2 = (z0 - float(k2)) + 0.333333334;
	float x3 = (x0 - 1.0) + 0.500000001;
	float y3 = (y0 - 1.0) + 0.500000001;
	float z3 = (z0 - 1.0) + 0.500000001;
	float n = 0.0;
	float t0 = ((0.5 - (x0 * x0)) - (y0 * y0)) - (z0 * z0);
	if (t0 >= 0.0)
	{
		uint a = uint(k);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i);
		b = uint(j);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t0 * t0;
		n += (tsq * tsq) * (((gx * x0) + (gy * y0)) + (gz * z0));
	}
	float t1 = ((0.5 - (x1 * x1)) - (y1 * y1)) - (z1 * z1);
	if (t1 >= 0.0)
	{
		uint a = uint(k + k1);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + i1);
		b = uint(j + j1);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t1 * t1;
		n += (tsq * tsq) * (((gx * x1) + (gy * y1)) + (gz * z1));
	}
	float t2 = ((0.5 - (x2 * x2)) - (y2 * y2)) - (z2 * z2);
	if (t2 >= 0.0)
	{
		uint a = uint(k + k2);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + i2);
		b = uint(j + j2);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t2 * t2;
		n += (tsq * tsq) * (((gx * x2) + (gy * y2)) + (gz * z2));
	}
	float t3 = ((0.5 - (x3 * x3)) - (y3 * y3)) - (z3 * z3);
	if (t3 >= 0.0)
	{
		uint a = uint(k + 1);
		uint b = 0u;
		uint c = 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		a = uint(i + 1);
		b = uint(j + 1);
		c ^= 3735928559u;
		c ^= b;
		c -= (b << 14u) | (b >> 18u);
		a ^= c;
		a -= (c << 11u) | (c >> 21u);
		b ^= a;
		b -= (a << 25u) | (a >> 7u);
		c ^= b;
		c -= (b << 16u) | (b >> 16u);
		a ^= c;
		a -= (c << 4u) | (c >> 28u);
		b ^= a;
		b -= (a << 14u) | (a >> 18u);
		c ^= b;
		c -= (b << 24u) | (b >> 8u);
		uint shift = (c & 15u) << 1u;
		float gx = float((1376405062u >> shift) & 3u) - 1.0;
		float gy = float((623384857u >> shift) & 3u) - 1.0;
		float gz = float((173342890u >> shift) & 3u) - 1.0;
		float tsq = t3 * t3;
		n += (tsq * tsq) * (((gx * x3) + (gy * y3)) + (gz * z3));
	}
	return ((n * 68.0) + 1.0) * 0.5;
}

void mx_usimplex3d_float(vec3 position, out float out_)
{
	out_ = usimplex3d(position);
}


void NG_convert_float_color3(float in1, out vec3 out1)
{
    vec3 combine_out = vec3(in1,in1,in1);
    out1 = combine_out;
}


void mx_surface_unlit(float emission, vec3 emission_color, float transmission, vec3 transmission_color, float opacity, out surfaceshader result)
{
    result.color = emission * emission_color * opacity;
    result.transparency = mix(vec3(1.0), transmission * transmission_color, opacity);
}

void main()
{
    vec2 uv_out = vd.texcoord_0.xy;
    vec2 scaled_uv_out = uv_out * scaled_uv_in2;
    float noise_out = 0.0;
    mx_simplex2d_float(scaled_uv_out, noise_out);
    float noise_half_out = noise_out * noise_half_in2;
    float noise_bias_out = noise_half_out + noise_bias_in2;
    vec3 noise_color_out = vec3(0.0);
    NG_convert_float_color3(noise_bias_out, noise_color_out);
    surfaceshader unlit_out = surfaceshader(vec3(0.0),vec3(0.0));
    mx_surface_unlit(unlit_emission, noise_color_out, unlit_transmission, unlit_transmission_color, unlit_opacity, unlit_out);
    material simplex2d_out = unlit_out;
    out1 = vec4(simplex2d_out.color, 1.0);
}

