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
    "+TextureLODGroups=(Group=TEXTUREGROUP_World,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WorldNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WorldSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Character,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_CharacterNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_CharacterSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Weapon,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WeaponNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_WeaponSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Vehicle,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_VehicleNormalMap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_VehicleSpecular,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Cinematic,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Effects,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=linear,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_EffectsNotFiltered,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Skybox,MinLODSize=1,MaxLODSize=1024,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Lightmap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Shadowmap,MinLODSize=1,MaxLODSize=512,LODBias=0,MinMagFilter=aniso,MipFilter=point,NumStreamedMips=3,MipGenSettings=TMGS_SimpleAverage)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_UI,MinLODSize=1,MaxLODSize=2048,LODBias=0,MinMagFilter=linear,MipFilter=point,NumStreamedMips=0,MipGenSettings=TMGS_NoMipmaps)",
    "+TextureLODGroups=(Group=TEXTUREGROUP_Pixels2D,MinLODSize=1,MaxLODSize=2048,LODBias=0,MinMagFilter=linear,MipFilter=point,NumStreamedMips=0,MipGenSettings=TMGS_NoMipmaps)",
]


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


def patch_base_scalability(text: str) -> str:
    edits = {}
    for tier in ("0", "1", "2", "3", "Cine"):
        edits[f"ShadowQuality@{tier}"] = {
            "r.Shadow.CSM.MaxCascades": "1",
            "r.Shadow.MaxResolution": "512",
            "r.Shadow.MaxCSMResolution": "1024",
            "r.DistanceFieldShadowing": "0",
            "r.DistanceFieldAO": "0",
            "r.VolumetricFog": "0",
            "r.CapsuleShadows": "0",
            "r.Shadow.WholeSceneShadowCacheMb": "16",
            "r.Shadow.CachePreshadow": "0",
            "r.Shadow.MaxNumPointShadowCacheUpdatesPerFrame": "2",
        }
        edits[f"PostProcessQuality@{tier}"] = {
            "r.MotionBlurQuality": "0",
            "r.AmbientOcclusionLevels": "0",
            "r.DepthOfFieldQuality": "0",
            "r.RenderTargetPoolMin": "0",
            "r.EyeAdaptationQuality": "0",
        }
        tq = {
            "r.Streaming.MipBias": "0",
            "r.Streaming.Boost": "1.5",
            "r.Streaming.LimitPoolSizeToVRAM": "0",
            "r.Streaming.PoolSize": "1000",
            "r.Streaming.UseFixedPoolSize": "0",
            "r.Streaming.PoolSizeForMeshes": "64",
            "r.VT.PoolSizeScale": "0.5",
        }
        if tier == "0":
            tq["r.Streaming.AmortizeCPUToGPUCopy"] = "0"
            tq["r.Streaming.MaxNumTexturesToStreamPerFrame"] = "0"
            tq["r.MaxAnisotropy"] = "2"
        edits[f"TextureQuality@{tier}"] = tq

        eq = {
            "r.TranslucencyLightingVolumeDim": "32",
            "r.SSR.Quality": "0",
            "r.SceneColorFormat": "3",
            "r.SSGI.Quality": "0",
            "r.VolumetricCloud": "0",
        }
        if tier == "1":
            eq["r.DetailMode"] = "2"
            eq["r.MaterialQualityLevel"] = "1 ; High quality"
        edits[f"EffectsQuality@{tier}"] = eq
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
    text = edit_ini_sections(
        text,
        {
            "SystemSettings": {
                "r.setres": "1280x720",
                "r.Streaming.MaxTempMemoryAllowed": "32",
            },
            "ConsoleVariables": {
                "fx.GPUSimulationTextureSizeX": "256",
                "fx.GPUSimulationTextureSizeY": "256",
                "r.DiscardUnusedQuality": "1",
                "r.StaticMesh.StripDistanceFieldDataDuringLoad": "1",
                "r.VolumetricCloud": "0",
                "r.VT.PoolSizeScale": "0.5",
                "r.Shadow.CSM.MaxCascades": "1",
                "r.Shadow.MaxResolution": "512",
                "r.Shadow.MaxCSMResolution": "1024",
                "r.Shadow.WholeSceneShadowCacheMb": "16",
                "r.Shadow.CachePreshadow": "0",
                "r.Shadow.MaxNumPointShadowCacheUpdatesPerFrame": "2",
                "r.RenderTargetPoolMin": "0",
            },
        },
    )
    append_block = """
[/Script/Engine.RendererSettings]
r.Streaming.PoolSize=1000
r.DefaultFeature.AntiAliasing=1
r.DefaultFeature.AutoExposure=False
r.UsePreExposure=True
r.EyeAdaptationQuality=0
r.DefaultFeature.MotionBlur=False
r.AllowOcclusionQueries=False
r.DiscardUnusedQuality=1
fx.GPUSimulationTextureSizeX=256
fx.GPUSimulationTextureSizeY=256
r.StaticMesh.StripDistanceFieldDataDuringLoad=1

[/Script/Engine.StreamingSettings]
r.Streaming.PoolSize=1000

[/Script/Engine.GarbageCollectionSettings]
gc.TimeBetweenPurgingPendingKillObjects=15.000000
gc.LowMemory.MemoryThresholdMB=512
gc.LowMemory.TimeBetweenPurgingPendingKillObjects=5.0
gc.FlushStreamingOnGC=1

[SlateRenderer]
GrayscaleFontAtlasSize=1024

[SystemSettings]
r.setres=1280x720
r.ScreenPercentage=100
r.DynamicRes.OperationMode=2
r.DynamicRes.MaxScreenPercentage=100
r.DynamicRes.MinScreenPercentage=75
r.DynamicRes.TargetedGPUHeadRoomPercentage=10.0
r.Streaming.PoolSize=1000
r.Streaming.UseFixedPoolSize=0
r.Streaming.PoolSizeForMeshes=64
r.Streaming.LimitPoolSizeToVRAM=0
r.Streaming.MipBias=0
r.Streaming.Boost=1.5
r.Streaming.FramesForFullUpdate=1
r.Streaming.MaxTempMemoryAllowed=32
r.MipMapLODBias=0
r.RenderTargetPoolMin=0
r.SceneColorFormat=3
r.DefaultFeature.AntiAliasing=1
r.PostProcessAAQuality=2
r.DefaultFeature.AutoExposure=False
r.EyeAdaptationQuality=0
r.MotionBlurQuality=0
r.HZBOcclusion=0
r.AllowOcclusionQueries=0
r.AmbientOcclusionLevels=0
r.SSR.Quality=0
r.CapsuleShadows=0
r.VolumetricFog=0
r.VolumetricCloud=0
r.Shadow.CSM.MaxCascades=1
r.Shadow.MaxResolution=512
r.Shadow.MaxCSMResolution=1024
r.Shadow.WholeSceneShadowCacheMb=16
r.Shadow.CachePreshadow=0
r.Shadow.MaxNumPointShadowCacheUpdatesPerFrame=2
r.TranslucencyLightingVolumeDim=32
r.VT.PoolSizeScale=0.5
gc.LowMemory.MemoryThresholdMB=512
gc.LowMemory.TimeBetweenPurgingPendingKillObjects=5.0
gc.FlushStreamingOnGC=1
"""
    return text.rstrip("\n") + "\n\n" + append_block.lstrip("\n")


