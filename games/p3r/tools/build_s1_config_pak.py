#!/usr/bin/env python3
"""Apply Switch 1 UE4 INI overrides for Persona 3 Reload and optionally pack pakchunk6-Sage.pak.

Clean-room helper: contains only our Switch 1 CVar/scalability overrides and no
copyrighted base INI files or encryption keys. Supply the 4 stock INI files
unpacked from your own dump's pakchunk0-Sage.pak via upstream `repak`:
  - Engine/Config/BaseScalability.ini
  - Engine/Platforms/Sage/Config/SageEngine.ini
  - xrd777/Platforms/Sage/Config/SageDeviceProfiles.ini
  - xrd777/Platforms/Sage/Config/SageEngine.ini
"""

import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REQUIRED_FILES = [
    "Engine/Config/BaseScalability.ini",
    "Engine/Platforms/Sage/Config/SageEngine.ini",
    "xrd777/Platforms/Sage/Config/SageDeviceProfiles.ini",
    "xrd777/Platforms/Sage/Config/SageEngine.ini",
]

TEXTURE_LOD_GROUPS = [
    "+TextureLODGroups=(Group=TEXTUREGROUP_World,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WorldNormalMap,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WorldSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Character,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_CharacterNormalMap,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_CharacterSpecular,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Weapon,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WeaponNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WeaponSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Vehicle,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_VehicleNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_VehicleSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Cinematic,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Effects,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=linear,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_EffectsNotFiltered,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Skybox,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Lightmap,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Shadowmap,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=linear,NumStreamedMips=3,MipGenSettings=TMGS_SimpleAverage)",
    # Keep 2D/UI icons, portraits, and title logos crisp (never streamed or mip-downsampled).
    "+TextureLODGroups=(Group=TEXTUREGROUP_UI,MinLODSize=1,MaxLODSize=2048,LODBias=0,MinMagFilter=linear,MipFilter=point,NumStreamedMips=0,MipGenSettings=TMGS_NoMipmaps)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Pixels2D,MinLODSize=1,MaxLODSize=2048,LODBias=0,MinMagFilter=linear,MipFilter=point,NumStreamedMips=0,MipGenSettings=TMGS_NoMipmaps)",
]

# Shared Switch 1 CVar definitions (single source of truth across BaseScalability,
# SageEngine, and SageDeviceProfiles so no section contradicts another).
# Shadows: disable 6-face GS point-light cubemaps (ECVF_ReadOnly, 0 shader risk),
# use cooked 2-gather PCF (r.ShadowQuality=2 -> 59b1c350/6b5b1356, 4x fewer shadow
# texels), trim CSM to 1x768px cascade (TransitionScale=0, MinScreenRadiusForCSMDepth=0.035),
# rein in stock 8/pi spotlight shadow density (TexelsPerPixelSpotlight=1.0), keep a
# 32 MiB whole-scene shadow cache (avoiding multi-spot cache eviction) with 1 spot/point
# cache update/frame, and cap distant per-object/local-light shadow reach while keeping
# near character shadows crisp.
SHADOW_CVARS = {
    "r.ShadowQuality": "2",
    "r.LightFunctionQuality": "0",
    "r.SupportPointLightWholeSceneShadows": "0",
    "r.Shadow.CSM.MaxCascades": "1",
    "r.Shadow.MaxResolution": "512",
    "r.Shadow.MaxCSMResolution": "768",
    "r.Shadow.FadeResolution": "96",
    "r.Shadow.MinResolution": "48",
    "r.Shadow.RadiusThreshold": "0.035",
    "r.MinScreenRadiusForCSMDepth": "0.035",
    "r.Shadow.DistanceScale": "0.6",
    "r.Shadow.Preshadows": "0",
    "r.Shadow.PerObject": "1",
    "r.Shadow.PerObjectCastDistanceRadiusScale": "4.0",
    "r.Shadow.TexelsPerPixel": "0.8",
    "r.Shadow.TexelsPerPixelSpotlight": "1.0",
    "r.Shadow.TexelsPerPixelRectlight": "0.8",
    "r.Shadow.CSM.TransitionScale": "0",
    "r.Shadow.MaxSoftKernelSize": "16",
    "r.Shadow.CachedShadowsCastFromMovablePrimitives": "0",
    "r.Shadow.WholeSceneShadowCacheMb": "32",
    "r.Shadow.CachePreshadow": "0",
    "r.Shadow.MaxNumPointShadowCacheUpdatesPerFrame": "1",
    "r.Shadow.MaxNumSpotShadowCacheUpdatesPerFrame": "1",
    "r.LightMaxDrawDistanceScale": "0.75",
    "r.AllowLandscapeShadows": "0",
    "r.DistanceFieldShadowing": "0",
    "r.DistanceFieldAO": "0",
    "r.VolumetricFog": "0",
    "r.CapsuleShadows": "0",
}

