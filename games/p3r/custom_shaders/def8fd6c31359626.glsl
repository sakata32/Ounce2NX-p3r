// Replacement for UE4's FTAAStandaloneCS upsampling pass (compute shader
// e27951bf95f05da7; shader_swap in patches/30-fast-taau.ini): a fast,
// low-register Switch 1 TAAU compute shader (30 GPR, 64 warps/SM, 0 B shared
// memory, 0 barriers, 0 B local spill).
//
// Exact ABI matching e27951bf95f05da7 (8x8x1 workgroup):
//   cbuf binding 2 (bank 3, NVN CS UBO 0): cp_c3 (FTemporalAAPassCS parameters)
//     data[0].x    HistoryPreExposureCorrection
//     data[0].y    CurrentFrameWeight
//     data[0].z    bCameraCut (non-zero uint resets history)
//     data[1].xyzw ViewportUVToInputBufferUV (xy scale, zw bias; for stencil)
//     data[2].xyzw ScreenPosToHistoryBufferUV (xy scale, zw bias)
//     data[3].xyzw InputBufferSizeAndInvSize
//     data[4].xyzw InputMinMaxPixelCoord (int bits, clamps SceneColor fetches)
//     data[6].xyzw HistoryBufferUVMinMax (half-texel inset clamp)
//     data[7].xyzw OutputViewportSizeAndInvSize
//     data[8].xyzw OutputViewportRect (xy min, zw max)
//     data[9].xyz  OutputQuantizationError (float RT quantization dither)
//     data[10].xy  InputViewMin
//     data[11].xy  InputViewSize
//     data[12].xy  TemporalJitterPixels
//     data[12].z   1.0 / UpscaleFactor
//     data[12].w   UpscaleFactor (Output / Input)
//   cbuf binding 3 (bank 4, NVN CS UBO 1): cp_c4 (View uniform buffer)
//     data[122..125].xyw ClipToPrevClip rows/cols for static depth reprojection
//     data[135].z        OneOverPreExposure
//     data[144].y        StateFrameIndex (int bits, temporal dither seed)
//   ssbo binding 0 (NVN CS UBO 13): cp_s0 (bindless descriptor table)
//     data[8]      SceneColorOutput UAV handle (bits 0..19)
//     data[16]     SceneColorInput SRV handle (texelFetch)
//     data[32]     HistoryBuffer texture handle (bits 0..19)
//     data[44]     HistoryBuffer bilinear clamp sampler handle (bits 20..31)
//   samplers (bound via UBO 13 c2 records):
//     binding 0    SceneDepthTexture (reversed-Z float)
//     binding 1    EyeAdaptationTexture (1x1 float)
//     binding 2    SceneVelocityTexture (RG16UNORM encoded NDC velocity)
//     binding 3    SceneStencilTexture (bit 3 / 0x08 = ResponsiveAA)
//
// Algorithm:
//   1. Unjittered sub-pixel reconstruction & 5-tap cross AABB in reversible
//      YCoCg (Y = R + 2G + B = Luma4) directly from L1-cached input texels,
//      eliminating the stock 10x10 shared-memory tile and workgroup barrier.
//   2. 5-tap X reversed-Z depth dilation to dilate foreground silhouettes into
//      the velocity lookup (dynamic RG16UNORM decode or ClipToPrevClip).
//   3. Single-tap bilinear history fetch (point-exact when stationary) scaled
//      by HistoryPreExposureCorrection and tightly clamped in YCoCg.
//   4. Sub-pixel distance TAAU blend weight (preserving converged 720p detail),
//      smoothly increased on motion, near-zero delta convergence, and
//      ResponsiveAA stencil pixels, blended with Karis HDR luma weights and
//      dithered by OutputQuantizationError before writing alpha = 0.0.
#version 450 core
#extension GL_ARB_bindless_texture : require
#extension GL_ARB_compute_shader : enable

layout (binding = 2, std140) uniform _cp_c3
{
    vec4 data[4096];
} cp_c3;

layout (binding = 3, std140) uniform _cp_c4
{
    vec4 data[4096];
} cp_c4;

layout (binding = 0, std430) readonly buffer _cp_s0
{
    uint data[];
} cp_s0;