def patch_device_profiles(text: str) -> str:
    sage_cvars = [
        "+CVars=sg.TextureQuality=1",
        "+CVars=r.Streaming.PoolSize=1000",
        "+CVars=r.Streaming.UseFixedPoolSize=0",
        "+CVars=r.Streaming.PoolSizeForMeshes=64",
        "+CVars=r.Streaming.LimitPoolSizeToVRAM=0",
        "+CVars=r.Streaming.MipBias=0",
        "+CVars=r.Streaming.Boost=1.5",
        "+CVars=r.Streaming.FramesForFullUpdate=1",
        "+CVars=r.Streaming.MaxTempMemoryAllowed=32",
        "+CVars=r.MipMapLODBias=0",
        "+CVars=r.RenderTargetPoolMin=0",
        "+CVars=r.SceneColorFormat=3",
        "+CVars=r.DefaultFeature.AntiAliasing=1",
        "+CVars=r.PostProcessAAQuality=2",
        "+CVars=r.DefaultFeature.AutoExposure=0",
        "+CVars=r.EyeAdaptationQuality=0",
        "+CVars=r.MotionBlurQuality=0",
        "+CVars=r.HZBOcclusion=0",
        "+CVars=r.AllowOcclusionQueries=0",
        "+CVars=r.CapsuleShadows=0",
        "+CVars=r.VolumetricFog=0",
        "+CVars=r.VolumetricCloud=0",
        "+CVars=r.DynamicRes.OperationMode=2",
        "+CVars=r.DynamicRes.TargetedGPUHeadRoomPercentage=10.0",
        "+CVars=r.DynamicRes.MinScreenPercentage=75",
        "+CVars=r.DynamicRes.MaxScreenPercentage=100",
        "+CVars=r.ScreenPercentage=100",
        "+CVars=r.TemporalAA.Upsampling=0",
        "+CVars=sg.ShadowQuality=1",
        "+CVars=r.ShadowQuality=3",
        "+CVars=r.Shadow.CSM.MaxCascades=1",
        "+CVars=r.Shadow.MaxResolution=512",
        "+CVars=r.Shadow.MaxCSMResolution=1024",
        "+CVars=r.Shadow.RadiusThreshold=0.01",
        "+CVars=r.Shadow.DistanceScale=0.7",
        "+CVars=r.Shadow.WholeSceneShadowCacheMb=16",
        "+CVars=r.Shadow.CachePreshadow=0",
        "+CVars=r.Shadow.MaxNumPointShadowCacheUpdatesPerFrame=2",
        "+CVars=sg.PostProcessQuality=0",
        "+CVars=r.AmbientOcclusionLevels=0",
        "+CVars=r.AmbientOcclusionRadiusScale=1",
        "+CVars=r.DepthOfFieldQuality=0",
        "+CVars=sg.EffectsQuality=1",
        "+CVars=r.RefractionQuality=1",
        "+CVars=r.SSR.Quality=0",
        "+CVars=r.LensFlareQuality=0",
        "+CVars=fx.GPUSimulationTextureSizeX=256",
        "+CVars=fx.GPUSimulationTextureSizeY=256",
        "+CVars=r.DiscardUnusedQuality=1",
        "+CVars=r.StaticMesh.StripDistanceFieldDataDuringLoad=1",
        "+CVars=r.VT.PoolSizeScale=0.5",
        "+CVars=gc.LowMemory.MemoryThresholdMB=512",
        "+CVars=gc.LowMemory.TimeBetweenPurgingPendingKillObjects=5.0",
        "+CVars=gc.FlushStreamingOnGC=1",
        "+CVars=sg.AntiAliasingQuality=1",
    ]
    # Replace the [Sage DeviceProfile] section cleanly and insert [/Script/Engine.TextureLODSettings] before it.
    lod_section = "[/Script/Engine.TextureLODSettings]\n" + "\n".join(TEXTURE_LOD_GROUPS) + "\n\n"
    sage_section = "[Sage DeviceProfile]\nDeviceType=Sage\n" + "\n".join(sage_cvars) + "\n" + "\n".join(TEXTURE_LOD_GROUPS) + "\n\n"
    pat = re.compile(r"\[Sage DeviceProfile\].*?(?=\[SageConsole DeviceProfile\])", re.S)
    assert pat.search(text), "Could not locate [Sage DeviceProfile] section in SageDeviceProfiles.ini"
    text = pat.sub(lod_section + sage_section, text, count=1)
    text = text.replace("+CVars=r.TranslucencyLightingVolumeDim=64", "+CVars=r.TranslucencyLightingVolumeDim=32")
    return text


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
    print(f"Wrote 4 Switch 1 INIs to {args.out_dir}")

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