# Post-process: disable full-res HZB SSAO (Atlus Switch 2 Perf default), 2x8-step
# Contact Shadows raymarch, and chromatic aberration (SceneColorFringeQuality=0 =
# sharper image + free GPU); switch AutoExposure from 64-bin Histogram CS to cooked
# Basic AutoExposure CS (MethodOverride=2), use lightweight BloomQuality=1 +
# FastBlurThreshold=0, trim LightShaft passes, and keep half-strength halo-clamped
# Tonemapper sharpening (0 extra render passes).
POSTPROCESS_CVARS = {
    "r.MotionBlurQuality": "0",
    "r.AmbientOcclusionLevels": "0",
    "r.AmbientOcclusionMaxQuality": "0",
    "r.AmbientOcclusionRadiusScale": "0.0",
    "r.ContactShadows": "0",
    "r.DepthOfFieldQuality": "1",
    "r.RenderTargetPoolMin": "0",
    "r.SceneColorFringeQuality": "0",
    "r.EyeAdaptationQuality": "2",
    "r.EyeAdaptation.MethodOverride": "2",
    "r.Upscale.Quality": "2",
    "r.Tonemapper.Quality": "5",
    "r.Tonemapper.GrainQuantization": "1",
    "r.Tonemapper.Sharpen": "0.5",
    "r.BloomQuality": "1",
    "r.FastBlurThreshold": "0",
    "r.Filter.SizeScale": "0.8",
    "r.LightShaftQuality": "1",
    "r.LightShaftBlurPasses": "2",
    "r.LightShaftDownSampleFactor": "4",
    "r.LensFlareQuality": "0",
}

# Fixed 550 MiB streaming pool leaves ~250-300 MiB for active streamed mips on top
# of ~250-300 MiB non-streaming UI/portraits, keeping UI crisp while evicting old areas.
# MipMapLODBias=0 + MaxAnisotropy=4 / VT.MaxAnisotropy=4 relieves Maxwell's 256 KB L2
# and TMU pressure while r.Tonemapper.Sharpen=0.5 preserves 720p crispness.
# FramesForFullUpdate=5 restores UE4 default (5x fewer scans vs 1); AmortizeCPUToGPUCopy=1
# + MaxNumTexturesToStreamPerFrame=12 smooths area-load texture-upload bursts.
TEXTURE_STREAMING_CVARS = {
    "r.Streaming.PoolSize": "550",
    "r.Streaming.UseFixedPoolSize": "1",
    "r.Streaming.PoolSizeForMeshes": "64",
    "r.Streaming.LimitPoolSizeToVRAM": "0",
    "r.Streaming.MipBias": "0",
    "r.MipMapLODBias": "0",
    "r.Streaming.Boost": "1.0",
    "r.Streaming.FramesForFullUpdate": "5",
    "r.Streaming.AmortizeCPUToGPUCopy": "1",
    "r.Streaming.MaxNumTexturesToStreamPerFrame": "12",
    "r.Streaming.HiddenPrimitiveScale": "0.5",
    "r.VirtualTextureReducedMemory": "1",
    "r.VT.PoolSizeScale": "0.35",
    "r.VT.PoolSizeScale.Group0": "0.35",
    "r.VT.PoolSizeScale.Group1": "0.35",
    "r.VT.PoolSizeScale.Group2": "0.35",
    "r.MaxAnisotropy": "4",
    "r.VT.MaxAnisotropy": "4",
}