layout (binding = 0) uniform sampler2D cp_t_depth;
layout (binding = 1) uniform sampler2D cp_t_eye;
layout (binding = 2) uniform sampler2D cp_t_vel;
layout (binding = 3) uniform sampler2D cp_t_stencil;

layout (local_size_x = 8, local_size_y = 8, local_size_z = 1) in;

vec3 rgbToYCoCg(vec3 c)
{
    float rb = c.r + c.b;
    float g2 = c.g + c.g;
    return vec3(g2 + rb, c.r - c.b, g2 - rb);
}

void main()
{
    vec2 gidF = vec2(gl_GlobalInvocationID.xy);
    vec2 outPos = gidF + cp_c3.data[8].xy;
    if (outPos.x >= cp_c3.data[8].z || outPos.y >= cp_c3.data[8].w)
        return;

    vec2 vpUV = (gidF + 0.5) * cp_c3.data[7].zw;
    vec2 ppCo = fma(vpUV, cp_c3.data[11].xy, cp_c3.data[12].xy);
    vec2 ppCk = floor(ppCo) + 0.5;
    vec2 dKO  = ppCo - ppCk;
    vec2 inputPx = ppCk + cp_c3.data[10].xy;

    // Phase 1: 5-tap cross SceneColor in YCoCg (unjittered filter + tight AABB)
    sampler2D sceneTex = sampler2D(uvec2(cp_s0.data[16], 0u));
    ivec2 inputMin = floatBitsToInt(cp_c3.data[4].xy);
    ivec2 inputMax = floatBitsToInt(cp_c3.data[4].zw);
    ivec2 kCoord = clamp(ivec2(floor(inputPx)), inputMin, inputMax);

    int sx = 1 - 2 * int(floatBitsToUint(dKO.x) >> 31);
    int sy = 1 - 2 * int(floatBitsToUint(dKO.y) >> 31);
    float wScale = min(cp_c3.data[12].z * 0.45, 0.45);
    float wx = abs(dKO.x) * wScale;
    float wy = abs(dKO.y) * wScale;

    vec3 tap = rgbToYCoCg(texelFetch(sceneTex, kCoord, 0).rgb);
    vec3 filtered = tap * (1.0 - wx - wy);
    vec3 minC = tap;
    vec3 maxC = tap;

    tap = rgbToYCoCg(texelFetch(sceneTex, ivec2(clamp(kCoord.x + sx, inputMin.x, inputMax.x), kCoord.y), 0).rgb);
    filtered = fma(tap, vec3(wx), filtered);
    minC = min(minC, tap);
    maxC = max(maxC, tap);

    tap = rgbToYCoCg(texelFetch(sceneTex, ivec2(kCoord.x, clamp(kCoord.y + sy, inputMin.y, inputMax.y)), 0).rgb);
    filtered = fma(tap, vec3(wy), filtered);
    minC = min(minC, tap);
    maxC = max(maxC, tap);

    tap = rgbToYCoCg(texelFetch(sceneTex, ivec2(clamp(kCoord.x - sx, inputMin.x, inputMax.x), kCoord.y), 0).rgb);
    minC = min(minC, tap);
    maxC = max(maxC, tap);

    tap = rgbToYCoCg(texelFetch(sceneTex, ivec2(kCoord.x, clamp(kCoord.y - sy, inputMin.y, inputMax.y)), 0).rgb);
    minC = min(minC, tap);
    maxC = max(maxC, tap);

    // Phase 2: 5-tap X depth dilation (reversed-Z: max is closest) -> velocity
    vec2 inputUV = inputPx * cp_c3.data[3].zw;
    float closestZ = textureLod(cp_t_depth, inputUV, 0.0).x;
    vec2 bestOff = vec2(0.0);
    float d;
    d = textureLodOffset(cp_t_depth, inputUV, 0.0, ivec2(-1, -1)).x;
    if (d > closestZ) { closestZ = d; bestOff = vec2(-1.0, -1.0); }
    d = textureLodOffset(cp_t_depth, inputUV, 0.0, ivec2( 1, -1)).x;
    if (d > closestZ) { closestZ = d; bestOff = vec2( 1.0, -1.0); }
    d = textureLodOffset(cp_t_depth, inputUV, 0.0, ivec2(-1,  1)).x;
    if (d > closestZ) { closestZ = d; bestOff = vec2(-1.0,  1.0); }
    d = textureLodOffset(cp_t_depth, inputUV, 0.0, ivec2( 1,  1)).x;
    if (d > closestZ) { closestZ = d; bestOff = vec2( 1.0,  1.0); }

    vec2 rawVel = textureLod(cp_t_vel, fma(bestOff, cp_c3.data[3].zw, inputUV), 0.0).xy;
    vec2 screenPos = vec2(fma(vpUV.x, 2.0, -1.0), fma(vpUV.y, -2.0, 1.0));
    vec3 prevClip = screenPos.x * cp_c4.data[122].xyw
                  + screenPos.y * cp_c4.data[123].xyw
                  + closestZ    * cp_c4.data[124].xyw
                  +               cp_c4.data[125].xyw;
    vec2 vel = screenPos - prevClip.xy / prevClip.z;
    if (rawVel.x > 0.0)
        vel = fma(rawVel, vec2(4.00801611), vec2(-2.00397754));

    vec2 prevScreenPos = screenPos - vel;
    vec2 historyUV = clamp(fma(prevScreenPos, cp_c3.data[2].xy, cp_c3.data[2].zw),
                           cp_c3.data[6].xy, cp_c3.data[6].zw);

    // 1-tap bilinear history with PreExposure correction & tight YCoCg clamp
    vec3 hist = rgbToYCoCg(textureLod(sampler2D(uvec2(cp_s0.data[32] | cp_s0.data[44], 0u)), historyUV, 0.0).rgb * cp_c3.data[0].x);
    vec3 clampedH = clamp(hist, minC, maxC);
    if (floatBitsToInt(cp_c3.data[0].z) != 0 || max(abs(prevScreenPos.x), abs(prevScreenPos.y)) >= 1.0)
        clampedH = filtered;

    // Sub-pixel TAAU weight when static, motion boost, FP11 convergence & ResponsiveAA
    vec2 vPx = abs(vel * cp_c3.data[7].xy);
    float velPx = max(vPx.x, vPx.y);
    float up2 = cp_c3.data[12].w * cp_c3.data[12].w;
    float uC = max(fma(dot(dKO, dKO), -0.95 * up2, 1.0), 0.05);
    float baseBlend = up2 * (uC * uC) * cp_c3.data[0].y;
    float blendFactor = max(baseBlend, min(velPx * 0.0468, 0.26));
    vec3 diffH = abs(filtered - hist);
    if (max(diffH.x, max(diffH.y, diffH.z)) < hist.x * 0.01)
        blendFactor = 1.0;

    ivec2 stencilCoord = ivec2(fma(vpUV, cp_c3.data[1].xy, cp_c3.data[1].zw) * cp_c3.data[3].xy);
    if ((floatBitsToInt(texelFetch(cp_t_stencil, stencilCoord, 0).y) & 8) != 0)
        blendFactor = max(blendFactor, 0.25);

    // Karis HDR-weighted blend in YCoCg (0.25 scale folded into inverse transform)
    float exp4 = 0.25 * texelFetch(cp_t_eye, ivec2(0, 0), 0).x * cp_c4.data[135].z;
    float wCurr = blendFactor * fma(exp4, clampedH.x, 1.0);
    float wHist = (1.0 - blendFactor) * fma(exp4, filtered.x, 1.0);
    vec3 outQ   = (filtered * wCurr + clampedH * wHist) * (0.25 / (wCurr + wHist));
    float rb    = outQ.x - outQ.z;
    float co    = outQ.y + outQ.y;
    vec3 outRgb = clamp(vec3(rb + co, outQ.x + outQ.z, rb - co), vec3(0.0), vec3(65504.0));

    // Temporal 2x2 Bayer + golden-ratio OutputQuantizationError dither
    float fi = float(floatBitsToInt(cp_c4.data[144].y) & 7);
    float dither = fract(fma(fi, 0.381966, dot(outPos, vec2(0.5, 0.25))));
    outRgb = fma(outRgb, dither * cp_c3.data[9].xyz, outRgb);

    imageStore(image2D(uvec2(cp_s0.data[8] & 0xFFFFFu, 0u)), ivec2(outPos), vec4(outRgb, 0.0));
}
