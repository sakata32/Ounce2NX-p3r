# Changes

What each release fixes, adds, improves or removes. The release workflow puts
a version's list into its release notes (`scripts/release-notes.sh`).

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