# Effects: disable distortion/refraction RT (reclaims 3-7 MiB full-screen RT), halve
# separate-translucency resolution (50%, 2.25x fewer particle pixels with zero impact
# on opaque characters or 720p UI), skip 3D translucency volume blur, keep DetailMode=1
# across active scalability tiers, restore binary-default SSS quality=0 (keep HalfRes=1),
# and trim distant particles/pools.
EFFECTS_CVARS = {
    "r.TranslucencyLightingVolumeDim": "16",
    "r.TranslucencyVolumeBlur": "0",
    "r.SeparateTranslucencyScreenPercentage": "50",
    "r.DisableDistortion": "1",
    "r.RefractionQuality": "0",
    "r.SSR.Quality": "0",
    "r.SceneColorFormat": "3",
    "r.DetailMode": "1",
    "r.SSGI.Quality": "0",
    "r.VolumetricCloud": "0",
    "r.EmitterSpawnRateScale": "0.75",
    "r.ParticleLODBias": "1",
    "r.Emitter.FastPoolEnable": "1",
    "r.SSS.Quality": "0",
    "r.SSS.HalfRes": "1",
    "r.ParticleLightQuality": "1",
}

# Gentle geometry/LOD/culling reductions: trim distant props, crowds, and tiny lights
# while keeping close-up characters at LOD0 (use SkeletalMeshLODRadiusScale instead of
# global SkeletalMeshLODBias=1) and preserving default 0.03 DepthPrepass Early-Z radius.
LOD_CULL_CVARS = {
    "r.ViewDistanceScale": "0.8",
    "r.StaticMeshLODDistanceScale": "1.35",
    "r.SkeletalMeshLODRadiusScale": "0.75",
    "foliage.LODDistanceScale": "0.75",
    "r.MinScreenRadiusForLights": "0.045",
    "r.MinScreenRadiusForDepthPrepass": "0.03",
    "a.URO.Enable": "1",
}

# Under gpu_timestamps = raw, Tegra X1 PTIMER ticks at fixed 614.4 MHz (clock-invariant)
# while UE4 divides by 1e9, so FrameTimeBudget=20.0 targets 20.0 / 0.6144 = 32.55 ms
# (~29.3 ms with 10% headroom) instead of 54.2 ms at default 33.3.
# Floor at 75% (960x540 -> TAAU reconstructs crisp 1280x720; never drops to 480p), and
# match CPUBoundScreenPercentage=75 so CPU-bound frames cannot get trapped at 1280x720
# after exiting menus.
DYNAMIC_RES_CVARS = {
    "r.ScreenPercentage": "100",
    "r.DynamicRes.OperationMode": "2",
    "r.DynamicRes.FrameTimeBudget": "20.0",
    "r.DynamicRes.MaxScreenPercentage": "100",
    "r.DynamicRes.MinScreenPercentage": "75",
    "r.DynamicRes.CPUBoundScreenPercentage": "75",
    "r.DynamicRes.TargetedGPUHeadRoomPercentage": "10.0",
}

# Crisp 720p TAAU (PostProcessAAQuality=3 keeps AAM_TemporalAA with bUseFast=1;
# TemporalAA.Upsampling=1 + Algorithm=0 + HistoryScreenPercentage=100 selects
# FTAAStandaloneCS/64 (e27951bf95f05da7) at full 1280x720, paired with Ounce2NX's
# fast 30-GPR Switch 1 TAAU swap def8fd6c31359626; R11G11B10History=1 halves TAA
# history bandwidth & VRAM while keeping the exact same shader permutation and
# Maxwell formatted SUST.P store).
# NumBufferedOcclusionQueries=2 eliminates query stalls; keep DownsampledOcclusionQueries=0
# (avoids extra downsample pass + conservative overdraw) and OcclusionCullParallelPrimFetch=0
# (avoids 3-core Switch 1 TaskGraph contention).
AA_OCCLUSION_CVARS = {
    "r.DefaultFeature.AntiAliasing": "2",
    "r.PostProcessAAQuality": "3",
    "r.TemporalAA.Upsampling": "1",
    "r.TemporalAA.Algorithm": "0",
    "r.TemporalAA.HistoryScreenPercentage": "100",
    "r.TemporalAA.R11G11B10History": "1",
    "r.HZBOcclusion": "0",
    "r.NumBufferedOcclusionQueries": "2",
    "r.DownsampledOcclusionQueries": "0",
    "r.OcclusionCullParallelPrimFetch": "0",
}

# Let Ounce2NX's gpu_tiled_cache = mrt handle Maxwell G-Buffer MRT binning directly
# (nvn.TiledCaching=0), and disable NVN debug group markers (GPU overhead at default=1).
NVN_RHI_CVARS = {
    "nvn.TiledCaching": "0",
    "nvn.DebugGroups": "0",
}

