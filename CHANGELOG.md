# Changes

What each release fixes, adds, improves or removes. The release workflow puts
a version's list into its release notes (`scripts/release-notes.sh`).

## 0.1.6-p3r.4

Major **Switch 1 GPU performance, turbo Maxwell shader compiler, MRT hardware tiled caching, faster boot, and stability update** for **Persona 3 Reload** ([`sakata32/Ounce2NX-p3r`](https://github.com/sakata32/Ounce2NX-p3r)), combining **113 clean-room Switch 1 custom shader replacements** (54 bit-exact skeletal skinning & crowd vertex shaders + 58 optimized fragment shaders + 30-GPR 720p TAAU compute shader), a **turbocharged Maxwell GM20B `o2n-uam` compiler backend (`--batch`)**, **MRT-only hardware tiled caching (`gpu_tiled_cache = mrt`)**, **binary-verified UE4.27 shadow/TAA/bloom/LOD/stutter config tuning**, **SageNVN GPU hang protection**, and **upstream runtime throughput, stability & boot-speed PRs**.

> **Upgrade note:** Rebuild **`Persona 3 Reload.nsp`**, **`game.ini`**, **`pakchunk6-Sage.pak`**, and a **full `shaders.pack`** (removing any older `shaders.fix.pack` on your SD card) so all ~32,359 shaders pick up the new Maxwell compiler passes and all 113 custom swaps. The new persistent `--batch` compiler makes full PC rebuilds significantly faster!

### Easy Start (Beginners — Recommended for Persona 3 Reload)

1. Download **`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`** from the Assets below and extract it.
2. Double-click **`Start-P3R-Wizard.sh`** (Linux / SteamOS) or **`Start-P3R-Wizard-Windows-WSL.bat`** (Windows with WSL2).
3. Follow the 4 visual steps in your browser — the wizard compiles the full turbo `shaders.pack` (all ~32,246 base shaders + all 113 custom Switch 1 swaps using `--batch`), rebuilds `pakchunk6-Sage.pak` + `game.ini` + `Persona 3 Reload.nsp` + Build-ID-matched EdiZon cheats, and prepares a FAT32-ready `SD_CARD_READY` folder.

### Recommended Overclock (`sys-clk` — Overclocking Required)

- **Handheld (on battery):** CPU `1224 MHz`, GPU `614 MHz` *(Mariko / OLED / Lite; older V1 Erista: `460 MHz` on battery or `614 MHz` while charging)*, MEM `1600 MHz`.
- **Charging / Docked:** CPU `1581 MHz`, GPU `614 MHz` *(locked 30 FPS)* or `768 MHz` *(keeps dynamic resolution pinned near native 720p)*, MEM `1600 MHz`.

### Fixed

- **Town Map TAAU DynamicRes UV clipping (`games/p3r/patches/41-post.ini`, `games/p3r/prepare_shaders.py`)**: fixes `MM_EN_P_FLD_GaussianBlur` (`33ee9bcf486c6486 -> 71579f56cd11a37c`) computing radial-blur center/step UVs from pre-upsampling `fp_c4.data[130]/[132]` instead of the post-TAAU viewport `fp_c3.data[0..1]`, preventing top-left Town Map clipping whenever DynamicRes scales below 100% (`75–99%`) while keeping the bounded `<= 7x7` spike guard.
- **Deferred lighting `contact:off` shadow-mask read (`games/p3r/prepare_shaders.py`)**: fixes an off-by-4 slice after the merged projected shadow-mask fetch in `39b62a40972f6449 -> e8791a599b287c44` (`51 GPR / 36 warps`).
- **DynamicRes CPU-bound menu-exit lockup (`games/p3r/tools/build_s1_config_pak.py`)**: sets `r.DynamicRes.CPUBoundScreenPercentage=75` so exiting a `1280x720` menu into a CPU-heavy scene (`GT > 20 ms`) still converges cleanly to `960x540` instead of trapping resolution at `1280x720`.
- **Command-replay trial outlier poisoning (`src/runtime/nvn_dk.c`)**: skips hitch submits (`> 10 us/record`) in `rw_count()` so a single spike cannot poison a 64-frame replay-read trial and lock uncached command pools into 2× slower `in place` replay for 2,048 frames.
- **SageNVN GPU timestamp spin-loop hang protection (`games/p3r/patches/13-report-timeout.ini`, `games/p3r/asm/13-report-timeout.s`)**: ported the 18-word ARM64 code cave from [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT) bounding SageNVN's two infinite GPU-timestamp spin-loops (`main+0x40185d4`, `main+0x4018688`) to `2^25` ticks (`~1.75 s` at `19.2 MHz`), preventing permanent freezes if a GPU timestamp report is delayed.
- **GPU clock throttling on `FastLoad` (upstream PR `#140`)**: adds `cpu_boost_mode = fastload | off` (configured as `off` in `games/p3r/profile.ini`) so P3R's `SetCpuBoostMode(FastLoad)` calls send `Disabled (0)` instead of dropping Switch 1's GPU clock to `76.8 MHz`.
- **Queue 1 texel-upload stalls & deadlocks (upstream PR `#119`)**: offloads block-linear `nvnTextureWriteTexels` onto the copy-only high-priority `texel_queue` with an explicit `DkInvalidateFlags_Image` barrier, avoiding `dkQueueWaitIdle` stalls on Game Queue 1.
- **OOM-wait supervisor deadlocks (upstream PR `#87`)**: removes spinlocks from supervisor status lines (`raw_summary`, `pend_summary`, `back_summary`, `gb_status`), eliminating 2-second OOM-wait deadlocks during memory reclaim passes.
- **Runtime heap fragmentation fallback (upstream PRs `#130`, `#131`)**: allocates texture and program table blocks from the GPU arena first (`table_block()`, preserving PR `#128`'s bitmap allocator) and lets `dk_alloc` / `load_shader` spill from the 80 MiB runtime heap into the GPU arena (`heap_or_arena()`).

### Improved

- **Turbo `o2n-uam` Maxwell GM20B shader compiler & persistent `--batch` builds (`tools/shaders/uam/o2n-uam.patch`, `tools/shaders/uam/changes.json`, `tools/shaders/o2n_shbuild.py`)**:
  - Ports Maxwell GM20B backend optimization passes adapted from [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT) while preserving upstream PR `#158` bound `SUATOM` encoding, `ISCADD`/`IADD.PO` & cross-edge fixes, and all P3R translation fixes: scoreboard barrier sharing (`o2nInsertBarriers`, eliminating write-on-read barrier-5 serialization collisions), post-RA load/texture latency hiding (`o2nSchedule`), pressure-aware rematerialization & CSE/IPA gating (`o2nPressure` / `o2nRematerialize`), `MaxUnrollIterations=16` cost cap, O(N log N) min-heap TGSI temporary renaming, batch memory-leak fixes, persistent `--batch` worker compilation (`FramedWorker`), and `RLIMIT_CORE=0` coredump suppression.
- **113 clean-room Switch 1 custom shader replacements (`games/p3r/custom_shaders/def8fd6c31359626.glsl`, `games/p3r/prepare_shaders*.py`, `games/p3r/patches/30..47-*.ini`)**: all built cleanly on upstream `v0.1.6` GLSL with standard `fp_s*` SSBOs and static samplers (0 B local spill, 0 uninitialized temps, and 100% byte-identical `.json` / `O2nPackEntry` binding ABI parity across all 113 swaps):
  - **34 Bit-exact 8-bone skeletal skinning vertex shaders (`44-skinning-vs.ini`, `skinning:fast`)**: rewrites batched 12-`texelFetch` (48 live float) bone-matrix fetches into 1-bone-at-a-time stream accumulation with `if (weight > 0.0)` early-out and velocity-VS prev-position streaming, lifting **34/34** hot character/depth/shadow/velocity VS from `67–102g / 16–28w` to **`29–39g / 48–64w`** (`26/34` at max 64 warps/SM, **2.0×–3.2× occupancy**, 40–50% fewer slow `TLD` `texelFetch`es, 100% IEEE-754 bit-exact).
  - **20 Bit-exact VAT crowd vertex shaders (`45-vat-crowd-vs.ini`, `crowd:fast`)**: Sethi-Ullman / Ershov-demand SSA DAG reordering lifting all 20 hot VAT crowd VS from `48–111g / 16–40w` to **`33–51g / 36–48w`** (`18/18` non-velocity at `48w`, `+0` instructions, 100% bit-exact).
  - **35 BasePass G-buffer materials (`40-gbuffer.ini`, `47-gbuffer-extra.ini`, `gbuffer:fast`)**: folds guaranteed mask-7 decal branches, delays SH3 volumetric lightmap `textureLod` pairs, and hoists emissive/roughness/AO scalars across 35 hot BasePass PS (including `e4b975e7` `79g/24w -> 44g/40w`, `de5dcd63` `53g/36w -> 27g/64w`, `976276d3` `61g/32w -> 40g/48w`, `28eafc8d` `55g/36w -> 36g/48w`, `ac23cdb6` `57g/32w -> 39g/48w`), lifting occupancy up to `+78%` with 100% visual parity.
  - **4 Cooked shadow SSS dedup + 1-tap Bloom + 2 1080p UI PS (`46-shadows-bloom-ui.ini`, `shadow_ps:fast`, `bloom_ps:fast`, `ui_ps:fast`)**: deduplicates the identical second `textureGather` (`TLD4 2 -> 1`) on character/SSS pixels across all 4 `r.ShadowQuality=2` shaders (`59b1c350`, `6b5b1356`, `86406fa5`, `96a3841b`), replaces the 4-tap `640x360` RG11B10F HDR bloom downsample (`ec0e38e9`) with 1 centered bilinear fetch (`16g/40i -> 4g/13i`, `TEX 4 -> 1`), and adds bit-exact `gamma==1`/monochrome fast paths to 1080p UI shaders `5603441c` & `802e87f5` (slashing SFU ops `10 -> 1`).
  - **5 Deferred lighting shaders (`39-contact-shadows.ini`, `contact:off`)**: strips both dead 2×8 contact-shadow raymarch loops, guards custom-data/precomputed-shadow fetches, merges duplicate projected shadow-mask reads, flattens the 11-way shading-model dispatch, and de-interleaves RectLight ClearCoat dual-LTC specular lobes (`39b62a40`/`4ebcf1b0`/`1d0189ca`: `70–73g/24–28w -> 49–51g/36w`, `-8 KB`; RectLights `48a869d6`/`782c0dcc`: `79g/24w -> 70g/28w`, `-8.2 KB`; zero visual diff under `preset:s1`).
  - **2 Reflections shaders (4 swaps, `38-reflections.ini`)**: `reflect:lite` (default, shares sky SH irradiance and stops overlapping capture loops early, `59–61g/32w -> 46–54g/36–40w`, saving **~1.4–2.1 ms/f**) and `reflect:fast` (100% visual parity, `51–53g/36w`).
  - **3 Translucency & forward lighting shaders (`42-translucency.ini`, `trans:fast`)**: computes depth-fade opacity before volumetric fog (`dacb8f20`: `18g -> 13g`) and hoists material lighting-channel rejection before the forward BRDF loop while eliminating phantom loop phis (`15a98045` & `58d85cfb`: `90g/20w -> 73g/24w`).
  - **Anime outline early-out (`43-outline-opt.ini`, `outline:fast`)**: guards `GBufferB`, specular/roughness fetch, `sqrt`/`rcp`, and shading-model attenuation inside `0b0dcd934d3ee178 -> b884be9544521acf` under `if (temp_10 != 0.0)`, skipping 2 full-720p texture fetches + math on ~85% non-character pixels (`27g -> 26g / 64w`, 100% bit-exact).
  - **Bounded radial blur & Town Map fix (`41-post.ini`, `post:fast`)**: equal-area `<= 7x7` grid cap eliminating **2–5 ms** All-Out Attack and transition spikes + post-TAAU viewport UV fix (`19g / 64w`).
  - **Fast SSAO (`37-ambient-occlusion.ini`, 2 swaps)**: `ao:fast` (8-tap, `55g/36w -> 43g/40w`) and `ao:off` (`4g/64w` full-visibility stub) optimize `preset:stock` (under default `preset:s1`, `pakchunk6` disables SSAO via `r.AmbientOcclusionLevels=0`).
  - **30-GPR 720p TAAU (`30-fast-taau.ini`, `taau:fast`)**: lightweight 30-GPR / 64-warp / 0-barrier clean-room `FTAAStandaloneCS` swap (`def8fd6c31359626.glsl`), now compiled with turbo `o2n-uam` and paired with 32-bit `R11G11B10` history.
- **MRT-Only Hardware Tiled Caching & Deferred VBO Bind Caching (`src/runtime/nvn_dk.c`, `games/p3r/profile.ini`)**:
  - **MRT hardware tiled caching (`gpu_tiled_cache = mrt`)**: adapted from [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT) — activates Maxwell GM20B 128×128 on-chip L2 binning **exclusively** on hazard-checked 2D MRT (`>= 2` color target) G-Buffer passes (`5–6` flushes/frame instead of `114–125`), keeping all ~110 depth/shadow/single-target post/UI passes unbinned while preserving PR `#56` empty render-target unbind deferral (`65–70` skipped RT binds/frame).
  - **Deferred/cached VBO binds + `o2n_bind_forget`**: coalesces redundant `dkCmdBufBindVtxBuffers` calls until draw time and replaces full bind-cache `memset` clears with bitmask resets.
- **Binary-Verified Shadow, TAA Bandwidth, Bloom, Early-Z, LOD & Stutter Config Tuning (`games/p3r/profile.ini`, `games/p3r/tools/build_s1_config_pak.py`)**:
  - **32-bit TAAU history (`r.TemporalAA.R11G11B10History=1`)**: binary-verified to preserve our `e27951bf -> def8fd6c` 30-GPR TAAU CS permutation and Maxwell `BF10GF11RF11` hardware `SUST`, halving TAA history R/W bandwidth and saving **7 MiB VRAM**.
  - **4× lighter cooked PCF & spotlight/CSM shadows (`r.ShadowQuality=2`)**: switches to cooked 2-gather bilinear PCF (paired with our 4 SSS dedup swaps), cuts oversized spotlight shadow density `2.546 -> 1.0` (`r.Shadow.TexelsPerPixelSpotlight=1.0`, `TexelsPerPixel=0.8`, `TexelsPerPixelRectlight=0.8`), culls tiny CSM casters (`r.MinScreenRadiusForCSMDepth=0.035`), caps spotlight cache updates (`r.Shadow.MaxNumSpotShadowCacheUpdatesPerFrame=1`, `WholeSceneShadowCacheMb=32`), trims distant per-object shadows (`PerObjectCastDistanceRadiusScale=4.0`), and disables transition blending (`CSM.TransitionScale=0`, `MaxSoftKernelSize=16`, `FadeResolution=96`, `MinResolution=48`, `AllowLandscapeShadows=0`, `LightFunctionQuality=0`, `LightMaxDrawDistanceScale=0.75`).
  - **Leaner Bloom, Translucency & L2/TMU footprint (keeping crisp 720p visuals)**: `r.BloomQuality=1` + `r.FastBlurThreshold=0` + `r.SeparateTranslucencyScreenPercentage=50` + `r.TranslucencyVolumeBlur=0` + `r.LightShaftBlurPasses=2` / `DownSampleFactor=4`; keeps crisp `960x540..1280x720` TAAU + `r.Tonemapper.Sharpen=0.5` + `r.SceneColorFringeQuality=0` while relieving Maxwell's 256 KB L2 (`r.MipMapLODBias=0`, `r.MaxAnisotropy=4`, `r.VT.MaxAnisotropy=4`), restoring full Early-Z prepass (`r.MinScreenRadiusForDepthPrepass=0.03`), and avoiding extra downsampled-occlusion overdraw (`r.DownsampledOcclusionQueries=0`).
  - **Gentle distant LOD & culling (close-up characters stay LOD0)**: `sg.ViewDistanceQuality=2`, `sg.FoliageQuality=1`, `r.DetailMode=1`, `r.ViewDistanceScale=0.8`, `r.StaticMeshLODDistanceScale=1.35`, `r.SkeletalMeshLODRadiusScale=0.75` (`r.SkeletalMeshLODBias=0` keeps close characters LOD0), `foliage.LODDistanceScale=0.75`, `r.MinScreenRadiusForLights=0.045`, `a.URO.Enable=1`, `r.ParticleLODBias=1`, `r.Emitter.FastPoolEnable=1`, `r.DisableDistortion=1`, `r.RefractionQuality=0`, `r.SSS.Quality=0`, `nvn.DebugGroups=0`.
  - **Stutter, hitch & loading-speed tuning**: `shader_prefetch_mib = 16` (up to 4,096 entries, `0` drops/evictions across 10,900+ frames), `r.Streaming.FramesForFullUpdate=5` + `AmortizeCPUToGPUCopy=1` + `MaxNumTexturesToStreamPerFrame=12`, `gc.TimeBetweenPurgingPendingKillObjects=30.0` (preserving `512 MiB / 5s` OOM guard), and `s.AsyncLoadingTimeLimit=3.0` / `LevelStreamingActorsUpdateTimeLimit=2.0` / `PriorityAsyncLoadingExtraTime=20.0`.
- **10× faster repeat NSO rewrite on boot (upstream PRs `#48`, `#49`)**:
  - `#48`: caches SHA-256-validated NSO rewrite plans in `rewrite-plan.bin` (keyed by module hashes and full runtime Build ID), verified on Switch 1 dropping rewrite+map from `1,387 ms` (1st boot) to **`141 ms`** (2nd+ boot, **~1.25 s faster every launch**).
  - `#49`: resolves all runtime hooks in a single `.dynsym` catalog pass with detailed boot sub-stage timings.
- **Incremental shader-swap preparation pipeline (`tools/shaders/o2n_shbuild.py`, `tools/host/o2n_shpack.py`)**: `--strict-swaps`, `--swap-pack`, and automatic read-only `prepare_shaders.py` execution (`python3 -I -B`, orchestrating `prepare_shaders_vs.py` and `prepare_shaders_ps_extra.py`) while preserving git-tracked `custom_shaders/` precedence (`def8fd6c31359626.glsl`), `rewrite_bindless_cb0`, and `UBO13`/`C2_SSBO` packing.

### New

- **12 new `Ounce2NX.nro` per-game shader optimization groups (`games/p3r/patches/37..47-*.ini`)**: **Skeletal skinning VS** (`Fast` / `Original`, 34 bit-exact VS), **Crowd VAT VS** (`Fast` / `Original`, 20 bit-exact VS), **Shadow projection PS** (`Fast` / `Original`, 4 SSS dedup PS), **Bloom downsample PS** (`Fast` / `Original`), **UI gamma PS** (`Fast` / `Original`, 2 PS), **G-buffer materials** (`Fast` / `Original`, 35 BasePass PS), **Reflections** (`Lite` / `Fast` / `Original`), **Contact shadows shader** (`Stripped` / `Original`, 5 deferred light PS), **Radial blur** (`Bounded` / `Original`, with Town Map TAAU UV fix), **Translucency** (`Fast` / `Original`, 3 PS), **Ambient occlusion** (`Fast` / `Off` / `Original`), and **Anime outlines** (`Fast early-out` / `Original`) — all toggleable per-game in Settings without rebuilding shaders.

### Credits

- Thanks to [`traumzip/Ounce2NX`](https://github.com/traumzip/Ounce2NX) for the upstream Switch 2 -> Switch 1 runtime, shader pipeline, desktop app, and upstream PR ecosystem (`#48`, `#49`, `#87`, `#119`, `#130`, `#131`, `#140`).
- Thanks to [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT) for the Maxwell `o2n-uam` backend optimization passes & `--batch` mode, MRT tiled caching & deferred VBO bind caching, Persona 3 Reload fragment shader optimization analysis and techniques, `prepare_shaders.py` / `--swap-pack` workflow design, SageNVN GPU timestamp timeout code cave, and upstream boot-cache / hook-catalog PRs (`#48`, `#49`).
- Thanks to [`arthur-moebios/Ounce2NX`](https://github.com/arthur-moebios/Ounce2NX) for upstream `cpu_boost_mode` (`#140`), `o2n-uam` bound `SUATOM` (`#158`), and NVN runtime stability/performance PRs (`#126`–`#131`).

## 0.1.6-p3r.3

Major **OOM fix, GPU performance boost, and crisp 720p TAAU visual quality upgrade** for **Persona 3 Reload** on Switch 1 ([`sakata32/Ounce2NX-p3r`](https://github.com/sakata32/Ounce2NX-p3r)). Rebuild `Persona 3 Reload.nsp`, `game.ini`, `pakchunk6-Sage.pak`, and `shaders.fix.pack` (via the Setup Wizard or CLI — your existing compiled `shaders.pack` is reused without full shader recompilation!).

### Easy Start (Beginners — Recommended for Persona 3 Reload)

1. Download **`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`** from the Assets below and extract it.
2. Double-click **`Start-P3R-Wizard.sh`** (Linux / SteamOS) or **`Start-P3R-Wizard-Windows-WSL.bat`** (Windows with WSL2).
3. Follow the 4 visual steps in your browser — reuse your existing shader work folder so the ~32,246 base shaders are skipped while the wizard builds the fast Switch 1 TAAU shader override (`shaders.fix.pack`), `pakchunk6-Sage.pak`, `game.ini`, `Persona 3 Reload.nsp`, and Build-ID-matched EdiZon cheats in minutes.

### Recommended Overclock (`sys-clk` — Overclocking Required)

- **Handheld (on battery):** CPU `1224 MHz`, GPU `614 MHz` *(Mariko / OLED / Lite; older V1 Erista: `460 MHz` on battery or `614 MHz` while charging)*, MEM `1600 MHz`.
- **Charging / Docked:** CPU `1581 MHz`, GPU `614 MHz` *(locked 30 FPS)* or `768 MHz` *(keeps dynamic resolution pinned near native 720p)*, MEM `1600 MHz`.

### Fixed

- **Setup Wizard shader rebuild on upgrades (`games/p3r/tools/p3r_wizard.py`)**: passes `--fix-pack` when an existing `shaders.pack` is reused so `shaders.fix.pack` is built quickly without rewriting the full pack, and accepts `o2n_shbuild.py` exit status `1` when a valid pack and `summary.txt` are produced despite P3R's 39 unsupported stock compute shaders.
- **Long-session OOM crash across area transitions (`games/p3r/profile.ini`)**: lowered `lazy_heap_mib` from `9728` to `2816` (`GetInfo(21) ~3,110 MiB`, UE4 budget `~2,788 MiB`). Reporting `10 GiB` previously prevented UE4 from ever calling `nn::os::FreeMemoryPages` (`svcUnmapPhysicalMemory`) or firing `gc.LowMemory.MemoryThresholdMB=512`, trapping freed CPU and GPU pages until Switch 1 hit `0x10801`.
- **Texture streaming and virtual texture memory hoarding (`games/p3r/tools/build_s1_config_pak.py`)**: switched to a fixed `550 MiB` texture streaming pool (`r.Streaming.PoolSize=550`, `r.Streaming.UseFixedPoolSize=1`, `r.Streaming.Boost=1.0`, `r.Streaming.HiddenPrimitiveScale=0.5`) and enabled reduced-memory virtual textures (`r.VirtualTextureReducedMemory=1`, `r.VT.PoolSizeScale=0.35` across Groups `0..2`), actively evicting old-area mips while keeping `TEXTUREGROUP_UI` and `TEXTUREGROUP_Pixels2D` crisp at `2048px` (`TMGS_NoMipmaps`, `NumStreamedMips=0`).
- **Finalized-pool keep-list overlap accounting (`src/runtime/nvn_dk.c`, `src/common/giveback.c`)**: prunes `g_o2n_gb_keep` entries overlapped by newly initialized live NVN pools so reclaim skips fewer stale runs and logs accurate dead-pool totals.

### Improved

- **Major 3D GPU performance optimization targeting smooth 30 FPS at crisp 720p (`games/p3r/profile.ini`, `games/p3r/patches/10-render-size.ini`, `games/p3r/patches/30-fast-taau.ini`, `games/p3r/tools/build_s1_config_pak.py`, `src/runtime/nvn_dk.c`)**:
  - Set `gpu_target_barrier = off` (UE4.27's `RHIEndRenderPass` already emits explicit NVN barriers on render-target transitions, eliminating 68–122 redundant full-GPU stalls per frame).
  - Ported upstream PR `#56` to defer redundant empty render-target bindings (`SetRenderTargets(0, NULL, NULL)`), reducing GPU state churn and service-thread replay work.
  - Pinned `performance_profile = 0x92220007` (`1020 / 460.8 / 1600 MHz` handheld default) explicitly in `profile.ini` and set `dynamic_floor = 960x540` (`75%..100%` DynamicRes -> TAAU reconstructs crisp full `1280x720`, never dropping to blurry 480p).
  - Clamped the 7 static `1920x1080` `.uasset` `UTextureRenderTarget2D` allocations (`RT_Temp0..3`, `RT_Capture`, `RT_UI_Capture*`) to `1280x720` in `UTextureRenderTarget2D::PostLoad()` (`main+0x3b72e24` / `main+0x3b72e3c`), saving **~39 MiB RAM** and **1.0–1.4 ms/f** GPU without touching CriWare Mana 1080p video (`main+0x52cddc`).
  - Calibrated UE4 DynamicRes for Switch 1's fixed `614.4 MHz` raw PTIMER clock (`r.DynamicRes.FrameTimeBudget=20.0` -> `32.55 ms` real budget / `~29.3 ms` with 10% headroom, `r.DynamicRes.MinScreenPercentage=75`, `r.DynamicRes.MaxScreenPercentage=100`), and patched out the boot preset applier's runtime `r.DynamicRes.FrameTimeBudget 33.3/16.6` console overrides (`main+0x0b30d28` / `main+0x0b30b20`) so DynamicRes actively protects 30 FPS instead of waiting until `~49 ms`.
  - Replaced heavy stock Switch 2 `FTAAStandaloneCS` (`e27951bf95f05da7`) with a lightweight Switch 1 custom TAAU compute shader swap (`games/p3r/patches/30-fast-taau.ini`), keeping full-resolution `1280x720` temporal upsampling (`r.DefaultFeature.AntiAliasing=2`, `r.PostProcessAAQuality=3`, `r.TemporalAA.Upsampling=1`, `r.TemporalAA.Algorithm=0`, `r.TemporalAA.HistoryScreenPercentage=100`, `r.Upscale.Quality=2`) at a fraction of the GPU register/bandwidth cost.
  - Eliminated heavy Switch 1 GPU bottlenecks in `pakchunk6-Sage.pak`: disabled 6-face geometry-shader point-light cubemaps (`r.SupportPointLightWholeSceneShadows=0`) and tuned shadows to 1 crisp `768px` CSM cascade + `512px` spot/per-object shadows (`r.Shadow.CSM.MaxCascades=1`, `r.Shadow.MaxCSMResolution=768`, `r.Shadow.MaxResolution=512`, `r.Shadow.RadiusThreshold=0.035`, `r.Shadow.DistanceScale=0.6`, `r.Shadow.Preshadows=0`, `r.Shadow.PerObject=1`, `r.Shadow.TexelsPerPixel=0.9`, `r.Shadow.CSM.TransitionScale=0.5`, `r.Shadow.CachedShadowsCastFromMovablePrimitives=0`); disabled 2×8-step screen-space Contact Shadows (`r.ContactShadows=0`) and full-res HZB SSAO (`r.AmbientOcclusionLevels=0`, `r.AmbientOcclusionRadiusScale=0.0`, `r.HZBOcclusion=0`); switched AutoExposure from the 64-bin Histogram compute shader to cooked Basic AutoExposure (`r.EyeAdaptation.MethodOverride=2`), trimmed translucency lighting volume (`r.TranslucencyLightingVolumeDim=16`, `r.TranslucencyVolumeBlur=0`), bloom (`r.BloomQuality=3`), separate translucency VFX (`r.SeparateTranslucencyScreenPercentage=75`), and buffered hardware occlusion queries (`r.NumBufferedOcclusionQueries=2`) to prevent 1-frame render-thread stalls.
- **Crisp 720p Switch 1 visual quality (`games/p3r/tools/build_s1_config_pak.py`)**:
  - Restored full `1280x720` TAAU reconstruction (`75%..100%` DynamicRes) paired with zero-cost image & texture crispness: half-strength halo-clamped tonemapper sharpening (`r.Tonemapper.Sharpen=0.5`, inside the existing `FTonemapPS` pass) and negative mip bias (`r.MipMapLODBias=-0.5`, keeping 3D textures sampling full-720p mips down to `75%` res while leaving `TMGS_NoMipmaps` UI/portraits untouched).
  - Kept hardware occlusion queries, filmic tonemapper (`r.Tonemapper.Quality=5`, `r.Tonemapper.GrainQuantization=1`), bloom (`r.BloomQuality=3`, `r.Filter.SizeScale=0.8`), light shafts (`r.LightShaftQuality=1`), Basic auto-exposure (`r.DefaultFeature.AutoExposure=True`, `r.EyeAdaptation.MethodOverride=2`), lightweight cinematic DoF (`r.DepthOfFieldQuality=1`, `sg.PostProcessQuality=1`), character SSS (`r.SSS.Quality=1`, `r.SSS.HalfRes=1`), particle/Niagara density and lighting (`r.EmitterSpawnRateScale=0.75`, `r.ParticleLightQuality=1`, `fx.Niagara.QualityLevel=2`), trilinear 3D filtering (`MipFilter=linear`), `1024px` normal/specular/lightmaps, and unstreamed `2048px` `TMGS_NoMipmaps` UI/portraits.

### New

- **`Ounce2NX.nro` per-game graphics options (`games/p3r/patches/20-shadow-preset.ini`, `games/p3r/patches/30-fast-taau.ini`)**:
  - **Graphics preset**: choose between **Switch 1 (Balanced)** (default, skips Switch 2 High runtime CVar overrides) and **Switch 2 (High)** (for docked / high-OC setups).
  - **Anisotropic filtering**: choose between **8x**, **4x** (default), and **2x** via `gpu_max_anisotropy`.
  - **TAAU shader**: choose between **Fast (Switch 1)** (default, lightweight custom 720p TAAU shader swap) and **Stock (heavier)** (original Switch 2 `FTAAStandaloneCS`).

## 0.1.6-p3r.2

Performance, stability, and shader-correctness update for **Persona 3 Reload** on Switch 1 ([`sakata32/Ounce2NX-p3r`](https://github.com/sakata32/Ounce2NX-p3r)). Rebuild the title NSP (and let the Setup Wizard or `o2n_shbuild.py` update targeted `imageAtomic` shaders) to pick up all fixes.

### Easy Start (Beginners — Recommended for Persona 3 Reload)

1. Download **`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`** from the Assets below and extract it.
2. Double-click **`Start-P3R-Wizard.sh`** (Linux / SteamOS) or **`Start-P3R-Wizard-Windows-WSL.bat`** (Windows with WSL2).
3. Follow the 4 visual steps in your browser — existing shader work folders automatically recompile only the targeted `imageAtomic` shaders and rebuild `Persona 3 Reload.nsp` + Build-ID-matched EdiZon cheats.

### Fixed

- **`uam` bound image atomics (`SUATOM`, upstream PR `#158`)**: fixes bound `imageAtomic*` instruction encoding so 9 live Persona 3 Reload lighting and reflection-capture shaders (`5 CS + 4 PS`, including `FLightGridInjectionCS` `3fdd45586d31a96a`) write to their bound image descriptors instead of an uninitialized register handle.
- **Finalized pool texture descriptor safety (upstream PR `#126`)**: replaces stale texture descriptors referencing finalized memory pools with a safe placeholder and invalidates descriptors before submit, preventing GPU page faults during heavy level streaming.
- **Compute constant ring aging (upstream PR `#127`)**: re-stages unchanged compute `c0`/`c2`/push constant blocks once the 2 MiB compute ring ages past 128 KiB, preventing compute constant corruption in long sessions.

### Improved

- **O(1) bitmap texture slot allocator (upstream PR `#128`)**: replaces linear texture-slot scans with an 8 KiB free-slot bitmap (`__builtin_ctzll`) and narrower lock scope, reducing streaming-frame texture-init hitches.
- **Expandable GPU span index and fast GPU->CPU lookups (upstream PR `#129`)**: allows the GPU span index to grow dynamically past 4,096 blocks and accelerates timestamp, event, buffer, and UBO-13 GPU->CPU lookups across long play sessions.
- **Overclocking marked optional (`games/p3r/profile.ini`)**: changed `overclocking = required` to `overclocking = not_required` so Persona 3 Reload is listed under standard (non-overclock-required) games in the desktop app.

## 0.1.6-p3r.1

Experimental **Persona 3 Reload** Switch 1 support on top of Ounce2NX `v0.1.6`, plus a beginner-friendly Setup Wizard GUI so you don't need any terminal commands.

### Easy Start (Beginners — Recommended for Persona 3 Reload)

1. Download **`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`** from the Assets below and extract it.
2. Double-click **`Start-P3R-Wizard.sh`** (Linux / SteamOS) or **`Start-P3R-Wizard-Windows-WSL.bat`** (Windows with WSL2).
3. Follow the 4 visual steps in your browser — the wizard bundles the Switch 1 runtime, shader compiler, NSP builder, and Python, checks your dump & keys, compiles shaders, builds `pakchunk6-Sage.pak` + `__chunks` + `Persona 3 Reload.nsp` + optional EdiZon cheats, and prepares a FAT32-ready `SD_CARD_READY` folder to copy straight to your Switch SD card.

*(You can also download **`Ounce2NX-x86_64.AppImage`** for the standard Ounce2NX desktop app, or run `./Ounce2NX-x86_64.AppImage --p3r-wizard`.)*

### New

- Experimental **Persona 3 Reload** (`v1.03` / update `262144`, Unreal Engine 4.27 `SageNVN`) support with 14 binary patches (`games/p3r/`).
- Beginner-friendly **Persona 3 Reload Setup Wizard GUI** (`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`) with built-in file browser, automatic `repak`/`retoc` archive extraction, live key check, resumable shader compilation, automatic FAT32 `.o2n-parts` splitting, optional HOME icon converter, and optional Build-ID-matched EdiZon cheats (12 cheats, all OFF by default).
- NEON H.264 movie decoder via `libavcodec` (`ff_h264_decoder`, GPU-arena DPB frames) for CriWare cutscenes at 30 FPS.

### Fixed

- UE4 GPUScene / `FScatterCopyCS` compute fixes (`NVN_POOL_SHADER_CODE` in `raw_build()`, Compute UBO table `0x210..0x30F`, UBO 13 pre-mapping) fixing invisible 3D static meshes.
- Queue 1 zero-scratch check (`g_pack_scratch_said`), `NVN_POOL_COMPRESSIBLE` mip cutting (`tex_cut`), and finalized pool reclaim (`fin_keep`), fixing Camp menu OOM crashes.
- UE4 geometry shader input topology (`triangles`) and bindless texture/image shader translation (`cb0_40000000[32]`), compiling 32,246 / 32,285 Persona 3 Reload shaders cleanly.

## 0.1.6

Build your games again with this version.

### New

- Experimental Mewgenics support.
- Pokopia 3.0.0 support.
- DLC support: DLC from your own dump, a folder or a NUP file, goes to the
  SD card with the game.
- Settings app: Console mode tells a game it is in handheld or docked mode,
  whatever mode the console is in. Handheld is the default, also on a
  docked console.
- Settings app: Performance profile picks each game's clocks in handheld
  mode.

### Improved

- Donkey Kong Bananza: the ground draws faster.
- Desktop app: the shader step finishes sooner when a game is built again.

### Fixed

- Donkey Kong Bananza: the game crashed or loaded forever on the way to
  the next layer.
- Donkey Kong Bananza: 4GB consoles ran out of memory after moving to the
  next layer.
- Games started in English on consoles set to Portuguese, Korean or
  Chinese.
- Desktop app: building the NSP failed with key files from newer dump
  tools.
- Desktop app: copying a large game over FTP could fail with a time-out.

### Removed

- Desktop app: the Handheld clocks choice. Performance profile in the
  settings app replaces it.

## 0.1.5

Build your games again with this version.

### New

- Experimental Donkey Kong Bananza support, overclocking required.
- Mario Tennis Fever: the reworked fps limiter is back.
- Dynamic resolution recovers faster after a heavy scene.
- A 4th CPU core setting for every game: the runtime, or the runtime and
  the game, can use the console's fourth core.
- RAM compression setting: when memory runs short, memory the game is not
  using is packed away, so large games fit in the Switch 1's memory.
- Games with tens of thousands of data files are packed into a few big
  files on the SD card, so copying them is much faster.
- Desktop app: the movie pack is checked for missing movies.
- Desktop app: missing shader packs and movie packs are shown as a
  warning.
- Desktop app: games show their version, such as "Version 1.1.1".
- Desktop app: games that need overclocking are listed separately.
- Desktop app: the shader pack build shows how long it has left.
- Desktop app: the movie pack build shows how long it has left.
- Desktop app: movie re-encoding picks up where it left off.
- Desktop app: experimental games are shown by default and can be hidden in
  Settings.

### Improved

- Less CPU work for every frame, and the CPU and GPU wait on each other
  less.
- Fewer hitches while a game streams in data or runs low on memory.
- Shaders load faster from the SD card.

### Fixed

- Mario Tennis Fever: game work queued in a frame that was not shown was
  lost. After Play again, this made the talking flower in the corner of a
  match too big for its box.
- Dynamic resolution got stuck at the lowest resolution.
- Crash reports were garbled when several threads crashed at the same
  time.
- Stray effects and wrong colours where a game draws only some colour
  channels.
- Several freezes and crashes when memory runs out during loading.
- Textures that could turn white when a game loads a large area.
- A rare freeze while a game loads.
- More Switch 2 graphics features work, where they used to do nothing or
  crash a game.
- Desktop app: pressing Stop showed an empty error message.
- Desktop app: tasks started together could show the wrong busy state.
- Desktop app: Stop could be ignored while a task was starting.
- Desktop app: Setup showed outdated runtime info after switching
  checkouts.

### Changed

- Desktop app: movies are always re-encoded to at most 1280x720 and 30
  fps, and the size and frame rate choices are gone. A movie pack made
  with other options is marked for re-encoding.
- Desktop app: the handheld clock choices are System Default and Default
  RAM 1600.

### Removed

- Desktop app: the New game button. Every game needs patches made for it,
  which the app cannot make.

## 0.1.4.1

Build your titles again for this version.

### Fixed

- Mario Tennis Fever: in a tower stage the next opponent could stop coming
  in, and the stage could not go on. The reworked 30 fps limiter caused it.

### Changed

- Mario Tennis Fever: the reworked 30 fps limiter is turned off, so no game
  mode can get stuck from it.
- Mario Tennis Fever: **Nearby shadow map** now starts at Off again.
- Mario Tennis Fever: **Texture detail** now starts at 512 colour.

## 0.1.4

Build your titles again for this version.

### New

- New **Texture detail** setting for Pokopia, Fast Fusion and Mario Tennis
  Fever: how sharp the game's textures are. Lower settings leave more
  memory free. Pokopia was stuck with blurry textures before and can now go
  up to Full. Pokopia starts at 128, the other two at 512.
- The shader extractor can read games made with Capcom's RE Engine and with
  Unreal Engine (P4rfa1t).
- Games that check whether an object is hidden behind others can now skip
  drawing it. Before, everything was drawn, which cost graphics time.
- Mario Tennis Fever keeps full game speed at any frame rate. At 30 fps it
  no longer draws an extra hidden frame each time, which cost a lot.
- Mario Tennis Fever: shadows are drawn much faster.
- Mario Tennis Fever: lower input lag. Each frame starts just in time
  instead of early, and fewer finished pictures wait in line for the
  screen, so your button presses show up sooner.

### Fixed

- Pokopia: blocky clouds in the sky and blocky cloud shadows on the ground.
- Desktop app: some typed paths to the keys or game folders were not found,
  such as paths in quotes, paths starting with ~, or Windows paths in WSL2.
- Shader packs: some shaders could not be translated and were missing from
  the pack (P4rfa1t).
- Shader packs: shaders stored as separate files in a game's data were not
  found, so some games' packs missed them.
- Building from source: the setup check now asks for devkitPro's switch-glm
  package. Without it the settings app did not build.

### Changed

- Mario Tennis Fever: **Nearby shadow map** now starts at 512 instead of
  Off.

## 0.1.3

Build your titles again for this version.

### New

- FXAA for games that use DLSS. The Switch 1 can't run DLSS, so the
  runtime replaces it with a plain upscale, and these games had no
  anti-aliasing. A game's profile can now turn on the runtime's FXAA
  there, as an Anti-aliasing setting.
- Fast Fusion: new setting **Anti-aliasing**, with Forced FXAA (the
  default) or Off.
- New render resolutions 704x396, 576x324 and 448x252, also for Lowest
  resolution.
- Settings app: **Reset to defaults** on each game's page.
- Remove a game's files from the SD card, or uninstall it, from the
  settings app or the desktop app.
- Each game keeps its own logs.

### Fixed

- Mario Tennis: **Forced FXAA** now stays on when the resolution drops.
  **Off** turns FXAA off everywhere.
- Continuing a stopped shader build no longer translates every shader
  again.

### Changed

- New defaults: Lowest resolution 704x396 in all three games, and
  Upscaling Bilinear + sharpening in Mario Tennis and Pokopia. They apply
  to a new install or after **Reset to defaults**.
- The desktop app asks you to build a title again only when the
  runtime's code changed, not after every update.
- The desktop app says when a shader pack you picked yourself needs
  building again.

## 0.1.2

### Fixed

- Some shaders drew wrong in every game. In Fast Fusion the desert track
  covered the race track.

### New

- Building a shader pack again after an update builds only the shaders
  that changed.
- New setting **Rebuilds**: write the whole pack again, or only a small fix
  pack.

### Removed

- Fast Fusion: the Parallax depth setting.

## 0.1.1

### Fixed

- Fast Fusion: a crash after a race.

## 0.1.0

- First release.
