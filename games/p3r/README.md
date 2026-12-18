# Persona 3 Reload on Switch 1 (Ounce2NX-p3r)

Experimental Switch 1 support for **Persona 3 Reload** (Switch 2 update `262144` / `v1.03`, Unreal Engine 4.27 `SageNVN`) in [`sakata32/Ounce2NX-p3r`](https://github.com/sakata32/Ounce2NX-p3r), built on top of [Ounce2NX `v0.1.6`](https://github.com/traumzip/Ounce2NX).

> **Legal / Clean-Room Notice:** This repository and its Releases contain **no** copyrighted game files, **no** encryption keys (`prod.keys` or UE4 AES keys), **no** compiled shader packs, **no** `.pak`/`.nsp` files, and **no** game artwork. You must supply your own Switch 2 dump of the game and your own keys, and build everything locally on your PC.

---

## Beginner Quickstart (Easy Setup Wizard GUI — No Terminal Needed!)

If you just want to play the game on your Switch 1 without typing terminal commands, use the **Beginner Setup Wizard** from **[GitHub Releases](https://github.com/sakata32/Ounce2NX-p3r/releases)**:

### What You Need
1. A modded **Switch 1** running Atmosphère (tested on HOS `21.2.0` / Atmosphère `1.11.1`) + an NSP installer (e.g. DBI).
2. Your own Switch 2 dump of **Persona 3 Reload v1.03** (update `262144` folder with `exefs/` + `romfs/`, or a `.nup` dump file).
3. Your Switch 1 **`prod.keys`** file.
4. Your 64-character **UE4 encryption key** (entered into a password box — stays in RAM only, never saved to disk or logs).
5. Upstream Linux x86_64 builds of [`repak`](https://github.com/trumank/repak/releases) (`repak_cli-x86_64-unknown-linux-gnu.tar.xz`) and [`retoc`](https://github.com/trumank/retoc/releases) (`retoc_cli-x86_64-unknown-linux-gnu.tar.xz`) — you can select the downloaded `.tar.xz` archives directly inside the wizard and it extracts them automatically!
6. A PC with **Linux** (including Steam Deck) or **Windows 10/11 with WSL2** (`wsl --install -d Ubuntu`).

### 4 Simple Steps
1. Download **`Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip`** from the latest [GitHub Release](https://github.com/sakata32/Ounce2NX-p3r/releases) and unzip it.
2. Start the visual Setup Wizard:
   - **Linux / SteamOS:** double-click or run `./Start-P3R-Wizard.sh`
   - **Windows (WSL2):** double-click `Start-P3R-Wizard-Windows-WSL.bat`
   - *(Or if you downloaded `Ounce2NX-x86_64.AppImage`, run `./Ounce2NX-x86_64.AppImage --p3r-wizard`.)*
3. Your web browser opens automatically with a 4-step guided wizard:
   - **Step 1 — Your Files:** Pick your dump folder (or `.nup`), `prod.keys`, `repak`, `retoc`, and UE4 key (with an instant **Test Key** button and built-in visual folder browser).
   - **Step 2 — Options:** Pick your output folder, optional custom HOME menu icon, overlay toggle, and optional **12 EdiZon Cheats** (all OFF by default).
   - **Step 3 — Build:** Click **Start Build**! The wizard automatically unpacks configs & shaders, compiles all ~32,246 Switch 1 shaders (with live ETA and safe stop/resume), builds `pakchunk6-Sage.pak` + `__chunks` + `Persona 3 Reload.nsp`, and splits any `>= 4 GiB` files into FAT32-safe `.o2n-parts`.
   - **Step 4 — Install on Switch:** Copy the finished `SD_CARD_READY` folder to your Switch SD card root, install `sdmc:/switch/ounce2nx/install/Persona 3 Reload.nsp` with DBI, and launch!

### Switch Clocks, Overclocking & `Ounce2NX.nro` Options
- **Overclocking is required** (`overclocking = required` in `games/p3r/profile.ini`) for smooth 30 FPS at crisp 720p TAAU. Recommended **`sys-clk`** profiles:
  - **Handheld (on battery):** **CPU `1224 MHz`**, **GPU `614 MHz`** *(Mariko / OLED / Lite — on older V1 Erista Switches, stay at `460 MHz` on battery or plug in a charger for `614 MHz`)*, **MEM `1600 MHz`**.
  - **Charging / Docked:** **CPU `1581 MHz`**, **GPU `614 MHz`** *(locked 30 FPS)* or **`768 MHz`** *(keeps dynamic resolution pinned near native 720p)*, **MEM `1600 MHz`**.
  - *(Without `sys-clk`, `performance_profile = 0x92220007` still sets `1020 / 460.8 / 1600 MHz` automatically in handheld mode.)*
- Inside **`Ounce2NX.nro`**, Persona 3 Reload exposes per-game graphics & shader options (10 groups, 46 custom shader swaps):
  - **Graphics preset:** `Switch 1 (Balanced)` *(default, recommended)* or `Switch 2 (High)` *(restores Switch 2 High shadow/AO runtime overrides for docked / high-OC setups)*.
  - **Anisotropic filtering:** `4x` *(default)*, `8x`, or `2x`.
  - **TAAU shader:** `Fast (Switch 1)` *(default, lightweight 30-GPR custom 720p TAAU shader swap)* or `Stock (heavier)`.
  - **Reflections:** `Lite (shared sky + shorter loops)` *(default, -1.4 to -2.1 ms/f)*, `Fast (visual parity)`, or `Original`.
  - **Contact shadows shader:** `Stripped (recommended)` *(default, strips dead raymarch loops & flattens dispatch across 5 deferred lighting shaders: `70–73 -> 49–51 GPR` on standard lights, `79 -> 70 GPR` on RectLights; zero visual diff under `preset:s1`)* or `Original`.
  - **G-buffer materials:** `Fast (lower GPRs)` *(default, lifts 29 hot BasePass shaders to 36–48 warps/SM with 100% visual parity)* or `Original`.
  - **Radial blur:** `Bounded (<=7x7 grid)` *(default, eliminates All-Out Attack GPU spikes and fixes Town Map TAAU DynamicRes UV clipping)* or `Original`.
  - **Translucency:** `Fast (lower GPRs)` *(default, opacity-before-fog + channel-mask BRDF hoist, 91 -> 74 GPR)* or `Original`.
  - **Ambient occlusion:** `Fast (8 samples)` *(default)*, `Off`, or `Original (12 samples)` *(under default `preset:s1`, `pakchunk6` disables SSAO; these optimize `preset:stock`)*.
  - **Anime outlines:** `Fast early-out` *(default, skips 2 full-720p texture fetches + `sqrt`/`rcp` on ~85% non-character pixels with 100% bit-exact output)* or `Original`.

---

## What This Fork Adds on Top of Ounce2NX `v0.1.6`

1. **GPUScene, Compute, Boot-Speed, Performance & Stability Runtime Fixes (`src/runtime/nvn_dk.c`, `nvn_priv.h`, `nvn.c`, `boot.c`, `rewrite.c`, `rewrite_cache.c`, `hook.c`, `ipc.c`, `src/common/config.c`, `giveback.c`, `spanset.c`)**
   - Includes `NVN_POOL_SHADER_CODE` (`0xe2`) memory pools in `raw_build()` so UE4's `FScatterCopyCS` can populate GPUScene `PrimitiveSceneData` (fixes invisible 3D static meshes).
   - Populates the Compute UBO descriptor table (`0x210..0x30F`) in `c0_stage()` and pre-maps UBO 13 shader-pool pointers (`raw_premap_u13`).
   - Fixes the `nvn_dk.c` zero-scratch check (`g_pack_scratch_said`), saving **24 MiB** of permanent GPU scratch on Queue 1 (`26 MiB -> 2 MiB`).
   - Enables `texture_size` mip cutting (`tex_cut`) on `NVN_POOL_COMPRESSIBLE` pools with tight 64 KiB `NvnRange` blocks (leaving 1-level UI/portraits untouched) and enables hash-verified dead-pool reclaim (`fin_keep`) on finalized `0xe2` pools, pruning `g_o2n_gb_keep` runs overlapped by newly initialized live pools.
   - Ports **12 upstream runtime performance, boot-speed, and stability PRs**:
     - **Boot cache & 1-pass hooks (`#48`, `#49`)**: caches SHA-256-validated NSO rewrite plans in `rewrite-plan.bin` and indexes all hooks in a single `.dynsym` pass, cutting repeat game boot time by **~4.5–5.5 s**.
     - **No `FastLoad` GPU throttling (`#140`)**: `cpu_boost_mode = off` sends `Disabled (0)` instead of Switch 1 `FastLoad` (which throttles GPU to `76.8 MHz`).
     - **Copy-queue texel uploads (`#119`)**: moves block-linear `nvnTextureWriteTexels` onto the copy-only `texel_queue` with `DkInvalidateFlags_Image`, eliminating Game Queue 1 `dkQueueWaitIdle` stalls.
     - **NVN throughput & crash/deadlock armor (`#56`, `#87`, `#126`–`#131`)**: deferred empty render-target bindings (`#56`), lock-free supervisor status lines (`#87`), finalized-pool stale texture descriptor placeholder (`#126`), compute constant ring aging (`#127`), O(1) bitmap texture slot allocator (`#128`), expandable GPU span index + fast GPU->CPU lookups (`#129`), and GPU-arena fallback for table blocks and shader/dk allocations (`#130`, `#131`).
2. **NEON H.264 Movie Decoder (`src/runtime/movie.c`, `movie_vpx.c`, `app/Makefile`)**
   - Links devkitPro's `libavcodec` (`ff_h264_decoder` minimal single-codec registry, GPU-arena DPB frames with zero newlib heap overhead, zero-delay `FF_THREAD_SLICE`) so CriWare H.264 cutscenes play at 30 FPS and exit cleanly.
3. **Turbo Maxwell `o2n-uam` & Shader Pipeline (`tools/shaders/o2n_shbuild.py`, `tools/host/o2n_shpack.py`, `tools/shaders/uam/`)**
   - Sets `"gs_input": "triangles"` for UE4 geometry shaders (`ctl[0x58] == 4`).
   - Broadens `TXQ_NAME` (`cb16`) and rewrites `cb0_40000000[32]` texture/image fallback arrays to `GL_ARB_bindless_texture` (guarding 4-channel `.xyzw` bindless `imageLoad` shaders from Mesa's `.xyxy` TGSI bug), bringing compiled shader coverage to **32,246 / 32,285 base shaders (99.88%)** — including 100% of vertex, pixel, geometry, and GlobalShaderCache compute shaders.
   - Ports **turbo Maxwell GM20B `o2n-uam` backend passes** adapted from [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT) while preserving upstream PR `#158` bound `SUATOM` encoding (fixing 9 live P3R bound `imageAtomic` lighting/reflection shaders): scoreboard barrier sharing (`o2nInsertBarriers`), post-RA load/texture latency hiding (`o2nSchedule`), pressure-aware rematerialization & CSE/IPA gating (`o2nPressure` / `o2nRematerialize`), `MaxUnrollIterations=16` cost cap, O(N log N) min-heap TGSI temp renaming, persistent `--batch` worker compilation (`FramedWorker`), and `RLIMIT_CORE=0` coredump suppression.
   - Adds `--strict-swaps`, `--swap-pack`, and automatic read-only `prepare_shaders.py` execution (`python3 -I -B`) while preserving git-tracked `custom_shaders/` precedence (`def8fd6c31359626.glsl`).
4. **Persona 3 Reload Profile, MRT Hardware Tiled Caching, Binary Patches & 113 Custom Shader Swaps (`games/p3r/`)**
   - `profile.ini`: sets `lazy_heap_mib = 2816` (`GetInfo(21) ~3,110 MiB`, UE4 budget `~2,788 MiB`) to unlock UE4's native `svcUnmapPhysicalMemory` page eviction and `gc.LowMemory.MemoryThresholdMB=512` across long play sessions; enables **MRT-only hardware tiled caching** (`gpu_tiled_cache = mrt`) for Maxwell GM20B 128×128 L2 binning exclusively on G-Buffer MRT passes (`5–6` flushes/frame instead of `114–125`) while preserving PR `#56` empty RT unbind deferral; expands `shader_prefetch_mib = 16` (up to 4,096 entries); sets `cpu_boost_mode = off`, `gpu_target_barrier = off`, `dynamic_floor = 960x540` (`75%..100%` -> crisp 720p TAAU), and `performance_profile = 0x92220007`.
   - `01-address-region.ini`: caps UE4's default virtual address region `62 GiB -> 48 GiB` to fit Switch 1's alias space.
   - `10-render-size.ini`: switches hardcoded `1920x1080` display/swapchain & 4 kernel RTs to native Switch 1 `1280x720`, clamps the 7 static `1920x1080` `.uasset` `UTextureRenderTarget2D` loads to `1280x720` in `UTextureRenderTarget2D::PostLoad()` (`-39 MiB` RAM, leaving CriWare Mana 1080p video untouched), and skips the boot preset applier's runtime `r.DynamicRes.FrameTimeBudget 33.3/16.6` overrides so our raw-PTIMER-calibrated `20.0 ms` budget holds.
   - `13-report-timeout.ini` & `asm/13-report-timeout.s`: 18-word ARM64 code cave (credited to [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX), MIT) bounding SageNVN's two infinite GPU-timestamp spin-loops (`main+0x40185d4`, `main+0x4018688`) to `~1.75 s` (`2^25` ticks at `19.2 MHz`).
   - `20-shadow-preset.ini`: exposes `Ounce2NX.nro` **Graphics preset** (`Switch 1 (Balanced)` default skipping `main+0x0b314d4` Switch 2 High CVar overrides while preserving the native 30fps cap, or `Switch 2 (High)`) and **Anisotropic filtering** (`4x` default / `8x` / `2x`).
   - `30-fast-taau.ini`: swaps heavy stock Switch 2 `FTAAStandaloneCS` (`e27951bf95f05da7`) for a lightweight 30-GPR Switch 1 custom TAAU shader (`games/p3r/custom_shaders/def8fd6c31359626.glsl`) via `Ounce2NX.nro` **TAAU shader** (`Fast (Switch 1)` default or `Stock (heavier)`).
   - `prepare_shaders*.py` & `patches/37..47-*.ini`: clean-room, stdlib-only, hash-pinned generators producing **112 Switch 1 shader replacements** (113 custom swaps total including `def8fd6c31359626.glsl`): `skinning:fast` x34 bit-exact 8-bone skeletal skinning VS (`67–102g -> 29–39g / 48–64w`), `crowd:fast` x20 bit-exact VAT crowd VS (`48–111g -> 33–51g`), `gbuffer:fast` x35 BasePass PS, `shadow_ps:fast` x4 SSS dedup PS, `bloom_ps:fast` 1-tap `640x360` HDR downsample, `ui_ps:fast` x2 1080p UI fast-path PS, `contact:off` x5 deferred light PS, `reflect:lite/fast` x4, `trans:fast` x3, `ao:fast/off` x2, `post:fast` (bounded radial blur + Town Map TAAU UV fix), and `outline:fast` (anime outline early-out) — all targeting upstream `v0.1.6` GLSL with 0 B local spill and 100% `.json` / `O2nPackEntry` ABI parity.
5. **Clean-Room Helper Tools (`games/p3r/tools/`)**
   - `p3r_wizard.py`: beginner-friendly local web Setup Wizard GUI (zero pip dependencies).
   - `extract_ue4_shaders.py`: scans already-unpacked UE4 files (`GlobalShaderCache-SF_GLSL_SAGE.bin` + unpacked IoStore chunks) for `LSLGS` NVN2 shaders into Ounce2NX's `parts/` + `shaders.tsv` layout.
   - `build_s1_config_pak.py`: applies binary-verified Switch 1 OOM, GPU-budget, stutter, and visual-quality overrides onto your unpacked stock INIs (`r.TemporalAA.R11G11B10History=1` halving TAA history bandwidth & saving 7 MiB VRAM; cooked 2-gather `r.ShadowQuality=2` + 1-cascade `768px` CSM / `512px` per-object shadows + `TexelsPerPixelSpotlight=1.0`, `MinScreenRadiusForCSMDepth=0.035`, `MaxNumSpotShadowCacheUpdatesPerFrame=1`, `WholeSceneShadowCacheMb=32`, `PerObjectCastDistanceRadiusScale=4.0`; `r.BloomQuality=1` + `r.FastBlurThreshold=0` + `r.SeparateTranslucencyScreenPercentage=50` + `r.TranslucencyVolumeBlur=0`; gentle distant LOD/culling `sg.ViewDistanceQuality=2`, `sg.FoliageQuality=1`, `r.DetailMode=1`, `r.ViewDistanceScale=0.8`, `r.StaticMeshLODDistanceScale=1.35`, `r.SkeletalMeshLODRadiusScale=0.75` keeping close characters at LOD0, `r.MinScreenRadiusForDepthPrepass=0.03`, `r.DownsampledOcclusionQueries=0`; fixed `550 MiB` texture streaming pool + amortized streaming + `2048px` unstreamed UI/logos; crisp `75%..100%` TAAU DynamicRes at `20.0 ms` budget + `CPUBoundScreenPercentage=75` + `r.Tonemapper.Sharpen=0.5` + `r.SceneColorFringeQuality=0` + `MaxAnisotropy=4`; `r.DisableDistortion=1`, `r.RefractionQuality=0`, `nvn.DebugGroups=0`; 30s GC interval preserving the `512 MiB / 5s` OOM guard) and packs `pakchunk6-Sage.pak`.
   - `gen_edizon_cheats.py`: auto-detects your compiled `o2n-game.nso` Build ID and `g_b` offsets (from `o2n-game.elf` or release `o2n-game-offsets.json`) to generate a matching Atmosphère/EdiZon cheat file (`12` cheats / `27` entries) + default-OFF `toggles.txt`.

## Credits

- [`traumzip/Ounce2NX`](https://github.com/traumzip/Ounce2NX): upstream Switch 2 -> Switch 1 runtime, shader pipeline, desktop app, and upstream PR ecosystem.
- [`P4rfa1t/Ounce2NX`](https://github.com/P4rfa1t/Ounce2NX) (MIT): Maxwell `o2n-uam` backend optimization passes & `--batch` mode, Persona 3 Reload fragment shader optimization analysis and techniques, `prepare_shaders.py` / `--swap-pack` workflow design, SageNVN GPU timestamp timeout code cave, and upstream boot-cache / hook-catalog PRs (`#48`, `#49`).
- [`arthur-moebios/Ounce2NX`](https://github.com/arthur-moebios/Ounce2NX): upstream `cpu_boost_mode` (`#140`), `o2n-uam` bound `SUATOM` (`#158`), and NVN runtime stability/performance PRs (`#126`–`#131`).

---

## Advanced: Manual Command-Line Build (From Source)

<details>
<summary>Expand manual CLI instructions (if building from source instead of using the Release Wizard)</summary>

### Requirements
- Linux (or WSL2) with Ounce2NX's build dependencies (`devkitA64`, `libnx`, `deko3d`, `switch-ffmpeg` / `libavcodec`, `o2n-uam`, `o2n_xlate`)
- Upstream UE4 archive tools: [`repak`](https://github.com/trumank/repak/releases) and [`retoc`](https://github.com/trumank/retoc/releases), plus `openssl`

### 1. Build the Runtime, Shader Tools, and Wrapper NSP

```bash
git clone https://github.com/sakata32/Ounce2NX-p3r.git
cd Ounce2NX-p3r
./scripts/bootstrap.sh
source scripts/env.sh
make shader-tools
make -C app FRONT=game -j$(nproc)
```

Create `games/p3r/local.ini` (git-ignored) pointing to your dump (and optional 256×256 JPEG icon), then pack the title NSP and `game.ini`:

```bash
O2N_KEYS=/path/to/prod.keys python3 scripts/pack-game.py pack games/p3r
python3 scripts/sdftp.py write-ini games/p3r build/games/p3r-game.ini
```

### 2. Extract and Compile Shaders Locally

Unpack your dump's `GlobalShaderCache-SF_GLSL_SAGE.bin` (from `pakchunk0-Sage.pak` via `repak`) and your `.utoc`/`.ucas` containers (via `retoc --aes-key <KEY> unpack-raw <file.utoc> <tmp>`) into unpacked folders, then extract and build `shaders.pack`:

```bash
python3 games/p3r/tools/extract_ue4_shaders.py work/unpacked/ -o work/p3r-shaders-extract
python3 tools/shaders/o2n_shbuild.py --profile games/p3r \
  --pack work/p3r-shaders-work/shaders.pack \
  work/p3r-shaders-extract work/p3r-shaders-work
```

*(32,246 / 32,285 shaders compile cleanly. The remaining 39 compute shaders are 8 unused Volumetric Cloud shaders disabled via `r.VolumetricCloud=0` and 31 minor Niagara GPU particle emitters that Ounce2NX safely skips without crashing.)*

### 3. Build the Switch 1 Config Override (`pakchunk6-Sage.pak`)

Unpack the 4 stock INI files from your dump's `pakchunk0-Sage.pak` via `repak`:
- `Engine/Config/BaseScalability.ini`
- `Engine/Platforms/Sage/Config/SageEngine.ini`
- `xrd777/Platforms/Sage/Config/SageDeviceProfiles.ini`
- `xrd777/Platforms/Sage/Config/SageEngine.ini`

Apply the Switch 1 overrides and pack `pakchunk6-Sage.pak` using your own key:

```bash
python3 games/p3r/tools/build_s1_config_pak.py \
  --base-inis work/stock-inis \
  --out-dir work/s1-inis \
  --out-pak work/pakchunk6-Sage.pak \
  --repak /path/to/repak \
  --aes-key <YOUR_64_HEX_CHAR_KEY>
```

### 4. Copy Files to the Switch SD Card

Place files under `sdmc:/switch/ounce2nx/games/p3r/`:

```text
sdmc:/switch/ounce2nx/games/p3r/
├── game.ini                          # build/games/p3r-game.ini
├── settings.ini                      # e.g. log_level = info / overlay = off
├── shaders.pack                      # built in Step 2
└── updates/262144/
    ├── exefs/                        # from your dump
    └── romfs/
        ├── __chunks                  # edit `0,1,2,3,4,5` -> `0,1,2,3,4,5,6`
        └── xrd777/Content/Paks/
            ├── ...                   # from your dump (split >=4 GiB files as .o2n-parts for FAT32)
            └── pakchunk6-Sage.pak    # built in Step 3
```

> **Important:** Make sure `updates/262144/romfs/__chunks` contains `0,1,2,3,4,5,6` (without `6`, UE4 will ignore `pakchunk6-Sage.pak`).

Install `build/games/Persona 3 Reload.nsp` using your NSP installer (e.g. DBI).

### 5. Optional: Generating Atmosphère / EdiZon Cheats

Because `dmnt:cht` targets your compiled `o2n-game.nso` Build ID, run the generator after building `o2n-game.nso`:

```bash
python3 games/p3r/tools/gen_edizon_cheats.py \
  --nso build/o2n-game.nso \
  --elf build/o2n-game.elf \
  -o build/cheats
```

Copy both generated files (`<BUILD_ID>.txt` and `toggles.txt`) to:

```text
sdmc:/atmosphere/contents/0100537DBA0B4000/cheats/
```

Open EdiZon Overlay (Tesla) or Breeze **after** launching the game to attach and toggle cheats (12 cheats included: Infinite HP/SP party-only, 1-Hit Kill enemies-only, Max Money, Money/EXP 2x/4x/8x, No Item Consumption, Max Social Stats, Max Theurgy, 100% Crit party-only, Free Compendium, 100% Shuffle Time).

</details>