# Memory / GC / async-loading stutter controls: 30s normal GC halves 159-361 ms GC
# stalls while preserving the 512 MiB / 5s low-memory OOM guard; tighter async loading
# time budgets smooth level-streaming hitches while speeding priority loads. Keep
# r.ClearSceneMethod=1 (default) to avoid sky/edge smearing without visual verification.
MEMORY_MISC_CVARS = {
    "r.ClearSceneMethod": "1",
    "fx.GPUSimulationTextureSizeX": "256",
    "fx.GPUSimulationTextureSizeY": "256",
    "r.DiscardUnusedQuality": "1",
    "r.StaticMesh.StripDistanceFieldDataDuringLoad": "1",
    "gc.TimeBetweenPurgingPendingKillObjects": "30.0",
    "gc.LowMemory.MemoryThresholdMB": "512",
    "gc.LowMemory.TimeBetweenPurgingPendingKillObjects": "5.0",
    "gc.FlushStreamingOnGC": "1",
    "s.AsyncLoadingTimeLimit": "3.0",
    "s.LevelStreamingActorsUpdateTimeLimit": "2.0",
    "s.PriorityAsyncLoadingExtraTime": "20.0",
}


def read_crlf(path: str) -> str:
    return open(path, "rb").read().decode("utf-8").replace("\r\n", "\n")


def write_crlf(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    out = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    assert out.replace(b"\r\n", b"").find(b"\n") == -1
    with open(path, "wb") as f:
        f.write(out)


def edit_ini_sections(text: str, section_edits: dict) -> str:
    """Update existing keys or append missing keys in named INI sections (once per section name)."""
    lines = text.split("\n")
    out = []
    cur_sec = None
    seen = set()
    flushed = set()

    def flush_missing():
        if cur_sec in section_edits and cur_sec not in flushed:
            missing = [f"{k}={v}" for k, v in section_edits[cur_sec].items() if k not in seen]
            if missing:
                tail = []
                while out and out[-1] == "":
                    tail.append(out.pop())
                out.extend(missing)
                out.extend(reversed(tail))
            flushed.add(cur_sec)

    for line in lines:
        m = re.match(r"^\[([^\]]+)\]\s*$", line)
        if m:
            flush_missing()
            cur_sec = m.group(1)
            seen = set()
            out.append(line)
            continue
        if cur_sec in section_edits and "=" in line and not line.lstrip().startswith(";"):
            k = line.split("=", 1)[0].strip()
            if k in section_edits[cur_sec]:
                if k not in seen:
                    out.append(f"{k}={section_edits[cur_sec][k]}")
                    seen.add(k)
                continue
        out.append(line)
    flush_missing()
    return "\n".join(out)


def merge_cvars(*dicts: dict) -> dict:
    """Merge disjoint CVar dicts, failing immediately if any key is duplicated."""
    out = {}
    for d in dicts:
        for k, v in d.items():
            assert k not in out, f"Duplicate CVar key in Switch 1 config: {k}"
            out[k] = v
    return out


def patch_base_scalability(text: str) -> str:
    edits = {}
    for tier in ("0", "1", "2", "3", "Cine"):
        if tier != "0":
            edits[f"AntiAliasingQuality@{tier}"] = {
                "r.PostProcessAAQuality": AA_OCCLUSION_CVARS["r.PostProcessAAQuality"],
                "r.TemporalAA.Upsampling": AA_OCCLUSION_CVARS["r.TemporalAA.Upsampling"],
                "r.TemporalAA.Algorithm": AA_OCCLUSION_CVARS["r.TemporalAA.Algorithm"],
                "r.TemporalAA.HistoryScreenPercentage": AA_OCCLUSION_CVARS[
                    "r.TemporalAA.HistoryScreenPercentage"
                ],
                "r.TemporalAA.R11G11B10History": AA_OCCLUSION_CVARS[
                    "r.TemporalAA.R11G11B10History"
                ],
            }
        # Keep close-up characters at LOD0 across all tiers (never SkeletalMeshLODBias=1).
        edits[f"ViewDistanceQuality@{tier}"] = {
            "r.SkeletalMeshLODBias": "0",
            "r.ViewDistanceScale": LOD_CULL_CVARS["r.ViewDistanceScale"],
            "r.StaticMeshLODDistanceScale": LOD_CULL_CVARS["r.StaticMeshLODDistanceScale"],
            "r.SkeletalMeshLODRadiusScale": LOD_CULL_CVARS["r.SkeletalMeshLODRadiusScale"],
            "r.MinScreenRadiusForLights": LOD_CULL_CVARS["r.MinScreenRadiusForLights"],
            "r.MinScreenRadiusForDepthPrepass": LOD_CULL_CVARS["r.MinScreenRadiusForDepthPrepass"],
            "a.URO.Enable": LOD_CULL_CVARS["a.URO.Enable"],
        }
        edits[f"ShadowQuality@{tier}"] = dict(SHADOW_CVARS)
        edits[f"PostProcessQuality@{tier}"] = dict(POSTPROCESS_CVARS)
        edits[f"TextureQuality@{tier}"] = dict(TEXTURE_STREAMING_CVARS)

        eq = dict(EFFECTS_CVARS)
        if tier == "1":
            eq["r.MaterialQualityLevel"] = "1 ; High quality"
        edits[f"EffectsQuality@{tier}"] = eq
        edits[f"FoliageQuality@{tier}"] = {
            "foliage.LODDistanceScale": LOD_CULL_CVARS["foliage.LODDistanceScale"],
        }
    return edit_ini_sections(text, edits)


def patch_engine_sage_engine(text: str) -> str:
    return edit_ini_sections(
        text,
        {
            "SystemSettings": {
                "r.setres": "1280x720",
                "r.Streaming.MaxTempMemoryAllowed": "32",
            }
        },
    )


def patch_game_sage_engine(text: str) -> str:
    system_settings = merge_cvars(
        {
            "r.setres": "1280x720",
            "r.Streaming.MaxTempMemoryAllowed": "32",
            "r.DefaultFeature.AutoExposure": "True",
        },
        DYNAMIC_RES_CVARS,
        TEXTURE_STREAMING_CVARS,
        AA_OCCLUSION_CVARS,
        POSTPROCESS_CVARS,
        SHADOW_CVARS,
        EFFECTS_CVARS,
        LOD_CULL_CVARS,
        NVN_RHI_CVARS,
        MEMORY_MISC_CVARS,
    )
    console_vars = merge_cvars(
        {"r.DefaultFeature.AutoExposure": "1"},
        DYNAMIC_RES_CVARS,
        TEXTURE_STREAMING_CVARS,
        AA_OCCLUSION_CVARS,
        POSTPROCESS_CVARS,
        SHADOW_CVARS,
        EFFECTS_CVARS,
        LOD_CULL_CVARS,
        NVN_RHI_CVARS,
        MEMORY_MISC_CVARS,
    )
    text = edit_ini_sections(
        text,
        {
            "SystemSettings": system_settings,
            "ConsoleVariables": console_vars,
        },
    )
    append_block = """
[/Script/Engine.RendererSettings]
r.Streaming.PoolSize=550
r.Streaming.FramesForFullUpdate=5
r.VirtualTextureReducedMemory=1
r.DefaultFeature.AntiAliasing=2
r.DefaultFeature.AutoExposure=True
r.UsePreExposure=True
r.EyeAdaptationQuality=2
r.EyeAdaptation.MethodOverride=2
r.SupportPointLightWholeSceneShadows=0
r.DefaultFeature.MotionBlur=False
r.DiscardUnusedQuality=1
fx.GPUSimulationTextureSizeX=256
fx.GPUSimulationTextureSizeY=256
r.StaticMesh.StripDistanceFieldDataDuringLoad=1

[/Script/Engine.StreamingSettings]
r.Streaming.PoolSize=550
s.AsyncLoadingTimeLimit=3.0
s.LevelStreamingActorsUpdateTimeLimit=2.0
s.PriorityAsyncLoadingExtraTime=20.0

[/Script/Engine.GarbageCollectionSettings]
gc.TimeBetweenPurgingPendingKillObjects=30.0
gc.LowMemory.MemoryThresholdMB=512
gc.LowMemory.TimeBetweenPurgingPendingKillObjects=5.0
gc.FlushStreamingOnGC=1

[SlateRenderer]
GrayscaleFontAtlasSize=1024
"""
    return text.rstrip("\n") + "\n\n" + append_block.lstrip("\n")


def patch_device_profiles(text: str) -> str:
    # sg.PostProcessQuality=1 pulls PostProcessQuality@1's lightweight DoF settings
    # (RingCount=3, no bokeh scatter); sg.AntiAliasingQuality=2 matches r.PostProcessAAQuality=3;
    # sg.ViewDistanceQuality=2 aligns with r.ViewDistanceScale=0.8 and r.SkeletalMeshLODBias=0;
    # sg.FoliageQuality=1 pulls FoliageQuality@1's 0.4 foliage/grass density alongside LODDistanceScale=0.75.
    dp_cvars = merge_cvars(
        {
            "sg.ViewDistanceQuality": "2",
            "sg.TextureQuality": "1",
            "sg.ShadowQuality": "1",
            "sg.PostProcessQuality": "1",
            "sg.EffectsQuality": "1",
            "sg.FoliageQuality": "1",
            "sg.AntiAliasingQuality": "2",
            "r.Streaming.MaxTempMemoryAllowed": "32",
            "r.DefaultFeature.AutoExposure": "1",
        },
        TEXTURE_STREAMING_CVARS,
        DYNAMIC_RES_CVARS,
        AA_OCCLUSION_CVARS,
        SHADOW_CVARS,
        POSTPROCESS_CVARS,
        EFFECTS_CVARS,
        LOD_CULL_CVARS,
        NVN_RHI_CVARS,
        MEMORY_MISC_CVARS,
    )
    sage_cvars = [f"+CVars={k}={v}" for k, v in dp_cvars.items()]
    # Replace the [Sage DeviceProfile] section cleanly and insert [/Script/Engine.TextureLODSettings] before it.
    lod_section = "[/Script/Engine.TextureLODSettings]\n" + "\n".join(TEXTURE_LOD_GROUPS) + "\n\n"
    sage_section = "[Sage DeviceProfile]\nDeviceType=Sage\n" + "\n".join(sage_cvars) + "\n" + "\n".join(TEXTURE_LOD_GROUPS) + "\n\n"
    pat = re.compile(r"\[Sage DeviceProfile\].*?(?=\[SageConsole DeviceProfile\])", re.S)
    assert pat.search(text), "Could not locate [Sage DeviceProfile] section in SageDeviceProfiles.ini"
    text = pat.sub(lod_section + sage_section, text, count=1)
    text = re.sub(
        r"\+CVars=r\.TranslucencyLightingVolumeDim=\d+",
        f"+CVars=r.TranslucencyLightingVolumeDim={EFFECTS_CVARS['r.TranslucencyLightingVolumeDim']}",
        text,
    )
    return text


def verify_patched_inis(out_dir: str) -> None:
    """Verify strict CRLF, zero duplicate keys per section, and zero CVar conflicts across all 4 INIs."""
    expected = merge_cvars(
        {
            "r.setres": "1280x720",
            "r.Streaming.MaxTempMemoryAllowed": "32",
            "r.SkeletalMeshLODBias": "0",
            "sg.FoliageQuality": "1",
        },
        DYNAMIC_RES_CVARS,
        TEXTURE_STREAMING_CVARS,
        AA_OCCLUSION_CVARS,
        POSTPROCESS_CVARS,
        SHADOW_CVARS,
        EFFECTS_CVARS,
        LOD_CULL_CVARS,
        NVN_RHI_CVARS,
        MEMORY_MISC_CVARS,
    )
    bool_equiv = {
        "r.DefaultFeature.AutoExposure": {"1", "True"},
    }
    global_vals: dict[str, tuple[str, str]] = {}

    for rel in REQUIRED_FILES:
        path = os.path.join(out_dir, rel)
        raw = open(path, "rb").read()
        assert raw.replace(b"\r\n", b"").find(b"\n") == -1, f"Non-CRLF line ending in {rel}"
        text = raw.decode("utf-8").replace("\r\n", "\n")

        cur_sec = None
        seen_in_sec: dict[str, set[str]] = {}
        for lineno, line in enumerate(text.split("\n"), 1):
            s = line.strip()
            if not s or s.startswith(";"):
                continue
            m = re.match(r"^\[([^\]]+)\]$", s)
            if m:
                cur_sec = m.group(1)
                seen_in_sec.setdefault(cur_sec, set())
                continue
            if "=" not in s or cur_sec is None:
                continue
            k, v = (x.strip() for x in s.split("=", 1))
            if k == "+CVars":
                assert "=" in v, f"Malformed +CVars in {rel}:{lineno}: {s}"
                ck, cv = (x.strip() for x in v.split("=", 1))
                key_id = f"+CVars:{ck}"
                cvar_k, cvar_v = ck, cv
            elif k.startswith(("+", "!", "-")):
                continue
            else:
                key_id = k
                cvar_k, cvar_v = k, v.split(";", 1)[0].strip()

            assert key_id not in seen_in_sec[cur_sec], (
                f"Duplicate key {key_id} in {rel} [{cur_sec}] (line {lineno})"
            )
            seen_in_sec[cur_sec].add(key_id)

            # Skip AntiAliasingQuality@0 (stock off-tier intentionally untouched)
            if rel == "Engine/Config/BaseScalability.ini" and cur_sec == "AntiAliasingQuality@0":
                continue

            if cvar_k in expected:
                assert cvar_v == expected[cvar_k], (
                    f"CVar mismatch for {cvar_k} in {rel} [{cur_sec}] line {lineno}: "
                    f"got {cvar_v!r}, expected {expected[cvar_k]!r}"
                )
            elif cvar_k in bool_equiv:
                assert cvar_v in bool_equiv[cvar_k], (
                    f"Unexpected value for {cvar_k} in {rel} [{cur_sec}]: {cvar_v!r}"
                )

            # Cross-check shared CVars across Engine/DeviceProfile/active scalability sections
            if cvar_k in expected:
                prev = global_vals.get(cvar_k)
                if prev is not None:
                    assert prev[0] == cvar_v, (
                        f"Conflicting values for {cvar_k}: {prev[0]!r} ({prev[1]}) vs {cvar_v!r} ({rel} [{cur_sec}])"
                    )
                else:
                    global_vals[cvar_k] = (cvar_v, f"{rel} [{cur_sec}]")

    missing = sorted(k for k in expected if k not in global_vals)
    assert not missing, f"Expected Switch 1 CVars missing from output INIs: {missing}"


def aes_ecb_encrypt(data: bytes, key_hex: str) -> bytes:
    assert len(data) % 16 == 0
    p = subprocess.run(
        ["openssl", "enc", "-aes-256-ecb", "-e", "-nopad", "-K", key_hex],
        input=data,
        capture_output=True,
        check=True,
    )
    return p.stdout


def pad16(b: bytes) -> bytes:
    rem = len(b) % 16
    return b if rem == 0 else b + b"\x00" * (16 - rem)


def encrypt_v11_pak_index(raw: bytes, key_hex: str) -> bytes:
    """Encrypt a newly packed V11 pak index with padded plaintext SHA-1 (matches UE4.27 FEncryptedPakIndex)."""
    footer_off = len(raw) - 221
    footer = bytearray(raw[footer_off:])
    magic, ver, idx_off, idx_sz = struct.unpack_from("<IIQQ", footer, 17)
    assert magic == 0x5A6F12E1 and ver == 11 and footer[16] == 0

    data_part = raw[:idx_off]
    prim = bytearray(raw[idx_off : idx_off + idx_sz])

    pos = 0
    (slen,) = struct.unpack_from("<i", prim, pos)
    pos += 4 + slen + 12
    (has_phi,) = struct.unpack_from("<I", prim, pos)
    pos += 4
    assert has_phi == 1
    phi_field_pos = pos
    phi_off, phi_sz = struct.unpack_from("<QQ", prim, pos)
    pos += 16
    phi_hash_pos = pos
    pos += 20
    (has_fdi,) = struct.unpack_from("<I", prim, pos)
    pos += 4
    assert has_fdi == 1
    fdi_field_pos = pos
    fdi_off, fdi_sz = struct.unpack_from("<QQ", prim, pos)
    pos += 16
    fdi_hash_pos = pos

    phi_pad = pad16(raw[phi_off : phi_off + phi_sz])
    fdi_pad = pad16(raw[fdi_off : fdi_off + fdi_sz])
    phi_sha1 = hashlib.sha1(phi_pad).digest()
    fdi_sha1 = hashlib.sha1(fdi_pad).digest()
    phi_enc = aes_ecb_encrypt(phi_pad, key_hex)
    fdi_enc = aes_ecb_encrypt(fdi_pad, key_hex)

    prim_pad_len = len(pad16(bytes(prim)))
    new_phi_off = idx_off + prim_pad_len
    new_fdi_off = new_phi_off + len(phi_enc)
    struct.pack_into("<QQ", prim, phi_field_pos, new_phi_off, len(phi_enc))
    prim[phi_hash_pos : phi_hash_pos + 20] = phi_sha1
    struct.pack_into("<QQ", prim, fdi_field_pos, new_fdi_off, len(fdi_enc))
    prim[fdi_hash_pos : fdi_hash_pos + 20] = fdi_sha1

    prim_pad = pad16(bytes(prim))
    prim_sha1 = hashlib.sha1(prim_pad).digest()
    prim_enc = aes_ecb_encrypt(prim_pad, key_hex)

    footer[16] = 1
    struct.pack_into("<QQ", footer, 17 + 8, idx_off, len(prim_enc))
    footer[17 + 24 : 17 + 44] = prim_sha1
    return data_part + prim_enc + phi_enc + fdi_enc + bytes(footer)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-inis", required=True, help="Directory with the 4 stock INIs unpacked from pakchunk0-Sage.pak")
    ap.add_argument("--out-dir", required=True, help="Output directory for patched Switch 1 INIs")
    ap.add_argument("--out-pak", help="Optional output path for encrypted V11 pakchunk6-Sage.pak")
    ap.add_argument("--repak", default="repak", help="Path to upstream repak binary (when using --out-pak)")
    ap.add_argument("--aes-key", help="64-hex-char AES-256 key (without 0x) to encrypt the new override pak index")
    ap.add_argument("--path-hash-seed", default=str(0xAAD3809E), help="V11 path hash seed (decimal)")
    args = ap.parse_args()

    for rel in REQUIRED_FILES:
        src = os.path.join(args.base_inis, rel)
        if not os.path.isfile(src):
            sys.exit(f"Missing required stock INI: {src}")

    if os.path.exists(args.out_dir):
        shutil.rmtree(args.out_dir)

    patchers = {
        "Engine/Config/BaseScalability.ini": patch_base_scalability,
        "Engine/Platforms/Sage/Config/SageEngine.ini": patch_engine_sage_engine,
        "xrd777/Platforms/Sage/Config/SageDeviceProfiles.ini": patch_device_profiles,
        "xrd777/Platforms/Sage/Config/SageEngine.ini": patch_game_sage_engine,
    }
    for rel, fn in patchers.items():
        patched = fn(read_crlf(os.path.join(args.base_inis, rel)))
        write_crlf(os.path.join(args.out_dir, rel), patched)
    verify_patched_inis(args.out_dir)
    print(f"Wrote & verified 4 Switch 1 INIs to {args.out_dir}")

    if args.out_pak:
        if not args.aes_key:
            sys.exit("--aes-key is required with --out-pak (P3R requires an encrypted V11 pak index)")
        key_hex = args.aes_key.removeprefix("0x").removeprefix("0X").upper()
        if len(key_hex) != 64 or any(c not in "0123456789ABCDEF" for c in key_hex):
            sys.exit("--aes-key must be 64 hexadecimal characters")

        tmp = tempfile.mkdtemp(prefix="p3r_pak6_")
        try:
            raw_pak = os.path.join(tmp, "raw.pak")
            subprocess.run(
                [args.repak, "pack", "--version", "V11", "--path-hash-seed", str(args.path_hash_seed), args.out_dir, raw_pak],
                check=True,
            )
            enc = encrypt_v11_pak_index(open(raw_pak, "rb").read(), key_hex)
            os.makedirs(os.path.dirname(os.path.abspath(args.out_pak)), exist_ok=True)
            with open(args.out_pak, "wb") as f:
                f.write(enc)
            # Round-trip unpack verification via repak
            verify_dir = os.path.join(tmp, "verify")
            subprocess.run([args.repak, "-a", key_hex, "unpack", "-o", verify_dir, args.out_pak], check=True)
            for rel in REQUIRED_FILES:
                assert open(os.path.join(args.out_dir, rel), "rb").read() == open(os.path.join(verify_dir, rel), "rb").read()
            print(f"Packed & verified {args.out_pak} ({len(enc)} bytes, sha256={hashlib.sha256(enc).hexdigest()})")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
