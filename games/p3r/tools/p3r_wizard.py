#!/usr/bin/env python3
"""Beginner-friendly visual setup wizard for Persona 3 Reload on Switch 1 (Ounce2NX).

Starts a local web UI on 127.0.0.1 (Python standard library only, no Tkinter or
external pip packages required) that guides you step-by-step from your own
Switch 2 dump to a ready-to-copy Switch 1 SD card folder.

Clean-room guarantee:
  - Contains NO game files, NO encryption keys, NO shader packs, and NO third-party
    UE4 archive tools.
  - Your UE4 encryption key stays in memory only and is never written to disk or logs.
"""

from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import html
import http.server
import json
import os
import platform
import re
import secrets
import shutil
import socketserver
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import webbrowser
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PROFILE_DIR = os.path.join(REPO_ROOT, "games", "p3r")
TOOLS_DIR = os.path.join(PROFILE_DIR, "tools")

TITLE_ID_HEX = "0100537DBA0B4000"
EXPECTED_VERSION = 262144
ROMFS_SPLIT = 4 << 30         # 4 GiB FAT32 limit (matches include/o2n/romfs.h)
ROMFS_PART = 0xFFFF0000       # Exact Ounce2NX .o2n-parts chunk size
PARTS_SUFFIX = ".o2n-parts"

REQUIRED_INIS = [
    "Engine/Config/BaseScalability.ini",
    "Engine/Platforms/Sage/Config/SageEngine.ini",
    "xrd777/Platforms/Sage/Config/SageDeviceProfiles.ini",
    "xrd777/Platforms/Sage/Config/SageEngine.ini",
]

SESSION_TOKEN = secrets.token_urlsafe(24)


# ---------------------------------------------------------------------------
# Helpers: WSL path handling, redaction, binary detection, archive extraction
# ---------------------------------------------------------------------------

def is_wsl() -> bool:
    try:
        rel = platform.release().lower()
        if "microsoft" in rel or "wsl" in rel:
            return True
        if os.path.isfile("/proc/version"):
            v = open("/proc/version", "r", encoding="utf-8", errors="ignore").read().lower()
            return "microsoft" in v or "wsl" in v
    except OSError:
        pass
    return False


def normalize_user_path(raw: str) -> str:
    """Trim quotes/whitespace and convert Windows paths (C:\\...) in WSL2."""
    p = (raw or "").strip().strip('"').strip("'")
    if not p:
        return ""
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if m and os.path.isdir("/mnt"):
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/")
        cand = f"/mnt/{drive}/{rest}"
        if os.path.isdir(f"/mnt/{drive}"):
            p = cand
    return os.path.abspath(os.path.expanduser(p))


def default_work_dir() -> str:
    env_w = os.environ.get("O2N_P3R_WORK")
    if env_w:
        return os.path.abspath(os.path.expanduser(env_w))
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "ounce2nx-p3r-wizard")


def default_output_dir() -> str:
    # Prefer a friendly folder right next to the extracted wizard release if writable,
    # otherwise fall back to ~/Ounce2NX-P3R-SD-Card.
    parent = os.path.dirname(REPO_ROOT)
    if os.path.basename(REPO_ROOT) in ("ounce2nx", "app") and os.access(parent, os.W_OK):
        return os.path.join(parent, "SD_CARD_READY")
    return os.path.join(os.path.expanduser("~"), "Ounce2NX-P3R-SD-Card")


def sanitize_key(raw: str) -> str:
    k = (raw or "").strip()
    if k.lower().startswith("0x"):
        k = k[2:]
    return k.upper()


def is_valid_aes_key(raw: str) -> bool:
    k = sanitize_key(raw)
    return len(k) == 64 and all(c in "0123456789ABCDEF" for c in k)


def redact_text(text: str, secret_key: str = "") -> str:
    out = text
    if secret_key:
        k = sanitize_key(secret_key)
        for variant in ("0x" + k, "0x" + k.lower(), "0X" + k, "0X" + k.lower(), k, k.lower()):
            if variant:
                out = out.replace(variant, "<REDACTED_KEY>")
    # Redact any stray 64-hex token preceded by -a / --aes-key / -K
    out = re.sub(
        r"(--aes-key|-a|-K)\s+(?:0[xX])?[0-9A-Fa-f]{64}",
        r"\1 <REDACTED_KEY>",
        out,
    )
    return out


def format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        n /= 1024.0
        if n < 1024.0 or unit == "TiB":
            return f"{n:.2f} {unit}" if unit in ("GiB", "TiB") else f"{n:.1f} {unit}"
    return f"{n:.1f} B"


def format_eta(seconds: int | float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(seconds)
    if s < 60:
        return f"~{s}s left"
    m, s = divmod(s, 60)
    if m < 60:
        return f"~{m}m {s:02d}s left"
    h, m = divmod(m, 60)
    return f"~{h}h {m:02d}m left"


def shader_python_exe() -> str:
    """Return the best Python executable (prefer one that has lz4/zstd)."""
    for cand in (
        sys.executable,
        os.path.join(REPO_ROOT, "external", "shader-venv", "bin", "python3"),
    ):
        if cand and os.path.isfile(cand):
            return cand
    return sys.executable


def check_elf_executable(path: str) -> tuple[bool, str]:
    if not os.path.isfile(path):
        return False, "File does not exist."
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError as e:
        return False, f"Cannot read file: {e}"
    if magic[:2] == b"MZ":
        return False, (
            "This is a Windows .exe file. Please download the Linux x86_64 archive "
            "(x86_64-unknown-linux-gnu.tar.xz) instead."
        )
    if magic != b"\x7fELF":
        return False, "This file is not a Linux executable or supported archive."
    return True, "ok"


def prepare_ue4_tool(raw_path: str, tool_name: str, work_dir: str) -> dict:
    """Validate a repak/retoc binary OR auto-extract it from a downloaded .tar.xz/.tar.gz/.zip."""
    p = normalize_user_path(raw_path)
    if not p:
        return {"ok": False, "path": "", "message": f"Choose your {tool_name} binary or downloaded archive."}
    if os.path.isdir(p):
        # Search inside selected directory for matching binary
        for cand_name in (tool_name, f"{tool_name}_cli"):
            cand = os.path.join(p, cand_name)
            if os.path.isfile(cand):
                p = cand
                break
        else:
            return {"ok": False, "path": p, "message": f"No `{tool_name}` executable found inside that folder."}

    if not os.path.isfile(p):
        return {"ok": False, "path": p, "message": f"File not found: {p}"}

    low = p.lower()
    if low.endswith(".exe"):
        return {
            "ok": False,
            "path": p,
            "message": (
                f"That is the Windows .exe version of {tool_name}. "
                f"Please download the Linux x86_64 version (*x86_64-unknown-linux-gnu.tar.xz) instead."
            ),
        }

    # Auto-extract archive if user picked a downloaded .tar.xz / .tar.gz / .tgz / .zip
    if any(low.endswith(ext) for ext in (".tar.xz", ".tar.gz", ".tgz", ".tar.bz2", ".tar", ".zip")):
        cache_dir = os.path.join(work_dir, "tools")
        os.makedirs(cache_dir, exist_ok=True)
        out_bin = os.path.join(cache_dir, tool_name)
        extracted = False
        found_windows = False
        try:
            if low.endswith(".zip"):
                with zipfile.ZipFile(p, "r") as zf:
                    for info in zf.infolist():
                        bn = os.path.basename(info.filename)
                        if bn.lower() in (f"{tool_name}.exe", f"{tool_name}_cli.exe"):
                            found_windows = True
                        if bn in (tool_name, f"{tool_name}_cli") and not info.is_dir():
                            with zf.open(info, "r") as src, open(out_bin, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            extracted = True
                            break
            else:
                with tarfile.open(p, "r:*") as tf:
                    for m in tf.getmembers():
                        bn = os.path.basename(m.name)
                        if bn.lower() in (f"{tool_name}.exe", f"{tool_name}_cli.exe"):
                            found_windows = True
                        if m.isfile() and bn in (tool_name, f"{tool_name}_cli"):
                            src = tf.extractfile(m)
                            if src is not None:
                                with src, open(out_bin, "wb") as dst:
                                    shutil.copyfileobj(src, dst)
                                extracted = True
                                break
        except Exception as e:
            return {"ok": False, "path": p, "message": f"Could not unpack archive: {e}"}

        if not extracted:
            if found_windows:
                return {
                    "ok": False,
                    "path": p,
                    "message": (
                        f"That archive contains the Windows .exe version of {tool_name}. "
                        f"Please download the Linux x86_64 archive (*x86_64-unknown-linux-gnu.tar.xz)."
                    ),
                }
            return {
                "ok": False,
                "path": p,
                "message": f"Could not find a `{tool_name}` binary inside that archive.",
            }
        os.chmod(out_bin, os.stat(out_bin).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        p = out_bin

    ok, msg = check_elf_executable(p)
    if not ok:
        return {"ok": False, "path": p, "message": msg}

    # Ensure executable bit is set if user owns it
    if not os.access(p, os.X_OK):
        try:
            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        except OSError:
            return {"ok": False, "path": p, "message": f"{p} is not executable (run chmod +x on it)."}

    try:
        r = subprocess.run([p, "--version"], capture_output=True, text=True, timeout=8)
        ver = (r.stdout or r.stderr or "").strip().splitlines()
        ver_str = ver[0] if ver else "ready"
        if r.returncode != 0:
            # Try --help in case --version isn't supported
            r2 = subprocess.run([p, "--help"], capture_output=True, text=True, timeout=8)
            if r2.returncode != 0:
                return {"ok": False, "path": p, "message": f"Binary failed to run: {(r.stderr or r2.stderr).strip()[:160]}"}
            ver_str = "verified"
    except Exception as e:
        return {"ok": False, "path": p, "message": f"Could not execute {tool_name}: {e}"}

    return {"ok": True, "path": p, "message": f"Ready ({ver_str})", "version": ver_str}


def auto_detect_tool(tool_name: str, work_dir: str) -> str:
    candidates = [
        os.path.join(work_dir, "tools", tool_name),
        shutil.which(tool_name) or "",
        shutil.which(f"{tool_name}_cli") or "",
        os.path.join(os.path.dirname(REPO_ROOT), tool_name),
        os.path.join(os.path.expanduser("~"), "Downloads", tool_name),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            ok, _ = check_elf_executable(c)
            if ok:
                return os.path.abspath(c)
    return ""


def auto_detect_prod_keys() -> str:
    for env_k in ("O2N_KEYS",):
        v = os.environ.get(env_k, "")
        if v and os.path.isfile(os.path.expanduser(v)):
            return os.path.abspath(os.path.expanduser(v))
    for c in (
        os.path.expanduser("~/.switch/prod.keys"),
        os.path.join(os.path.dirname(REPO_ROOT), "prod.keys"),
    ):
        if os.path.isfile(c):
            return os.path.abspath(c)
    return ""


def validate_prod_keys(raw_path: str) -> dict:
    p = normalize_user_path(raw_path)
    if not p:
        return {"ok": False, "path": "", "message": "Select your Switch prod.keys file."}
    if not os.path.isfile(p):
        return {"ok": False, "path": p, "message": "File not found."}
    try:
        text = open(p, "r", encoding="utf-8", errors="ignore").read(65536)
    except OSError as e:
        return {"ok": False, "path": p, "message": f"Cannot read file: {e}"}
    if "header_key" in text or "master_key_" in text or "key_area_key_" in text:
        return {"ok": True, "path": p, "message": "Valid Switch keyset detected."}
    return {
        "ok": False,
        "path": p,
        "message": "This file doesn't look like a Switch prod.keys file (missing header_key / master_key entries).",
    }


def resolve_dump_input(raw_path: str) -> dict:
    """Resolve either a .nup file or any directory inside a P3R v1.03 (262144) dump."""
    p = normalize_user_path(raw_path)
    if not p:
        return {"ok": False, "kind": "none", "message": "Select your Persona 3 Reload dump folder or .nup file."}
    if not os.path.exists(p):
        return {"ok": False, "kind": "none", "message": "Path does not exist."}

    if os.path.isfile(p):
        if p.lower().endswith(".nup"):
            size = os.path.getsize(p)
            return {
                "ok": True,
                "kind": "nup",
                "path": p,
                "message": f"NUP archive ready ({format_bytes(size)}). The wizard will extract update 262144 automatically.",
            }
        return {
            "ok": False,
            "kind": "file",
            "path": p,
            "message": "Please select the dump folder (or a .nup file), not an individual game file.",
        }

    # Try locating the update dir containing both exefs/ and romfs/
    candidates = [
        p,
        os.path.join(p, "updates", str(EXPECTED_VERSION)),
        os.path.join(p, str(EXPECTED_VERSION)),
        os.path.dirname(p),
    ]
    upd_dir = None
    for c in candidates:
        if os.path.isdir(os.path.join(c, "exefs")) and os.path.isdir(os.path.join(c, "romfs")):
            upd_dir = c
            break

    if not upd_dir:
        # Check if user has a different update version inside updates/
        u_parent = os.path.join(p, "updates")
        if os.path.isdir(u_parent):
            vers = [d for d in sorted(os.listdir(u_parent)) if d.isdigit()]
            if vers and str(EXPECTED_VERSION) not in vers:
                return {
                    "ok": False,
                    "kind": "dir",
                    "path": p,
                    "message": (
                        f"Found update(s) {', '.join(vers)}, but this profile requires update "
                        f"{EXPECTED_VERSION} (Persona 3 Reload v1.03)."
                    ),
                }
        return {
            "ok": False,
            "kind": "dir",
            "path": p,
            "message": (
                "Could not find both `exefs/` and `romfs/` here. Pick your dump root folder "
                "(containing `updates/262144/`) or the `updates/262144` folder itself."
            ),
        }

    exefs = os.path.join(upd_dir, "exefs")
    romfs = os.path.join(upd_dir, "romfs")
    paks = os.path.join(romfs, "xrd777", "Content", "Paks")
    main_bin = os.path.join(exefs, "main")
    chunks_file = os.path.join(romfs, "__chunks")
    pak0 = os.path.join(paks, "pakchunk0-Sage.pak")

    missing = []
    if not os.path.isfile(main_bin):
        missing.append("exefs/main")
    if not os.path.isfile(chunks_file):
        missing.append("romfs/__chunks")
    if not os.path.isfile(pak0):
        missing.append("romfs/xrd777/Content/Paks/pakchunk0-Sage.pak")
    if missing:
        return {
            "ok": False,
            "kind": "dir",
            "path": upd_dir,
            "message": f"Incomplete Persona 3 Reload dump — missing: {', '.join(missing)}.",
        }

    utocs = sorted(
        f for f in glob.glob(os.path.join(paks, "pakchunk*-Sage.utoc"))
        if os.path.isfile(os.path.splitext(f)[0] + ".ucas")
    )
    if not utocs:
        return {
            "ok": False,
            "kind": "dir",
            "path": upd_dir,
            "message": "No pakchunk*-Sage.utoc/.ucas IoStore containers found in xrd777/Content/Paks/.",
        }

    total_bytes = 0
    for dp, _, fs in os.walk(upd_dir):
        for fn in fs:
            try:
                total_bytes += os.path.getsize(os.path.join(dp, fn))
            except OSError:
                pass

    return {
        "ok": True,
        "kind": "dir",
        "path": upd_dir,
        "exefs": exefs,
        "romfs": romfs,
        "paks": paks,
        "utoc_count": len(utocs),
        "total_bytes": total_bytes,
        "message": (
            f"Valid Persona 3 Reload dump ready ({format_bytes(total_bytes)}, "
            f"{len(utocs)} IoStore containers found)."
        ),
    }


def check_toolkit_status() -> dict:
    """Check whether bundled Ounce2NX runtime & host binaries are present."""
    checks = []
    def add(cid: str, label: str, ok: bool, detail: str, required: bool = True):
        checks.append({"id": cid, "label": label, "ok": ok, "detail": detail, "required": required})

    nso = os.path.join(REPO_ROOT, "build", "o2n-game.nso")
    add("runtime", "Ounce2NX Switch 1 Runtime (o2n-game.nso)", os.path.isfile(nso),
        "Bundled & ready" if os.path.isfile(nso) else "Missing build/o2n-game.nso (download the Release bundle or run make)")

    nro = os.path.join(REPO_ROOT, "build", "Ounce2NX.nro")
    add("settings", "Switch Settings App (Ounce2NX.nro)", os.path.isfile(nro),
        "Bundled & ready" if os.path.isfile(nro) else "Optional (missing build/Ounce2NX.nro)", required=False)

    hbp = os.path.join(REPO_ROOT, "external", "bin", "hacbrewpack")
    add("hacbrewpack", "NSP Builder (hacbrewpack)", os.path.isfile(hbp),
        "Bundled & ready" if os.path.isfile(hbp) else "Missing external/bin/hacbrewpack")

    npdm = os.path.join(REPO_ROOT, "external", "bin", "npdmtool")
    nacp = os.path.join(REPO_ROOT, "external", "bin", "nacptool")
    sw_ok = (os.path.isfile(npdm) or bool(shutil.which("npdmtool"))) and (os.path.isfile(nacp) or bool(shutil.which("nacptool")))
    add("switch_tools", "Switch Title Tools (npdmtool & nacptool)", sw_ok,
        "Bundled & ready" if sw_ok else "Missing npdmtool/nacptool")

    uam = os.path.join(REPO_ROOT, "external", "bin", "o2n-uam")
    add("uam", "Switch 1 Shader Compiler (o2n-uam)", os.path.isfile(uam),
        "Bundled & ready" if os.path.isfile(uam) else "Missing external/bin/o2n-uam")

    xlate_bin = os.path.join(REPO_ROOT, "external", "xlate", "o2n_xlate")
    xlate_dll = os.path.join(REPO_ROOT, "external", "xlate", "o2n_xlate.dll")
    xlate_ok = os.path.isfile(xlate_bin) or (os.path.isfile(xlate_dll) and bool(shutil.which("dotnet")))
    add("xlate", "Shader Translator (o2n_xlate)", xlate_ok,
        "Bundled & ready" if xlate_ok else "Missing external/xlate/o2n_xlate")

    ossl = bool(shutil.which("openssl"))
    add("openssl", "OpenSSL CLI (for pakchunk6 encryption)", ossl,
        "Installed" if ossl else "Missing `openssl` — install with: sudo apt install openssl")

    offsets_ok = (
        os.path.isfile(os.path.join(REPO_ROOT, "build", "o2n-game-offsets.json"))
        or os.path.isfile(os.path.join(REPO_ROOT, "build", "o2n-game.elf"))
    )
    add("cheats", "EdiZon Cheat Generator Metadata", offsets_ok,
        "Bundled & ready (12 cheats)" if offsets_ok else "Unavailable without o2n-game-offsets.json or o2n-game.elf",
        required=False)

    all_required_ok = all(c["ok"] for c in checks if c["required"])
    return {"ready": all_required_ok, "cheats_supported": offsets_ok, "checks": checks}


def convert_icon_to_jpg(src_path: str, dst_jpg: str) -> tuple[bool, str]:
    """Convert any image to a Switch-compatible 256x256 baseline JPEG."""
    p = normalize_user_path(src_path)
    if not p or not os.path.isfile(p):
        return False, "Icon file not found."
    os.makedirs(os.path.dirname(dst_jpg), exist_ok=True)
    # Try ImageMagick (magick / convert) first
    for tool in ("magick", "convert"):
        exe = shutil.which(tool)
        if exe:
            r = subprocess.run(
                [exe, p, "-auto-orient", "-resize", "256x256^", "-gravity", "center",
                 "-extent", "256x256", "-interlace", "none", "-quality", "90", dst_jpg],
                capture_output=True, text=True,
            )
            if r.returncode == 0 and os.path.isfile(dst_jpg):
                return True, "Converted to 256x256 Switch HOME icon."
    # Try ffmpeg
    ff = shutil.which("ffmpeg")
    if ff:
        r = subprocess.run(
            [ff, "-y", "-i", p,
             "-vf", "scale=256:256:force_original_aspect_ratio=increase,crop=256:256",
             "-frames:v", "1", "-q:v", "3", dst_jpg],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and os.path.isfile(dst_jpg):
            return True, "Converted to 256x256 Switch HOME icon."
    # Fallback: accept raw JPEG directly
    with open(p, "rb") as f:
        hdr = f.read(3)
    if hdr[:2] == b"\xff\xd8":
        shutil.copy2(p, dst_jpg)
        return True, "Using JPEG icon directly."
    return False, "Install `ffmpeg` or `imagemagick` to auto-convert PNG icons, or provide a 256x256 .jpg file."


# ---------------------------------------------------------------------------
# Build Pipeline Runner (Background Thread with Live Progress + Safe Cancel)
# ---------------------------------------------------------------------------

STEP_DEFS = [
    ("nup", "Prepare Game Dump"),
    ("repak", "Unpack Stock Configs & Global Shaders"),
    ("retoc", "Extract IoStore Shaders"),
    ("shaders", "Compile Switch 1 Shaders"),
    ("pak6", "Build Switch 1 Optimization Pack"),
    ("nsp", "Build Switch Title (NSP) & Settings"),
    ("export", "Prepare Ready-to-Copy SD Card Folder"),
]


class WizardRunner:
    def __init__(self, work_dir: str):
        self.work_dir = work_dir
        self.lock = threading.Lock()
        self.running = False
        self.cancel_event = threading.Event()
        self.current_proc: subprocess.Popen | None = None
        self.secret_key = ""
        self.state = self._fresh_state()

    def _fresh_state(self) -> dict:
        return {
            "status": "idle",   # idle | running | done | error | cancelled
            "error": "",
            "overall_pct": 0.0,
            "current_step": "",
            "eta": "",
            "summary": {},
            "output_dir": "",
            "steps": [
                {"id": sid, "title": title, "status": "pending", "detail": "", "pct": 0.0}
                for sid, title in STEP_DEFS
            ],
            "logs": [],
        }

    def snapshot(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def log(self, msg: str, level: str = "info") -> None:
        clean = redact_text(msg.rstrip(), self.secret_key)
        if not clean:
            return
        with self.lock:
            self.state["logs"].append({"ts": time.strftime("%H:%M:%S"), "level": level, "text": clean})
            if len(self.state["logs"]) > 600:
                self.state["logs"] = self.state["logs"][-600:]

    def _set_step(self, sid: str, status: str, detail: str = "", pct: float | None = None) -> None:
        with self.lock:
            self.state["current_step"] = sid
            for s in self.state["steps"]:
                if s["id"] == sid:
                    s["status"] = status
                    if detail is not None:
                        s["detail"] = redact_text(detail, self.secret_key)
                    if pct is not None:
                        s["pct"] = max(0.0, min(100.0, float(pct)))
                    break
            # Compute weighted overall progress (shaders compilation is ~60% of wall time)
            weights = {"nup": 5, "repak": 4, "retoc": 16, "shaders": 58, "pak6": 3, "nsp": 4, "export": 10}
            tot = 0.0
            for s in self.state["steps"]:
                w = weights.get(s["id"], 5)
                if s["status"] in ("done", "skipped"):
                    tot += w
                elif s["status"] == "running":
                    tot += w * (s["pct"] / 100.0)
            self.state["overall_pct"] = round(min(100.0, tot), 1)

    def _set_eta(self, eta: str) -> None:
        with self.lock:
            self.state["eta"] = eta

    def stop(self) -> None:
        self.cancel_event.set()
        proc = self.current_proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _run_cmd(self, argv: list[str], env: dict | None = None, cwd: str | None = None,
                 on_line=None, quiet: bool = False) -> tuple[int, list[str]]:
        if self.cancel_event.is_set():
            raise InterruptedError("Build cancelled by user.")
        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=full_env,
            cwd=cwd or REPO_ROOT,
        )
        self.current_proc = proc
        lines: list[str] = []
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                if self.cancel_event.is_set():
                    proc.terminate()
                    break
                line = raw.rstrip("\r\n")
                if line:
                    lines.append(redact_text(line, self.secret_key))
                    if not quiet:
                        self.log(line)
                    if on_line:
                        on_line(line)
            rc = proc.wait()
        finally:
            self.current_proc = None
        if self.cancel_event.is_set():
            raise InterruptedError("Build cancelled by user.")
        return rc, lines

    def start(self, cfg: dict) -> tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, "A build is already running."
            self.running = True
            self.cancel_event.clear()
            self.state = self._fresh_state()
            self.state["status"] = "running"
            self.secret_key = sanitize_key(cfg.get("aes_key", ""))
        t = threading.Thread(target=self._worker, args=(cfg,), daemon=True)
        t.start()
        return True, "started"

    def _worker(self, cfg: dict) -> None:
        orig_local_ini = None
        local_ini_path = os.path.join(PROFILE_DIR, "local.ini")
        if os.path.isfile(local_ini_path):
            try:
                orig_local_ini = open(local_ini_path, "rb").read()
            except OSError:
                orig_local_ini = None

        try:
            os.makedirs(self.work_dir, exist_ok=True)
            py = shader_python_exe()
            key_hex = sanitize_key(cfg.get("aes_key", ""))
            if not is_valid_aes_key(key_hex):
                raise ValueError("UE4 encryption key must be 64 hexadecimal characters.")

            prod_info = validate_prod_keys(cfg.get("prod_keys", ""))
            if not prod_info["ok"]:
                raise ValueError(f"prod.keys: {prod_info['message']}")
            prod_keys = prod_info["path"]

            repak_info = prepare_ue4_tool(cfg.get("repak", ""), "repak", self.work_dir)
            if not repak_info["ok"]:
                raise ValueError(f"repak: {repak_info['message']}")
            repak_bin = repak_info["path"]

            retoc_info = prepare_ue4_tool(cfg.get("retoc", ""), "retoc", self.work_dir)
            if not retoc_info["ok"]:
                raise ValueError(f"retoc: {retoc_info['message']}")
            retoc_bin = retoc_info["path"]

            dump_info = resolve_dump_input(cfg.get("dump_path", ""))
            if not dump_info["ok"]:
                raise ValueError(f"Game dump: {dump_info['message']}")

            out_dir = normalize_user_path(cfg.get("output_dir") or default_output_dir())
            export_mode = cfg.get("export_mode", "full")  # full | generated_only
            show_overlay = bool(cfg.get("show_overlay", False))
            include_cheats = bool(cfg.get("include_cheats", True))
            icon_raw = cfg.get("icon_path", "")
            threads = max(1, int(cfg.get("threads") or max(1, (os.cpu_count() or 4) - 2)))

            with self.lock:
                self.state["output_dir"] = out_dir

            # --- Step 1: Prepare Game Dump (extract NUP if needed) ---
            if dump_info["kind"] == "nup":
                self._set_step("nup", "running", "Extracting Persona 3 Reload update 262144 from .nup...", 10)
                nup_out = os.path.join(self.work_dir, "dump")
                os.makedirs(nup_out, exist_ok=True)
                rc, lines = self._run_cmd([
                    py, os.path.join(REPO_ROOT, "tools", "host", "o2n_nup.py"),
                    "extract", dump_info["path"], nup_out, "--version", str(EXPECTED_VERSION),
                ])
                if rc != 0:
                    raise RuntimeError("Failed to extract .nup archive: " + (lines[-1] if lines else f"exit {rc}"))
                dump_info = resolve_dump_input(nup_out)
                if not dump_info["ok"]:
                    raise RuntimeError("Extracted .nup did not contain expected P3R v1.03 files: " + dump_info["message"])
                self._set_step("nup", "done", "Extracted update 262144 from .nup", 100)
            else:
                self._set_step("nup", "done", f"Using dump ({dump_info['utoc_count']} IoStore containers)", 100)

            exefs_dir = dump_info["exefs"]
            romfs_dir = dump_info["romfs"]
            paks_dir = dump_info["paks"]
            pak0_path = os.path.join(paks_dir, "pakchunk0-Sage.pak")

            # --- Step 2: Unpack Stock Configs & GlobalShaderCache via repak ---
            self._set_step("repak", "running", "Listing pakchunk0-Sage.pak...", 15)
            stock_dir = os.path.join(self.work_dir, "stock-pak0")
            extract_dir = os.path.join(self.work_dir, "extract")
            os.makedirs(stock_dir, exist_ok=True)
            os.makedirs(extract_dir, exist_ok=True)

            rc, list_lines = self._run_cmd([repak_bin, "-a", key_hex, "list", pak0_path], quiet=True)
            if rc != 0:
                raise RuntimeError(
                    "repak could not decrypt pakchunk0-Sage.pak — double-check your 64-character UE4 AES key."
                )

            pak_entries = [ln.strip() for ln in list_lines if ln.strip()]
            wanted = []
            for req in REQUIRED_INIS:
                if req in pak_entries:
                    wanted.append(req)
            gsc_entries = [
                e for e in pak_entries
                if "globalshadercache" in os.path.basename(e).lower()
                or e.lower().endswith(".ushaderbytecode")
            ]
            wanted.extend(gsc_entries)

            missing_req = [r for r in REQUIRED_INIS if r not in pak_entries]
            if missing_req:
                raise RuntimeError(f"Expected stock INI(s) missing inside pakchunk0-Sage.pak: {', '.join(missing_req)}")

            self._set_step("repak", "running", f"Unpacking {len(wanted)} config & global shader files...", 50)
            unpack_cmd = [repak_bin, "-a", key_hex, "unpack", "-f", "-o", stock_dir]
            for w in wanted:
                unpack_cmd += ["-i", w]
            unpack_cmd.append(pak0_path)
            rc, _ = self._run_cmd(unpack_cmd)
            if rc != 0:
                raise RuntimeError("repak unpack failed.")

            # Verify every wanted file arrived; fall back to `repak get` for any missed entry
            for w in wanted:
                dst = os.path.join(stock_dir, w)
                if not os.path.isfile(dst):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    p_get = subprocess.run(
                        [repak_bin, "-a", key_hex, "get", pak0_path, w],
                        capture_output=True,
                    )
                    if p_get.returncode == 0 and p_get.stdout:
                        with open(dst, "wb") as f:
                            f.write(p_get.stdout)

            gsc_files = [os.path.join(stock_dir, e) for e in gsc_entries if os.path.isfile(os.path.join(stock_dir, e))]
            if not gsc_files:
                raise RuntimeError("Could not extract GlobalShaderCache from pakchunk0-Sage.pak.")

            done_global = os.path.join(extract_dir, ".done_global")
            if not os.path.isfile(done_global):
                self._set_step("repak", "running", "Scanning GlobalShaderCache for NVN2 shaders...", 80)
                rc, _ = self._run_cmd([
                    py, os.path.join(TOOLS_DIR, "extract_ue4_shaders.py"),
                    *gsc_files, "-o", extract_dir, "--part-name", "ue4_global.bin", "-j", str(threads),
                ])
                if rc != 0:
                    raise RuntimeError("Failed scanning GlobalShaderCache shaders.")
                open(done_global, "w").write("ok\n")
            self._set_step("repak", "done", f"Unpacked 4 stock INIs + {len(gsc_files)} global shader file(s)", 100)

            # --- Step 3: Extract IoStore Shaders one container at a time via retoc ---
            utocs = sorted(
                f for f in glob.glob(os.path.join(paks_dir, "pakchunk*-Sage.utoc"))
                if os.path.isfile(os.path.splitext(f)[0] + ".ucas")
            )
            tmp_utoc = os.path.join(self.work_dir, "tmp_utoc")
            total_utocs = len(utocs)
            for idx, utoc_path in enumerate(utocs):
                stem = os.path.splitext(os.path.basename(utoc_path))[0]
                marker = os.path.join(extract_dir, f".done_{stem}")
                base_pct = (idx / max(1, total_utocs)) * 100.0
                if os.path.isfile(marker):
                    self.log(f"Skipping {stem} (already extracted in earlier run)")
                    self._set_step("retoc", "running", f"Already extracted {stem} ({idx + 1}/{total_utocs})",
                                   ((idx + 1) / max(1, total_utocs)) * 100.0)
                    continue

                if os.path.exists(tmp_utoc):
                    shutil.rmtree(tmp_utoc, ignore_errors=True)

                self._set_step("retoc", "running",
                               f"Unpacking {stem}.utoc ({idx + 1}/{total_utocs})...", base_pct + 5)
                rc, lines = self._run_cmd([
                    retoc_bin, "--aes-key", key_hex, "unpack-raw", utoc_path, tmp_utoc,
                ])
                if rc != 0:
                    shutil.rmtree(tmp_utoc, ignore_errors=True)
                    raise RuntimeError(
                        f"retoc failed on {stem}.utoc (check AES key / disk space): "
                        + (lines[-1] if lines else f"exit {rc}")
                    )

                chunks_dir = os.path.join(tmp_utoc, "chunks")
                scan_target = chunks_dir if os.path.isdir(chunks_dir) else tmp_utoc
                self._set_step("retoc", "running",
                               f"Scanning {stem} for shaders ({idx + 1}/{total_utocs})...",
                               base_pct + (65.0 / max(1, total_utocs)))
                rc, _ = self._run_cmd([
                    py, os.path.join(TOOLS_DIR, "extract_ue4_shaders.py"),
                    scan_target, "-o", extract_dir, "--part-name", f"ue4_{stem}.bin", "-j", str(threads),
                ])
                shutil.rmtree(tmp_utoc, ignore_errors=True)
                if rc != 0:
                    raise RuntimeError(f"Shader scan failed on {stem}.")
                open(marker, "w").write("ok\n")
                self._set_step("retoc", "running", f"Extracted {stem} ({idx + 1}/{total_utocs})",
                               ((idx + 1) / max(1, total_utocs)) * 100.0)

            tsv_path = os.path.join(extract_dir, "shaders.tsv")
            extracted_count = max(0, sum(1 for _ in open(tsv_path, "r", encoding="utf-8")) - 1) if os.path.isfile(tsv_path) else 0
            if extracted_count < 100:
                raise RuntimeError(f"Only {extracted_count} shaders were extracted — check your dump and AES key.")
            self._set_step("retoc", "done", f"Extracted {extracted_count:,} unique NVN2 shaders", 100)

            # --- Step 4: Translate & Compile Switch 1 Shaders + Pack shaders.pack ---
            sh_work = os.path.join(self.work_dir, "shwork")
            pack_path = os.path.join(self.work_dir, "shaders.pack")
            os.makedirs(sh_work, exist_ok=True)
            self._set_step("shaders", "running",
                           f"Translating & compiling {extracted_count:,} shaders ({threads} threads)...", 1)

            re_xlate = re.compile(r"o2n_shbuild: translated (\d+) of (\d+)(?:, about (\d+) s left)?")
            re_comp = re.compile(r"o2n_shbuild: compiled (\d+) of (\d+)(?:, about (\d+) s left)?")

            def on_shbuild_line(ln: str) -> None:
                m = re_xlate.search(ln)
                if m:
                    done, tot = int(m.group(1)), max(1, int(m.group(2)))
                    eta = format_eta(int(m.group(3))) if m.group(3) else ""
                    self._set_eta(eta)
                    pct = (done / tot) * 35.0
                    self._set_step("shaders", "running",
                                   f"Translating shaders: {done:,} / {tot:,} {eta}".strip(), pct)
                    return
                m = re_comp.search(ln)
                if m:
                    done, tot = int(m.group(1)), max(1, int(m.group(2)))
                    eta = format_eta(int(m.group(3))) if m.group(3) else ""
                    self._set_eta(eta)
                    pct = 35.0 + (done / tot) * 62.0
                    self._set_step("shaders", "running",
                                   f"Compiling shaders for Switch 1: {done:,} / {tot:,} {eta}".strip(), pct)
                    return
                if "o2n_shpack" in ln or "writing pack" in ln.lower():
                    self._set_eta("")
                    self._set_step("shaders", "running", "Packing shaders.pack...", 98.0)

            sh_cmd = [
                py, "-I", os.path.join(REPO_ROOT, "tools", "shaders", "o2n_shbuild.py"),
                "--profile", PROFILE_DIR,
                "-j", str(threads),
                "--pack", pack_path,
            ]
            if os.path.isfile(pack_path):
                sh_cmd.append("--fix-pack")
            sh_cmd += [extract_dir, sh_work]
            rc, lines = self._run_cmd(sh_cmd, on_line=on_shbuild_line)
            self._set_eta("")
            # o2n_shbuild.py returns 1 (while still packing cleanly) when a handful of
            # unsupported stock compute shaders fail, and exits 2+ on fatal pack errors.
            if rc not in (0, 1) or not os.path.isfile(pack_path) or os.path.getsize(pack_path) < 1024 * 1024:
                raise RuntimeError("Shader compilation failed: " + (lines[-1] if lines else f"exit {rc}"))
            if not os.path.isfile(os.path.join(sh_work, "summary.txt")):
                raise RuntimeError("Shader compilation exited early without writing summary.txt")

            compiled_count = 0
            dksh_dir = os.path.join(sh_work, "dksh")
            if os.path.isdir(dksh_dir):
                compiled_count = sum(1 for fn in os.listdir(dksh_dir) if fn.endswith(".dksh"))
            pack_size = os.path.getsize(pack_path)
            self._set_step("shaders", "done",
                           f"Compiled {compiled_count:,} / {extracted_count:,} shaders ({format_bytes(pack_size)})", 100)

            # --- Step 5: Build Switch 1 Optimization Pack (pakchunk6-Sage.pak) & __chunks ---
            self._set_step("pak6", "running", "Patching Switch 1 graphics & texture streaming INIs...", 25)
            s1_inis_dir = os.path.join(self.work_dir, "s1-inis")
            pak6_path = os.path.join(self.work_dir, "pakchunk6-Sage.pak")
            rc, lines = self._run_cmd([
                py, os.path.join(TOOLS_DIR, "build_s1_config_pak.py"),
                "--base-inis", stock_dir,
                "--out-dir", s1_inis_dir,
                "--out-pak", pak6_path,
                "--repak", repak_bin,
                "--aes-key", key_hex,
            ])
            if rc != 0 or not os.path.isfile(pak6_path):
                raise RuntimeError("Failed building pakchunk6-Sage.pak: " + (lines[-1] if lines else f"exit {rc}"))

            # Generate updated __chunks containing chunk 6
            chunks_src = os.path.join(romfs_dir, "__chunks")
            orig_chunks = open(chunks_src, "r", encoding="utf-8").read().strip()
            parts = [c.strip() for c in orig_chunks.split(",") if c.strip()]
            if "6" not in parts:
                parts.append("6")
            new_chunks = ",".join(parts) + "\n"
            chunks_out = os.path.join(self.work_dir, "__chunks")
            with open(chunks_out, "w", encoding="utf-8", newline="\n") as f:
                f.write(new_chunks)
            self._set_step("pak6", "done", f"Verified pakchunk6-Sage.pak & updated __chunks ({new_chunks.strip()})", 100)

            # --- Step 6: Build NSP, game.ini, settings.ini, optional EdiZon cheats ---
            self._set_step("nsp", "running", "Preparing Persona 3 Reload title (NSP)...", 20)
            icon_jpg = ""
            if icon_raw:
                dst_icon = os.path.join(self.work_dir, "p3r-icon.jpg")
                ok_ic, ic_msg = convert_icon_to_jpg(icon_raw, dst_icon)
                if ok_ic:
                    icon_jpg = dst_icon
                    self.log(f"Icon: {ic_msg}")
                else:
                    self.log(f"Icon warning (using default): {ic_msg}", level="warn")

            # Write temporary games/p3r/local.ini (restored in finally)
            local_lines = [f"exefs = {exefs_dir}\n"]
            if icon_jpg:
                local_lines.append(f"icon = {icon_jpg}\n")
            with open(local_ini_path, "w", encoding="utf-8", newline="\n") as f:
                f.writelines(local_lines)

            nsp_out_base = os.path.join(self.work_dir, "o2n_out")
            os.makedirs(nsp_out_base, exist_ok=True)
            rc, lines = self._run_cmd(
                [py, os.path.join(REPO_ROOT, "scripts", "pack-game.py"), "pack", PROFILE_DIR],
                env={"O2N_KEYS": prod_keys, "O2N_OUTPUT": nsp_out_base},
            )
            nsp_path = os.path.join(nsp_out_base, "titles", "Persona 3 Reload.nsp")
            if rc != 0 or not os.path.isfile(nsp_path):
                raise RuntimeError("Failed building Persona 3 Reload.nsp: " + (lines[-1] if lines else f"exit {rc}"))

            self._set_step("nsp", "running", "Generating game.ini & settings.ini...", 65)
            game_ini_path = os.path.join(self.work_dir, "game.ini")
            rc, lines = self._run_cmd([
                py, os.path.join(REPO_ROOT, "scripts", "sdftp.py"),
                "write-ini", PROFILE_DIR, game_ini_path,
            ])
            if rc != 0 or not os.path.isfile(game_ini_path):
                raise RuntimeError("Failed generating game.ini: " + (lines[-1] if lines else f"exit {rc}"))

            settings_ini_path = os.path.join(self.work_dir, "settings.ini")
            with open(settings_ini_path, "w", encoding="utf-8", newline="\n") as f:
                f.write("log_level = info\n")
                f.write(f"overlay = {'on' if show_overlay else 'off'}\n")

            cheats_dir = ""
            cheats_bid = ""
            if include_cheats:
                offsets_json = os.path.join(REPO_ROOT, "build", "o2n-game-offsets.json")
                elf_path = os.path.join(REPO_ROOT, "build", "o2n-game.elf")
                nso_path = os.path.join(REPO_ROOT, "build", "o2n-game.nso")
                if os.path.isfile(offsets_json) or os.path.isfile(elf_path):
                    self._set_step("nsp", "running", "Generating Build-ID-matched EdiZon cheats...", 85)
                    cheats_out = os.path.join(self.work_dir, "cheats")
                    cmd_ch = [
                        py, os.path.join(TOOLS_DIR, "gen_edizon_cheats.py"),
                        "--nso", nso_path, "-o", cheats_out,
                    ]
                    if os.path.isfile(offsets_json):
                        cmd_ch += ["--offsets-json", offsets_json]
                    else:
                        cmd_ch += ["--elf", elf_path]
                    rc, ch_lines = self._run_cmd(cmd_ch)
                    if rc == 0:
                        cheats_dir = cheats_out
                        for fn in os.listdir(cheats_out):
                            if fn.endswith(".txt") and fn != "toggles.txt":
                                cheats_bid = os.path.splitext(fn)[0]
                    else:
                        self.log("Cheats skipped (generator failed).", level="warn")

            self._set_step("nsp", "done",
                           f"Built Persona 3 Reload.nsp ({format_bytes(os.path.getsize(nsp_path))})"
                           + (f" + 12 EdiZon cheats ({cheats_bid})" if cheats_bid else ""), 100)

            # --- Step 7: Assemble Ready-to-Copy SD Card Folder ---
            self._set_step("export", "running", f"Writing files to {out_dir}...", 5)
            sd_game = os.path.join(out_dir, "switch", "ounce2nx", "games", "p3r")
            sd_upd = os.path.join(sd_game, "updates", str(EXPECTED_VERSION))
            sd_exefs = os.path.join(sd_upd, "exefs")
            sd_romfs = os.path.join(sd_upd, "romfs")
            sd_paks = os.path.join(sd_romfs, "xrd777", "Content", "Paks")
            sd_install = os.path.join(out_dir, "switch", "ounce2nx", "install")
            sd_switch = os.path.join(out_dir, "switch")

            for d in (sd_game, sd_paks, sd_install, sd_switch):
                os.makedirs(d, exist_ok=True)

            shutil.copy2(nsp_path, os.path.join(sd_install, "Persona 3 Reload.nsp"))
            shutil.copy2(game_ini_path, os.path.join(sd_game, "game.ini"))
            shutil.copy2(settings_ini_path, os.path.join(sd_game, "settings.ini"))

            # Copy shaders.pack and any split parts (shaders.1.pack, etc.)
            for sp in sorted(glob.glob(os.path.join(self.work_dir, "shaders*.pack"))):
                shutil.copy2(sp, os.path.join(sd_game, os.path.basename(sp)))

            # Copy Ounce2NX.nro settings app if bundled
            nro_src = os.path.join(REPO_ROOT, "build", "Ounce2NX.nro")
            if os.path.isfile(nro_src):
                shutil.copy2(nro_src, os.path.join(sd_switch, "Ounce2NX.nro"))

            # Copy pakchunk6-Sage.pak and updated __chunks
            shutil.copy2(pak6_path, os.path.join(sd_paks, "pakchunk6-Sage.pak"))
            shutil.copy2(chunks_out, os.path.join(sd_romfs, "__chunks"))

            # Copy EdiZon cheats if generated
            if cheats_dir and os.path.isdir(cheats_dir):
                sd_cheats = os.path.join(out_dir, "atmosphere", "contents", TITLE_ID_HEX, "cheats")
                os.makedirs(sd_cheats, exist_ok=True)
                for fn in os.listdir(cheats_dir):
                    shutil.copy2(os.path.join(cheats_dir, fn), os.path.join(sd_cheats, fn))

            split_files = []
            if export_mode == "full":
                # Copy exefs + romfs, automatically splitting >= 4 GiB files into FAT32-safe .o2n-parts
                os.makedirs(sd_exefs, exist_ok=True)
                copy_jobs = []  # (src, rel_dst_root, rel_path, size)
                for fn in sorted(os.listdir(exefs_dir)):
                    sp = os.path.join(exefs_dir, fn)
                    if os.path.isfile(sp):
                        copy_jobs.append((sp, sd_exefs, fn, os.path.getsize(sp)))
                for dp, _, fs in os.walk(romfs_dir):
                    for fn in sorted(fs):
                        sp = os.path.join(dp, fn)
                        rel = os.path.relpath(sp, romfs_dir).replace(os.sep, "/")
                        if rel == "__chunks":
                            continue  # already wrote updated __chunks with chunk 6
                        copy_jobs.append((sp, sd_romfs, rel, os.path.getsize(sp)))

                total_copy = sum(j[3] for j in copy_jobs) or 1
                copied_bytes = 0
                buf_sz = 8 * 1024 * 1024

                for src, dst_root, rel, size in copy_jobs:
                    if self.cancel_event.is_set():
                        raise InterruptedError("Build cancelled by user.")

                    if size < ROMFS_SPLIT:
                        dst = os.path.join(dst_root, *rel.split("/"))
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        if os.path.isfile(dst) and os.path.getsize(dst) == size:
                            copied_bytes += size
                            self._set_step("export", "running",
                                           f"Verified {rel} ({format_bytes(copied_bytes)} / {format_bytes(total_copy)})",
                                           10 + (copied_bytes / total_copy) * 88)
                            continue
                        with open(src, "rb") as fin, open(dst, "wb") as fout:
                            while True:
                                if self.cancel_event.is_set():
                                    raise InterruptedError("Build cancelled by user.")
                                chunk = fin.read(buf_sz)
                                if not chunk:
                                    break
                                fout.write(chunk)
                                copied_bytes += len(chunk)
                                self._set_step("export", "running",
                                               f"Copying {os.path.basename(rel)} ({format_bytes(copied_bytes)} / {format_bytes(total_copy)})",
                                               10 + (copied_bytes / total_copy) * 88)
                    else:
                        # FAT32 auto-split into <file>.o2n-parts/0, 1, ...
                        parts_dir = os.path.join(dst_root, *(rel + PARTS_SUFFIX).split("/"))
                        os.makedirs(parts_dir, exist_ok=True)
                        split_files.append(os.path.basename(rel))
                        offs = list(range(0, size, ROMFS_PART))
                        all_match = all(
                            os.path.isfile(os.path.join(parts_dir, str(k)))
                            and os.path.getsize(os.path.join(parts_dir, str(k))) == min(ROMFS_PART, size - off)
                            for k, off in enumerate(offs)
                        )
                        if all_match:
                            copied_bytes += size
                            self._set_step("export", "running",
                                           f"Verified split {os.path.basename(rel)} ({format_bytes(copied_bytes)} / {format_bytes(total_copy)})",
                                           10 + (copied_bytes / total_copy) * 88)
                            continue
                        with open(src, "rb") as fin:
                            for k, off in enumerate(offs):
                                part_len = min(ROMFS_PART, size - off)
                                part_dst = os.path.join(parts_dir, str(k))
                                rem = part_len
                                with open(part_dst, "wb") as fout:
                                    while rem > 0:
                                        if self.cancel_event.is_set():
                                            raise InterruptedError("Build cancelled by user.")
                                        chunk = fin.read(min(buf_sz, rem))
                                        if not chunk:
                                            break
                                        fout.write(chunk)
                                        rem -= len(chunk)
                                        copied_bytes += len(chunk)
                                        self._set_step(
                                            "export", "running",
                                            f"FAT32-splitting {os.path.basename(rel)} part {k + 1}/{len(offs)} "
                                            f"({format_bytes(copied_bytes)} / {format_bytes(total_copy)})",
                                            10 + (copied_bytes / total_copy) * 88,
                                        )

            # Write a friendly README inside the output folder
            readme_out = os.path.join(out_dir, "HOW-TO-INSTALL-ON-SWITCH.txt")
            with open(readme_out, "w", encoding="utf-8", newline="\n") as f:
                f.write(
                    "Persona 3 Reload on Switch 1 (Ounce2NX) - Install Steps\n"
                    "=======================================================\n\n"
                    "1. Copy the `switch/`" + (" and `atmosphere/`" if cheats_bid else "")
                    + " folder(s) from this directory\n"
                    "   straight to the ROOT of your Switch SD card (merge if asked).\n"
                    + (
                        "   (All >=4 GiB files were already split into FAT32-safe .o2n-parts!)\n\n"
                        if export_mode == "full" else
                        "   (Note: Generated-files-only mode was selected — also copy your dump's\n"
                        "    exefs/ and romfs/ into switch/ounce2nx/games/p3r/updates/262144/,\n"
                        "    keeping our updated __chunks and pakchunk6-Sage.pak.)\n\n"
                    )
                    + "2. On your Switch, open DBI (or TinWoo/Awoo) and install:\n"
                    "   sdmc:/switch/ounce2nx/install/Persona 3 Reload.nsp\n\n"
                    "3. Launch Persona 3 Reload from the Switch HOME menu!\n"
                    "   - First launch loads shaders (~15-20s), then enters the game.\n"
                    "   - Overclocking required (sys-clk) for smooth 30 FPS at crisp 720p TAAU:\n"
                    "     * Handheld (battery): CPU 1224 MHz, GPU 614 MHz (Mariko/OLED/Lite; V1 Erista: 460 MHz on battery or 614 MHz charging), MEM 1600 MHz\n"
                    "     * Charging / Docked:  CPU 1581 MHz, GPU 614 MHz (locked 30 FPS) or 768 MHz (near-native 720p), MEM 1600 MHz\n"
                    + (
                        f"   - Optional EdiZon Cheats installed for Build ID {cheats_bid} (all OFF by default).\n"
                        if cheats_bid else ""
                    )
                )

            self._set_step(
                "export", "done",
                f"Ready in {out_dir}"
                + (f" ({len(split_files)} large files FAT32-split)" if split_files else " (generated files only)"),
                100,
            )

            with self.lock:
                self.state["status"] = "done"
                self.state["overall_pct"] = 100.0
                self.state["summary"] = {
                    "output_dir": out_dir,
                    "export_mode": export_mode,
                    "shaders_extracted": extracted_count,
                    "shaders_compiled": compiled_count,
                    "pack_size": format_bytes(pack_size),
                    "nsp_name": "Persona 3 Reload.nsp",
                    "cheats_bid": cheats_bid,
                    "split_files": split_files,
                }
        except InterruptedError as e:
            with self.lock:
                self.state["status"] = "cancelled"
                self.state["error"] = str(e)
            self.log(str(e), level="warn")
        except Exception as e:
            err_msg = redact_text(str(e), self.secret_key)
            with self.lock:
                self.state["status"] = "error"
                self.state["error"] = err_msg
                cur = self.state["current_step"]
                for s in self.state["steps"]:
                    if s["id"] == cur and s["status"] == "running":
                        s["status"] = "error"
                        s["detail"] = err_msg
            self.log(f"ERROR: {err_msg}", level="error")
        finally:
            # Restore original local.ini (or clean temporary one)
            try:
                if orig_local_ini is not None:
                    with open(local_ini_path, "wb") as f:
                        f.write(orig_local_ini)
                elif os.path.isfile(local_ini_path):
                    os.remove(local_ini_path)
            except OSError:
                pass
            self.secret_key = ""
            with self.lock:
                self.running = False


# ---------------------------------------------------------------------------
# Embedded Single-Page Web UI (Zero External CDN / Zero Dependencies)
# ---------------------------------------------------------------------------

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ounce2NX — Persona 3 Reload Setup Wizard</title>
<style>
  :root {
    --bg: #0b1220;
    --panel: #121c2e;
    --panel2: #17233a;
    --border: #253657;
    --accent: #38bdf8;
    --accent2: #2563eb;
    --accent-glow: rgba(56, 189, 248, 0.25);
    --text: #f1f5f9;
    --muted: #94a3b8;
    --ok: #22c55e;
    --ok-bg: rgba(34, 197, 94, 0.12);
    --warn: #f59e0b;
    --warn-bg: rgba(245, 158, 11, 0.12);
    --err: #ef4444;
    --err-bg: rgba(239, 68, 68, 0.12);
    --radius: 14px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: radial-gradient(circle at top right, #16294a 0%, var(--bg) 52%);
    color: var(--text);
    min-height: 100vh;
    line-height: 1.5;
  }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  .wrap { max-width: 900px; margin: 0 auto; padding: 28px 20px 64px; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    gap: 16px; margin-bottom: 24px; flex-wrap: wrap;
  }
  .brand h1 { margin: 0; font-size: 1.55rem; letter-spacing: -0.02em; }
  .brand h1 span { color: var(--accent); }
  .brand p { margin: 4px 0 0; color: var(--muted); font-size: 0.92rem; }
  .pill {
    display: inline-flex; align-items: center; gap: 7px;
    padding: 6px 12px; border-radius: 999px; font-size: 0.82rem; font-weight: 600;
    background: var(--panel); border: 1px solid var(--border); color: var(--muted);
  }
  .pill.ok { color: #86efac; border-color: rgba(34,197,94,0.4); background: var(--ok-bg); }
  .pill.err { color: #fca5a5; border-color: rgba(239,68,68,0.4); background: var(--err-bg); }
  .stepper {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 24px;
  }
  .step-tab {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; display: flex; align-items: center; gap: 10px;
    cursor: pointer; transition: 0.15s ease; color: var(--muted);
  }
  .step-tab.active {
    border-color: var(--accent); background: rgba(56, 189, 248, 0.1); color: var(--text);
    box-shadow: 0 0 0 3px var(--accent-glow);
  }
  .step-tab.done { border-color: rgba(34, 197, 94, 0.45); color: #bbf7d0; }
  .step-num {
    width: 26px; height: 26px; border-radius: 50%; flex-shrink: 0;
    display: grid; place-items: center; font-weight: 700; font-size: 0.85rem;
    background: var(--panel2); border: 1px solid var(--border);
  }
  .step-tab.active .step-num { background: var(--accent); color: #041322; border-color: var(--accent); }
  .step-tab.done .step-num { background: var(--ok); color: #052e16; border-color: var(--ok); }
  .step-title { font-size: 0.88rem; font-weight: 600; }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius);
    padding: 20px 22px; margin-bottom: 16px;
  }
  .card h2 { margin: 0 0 6px; font-size: 1.12rem; }
  .card h3 { margin: 0 0 8px; font-size: 0.98rem; }
  .sub { margin: 0 0 14px; color: var(--muted); font-size: 0.9rem; }
  .field { margin-bottom: 16px; }
  .field:last-child { margin-bottom: 0; }
  .field-head {
    display: flex; justify-content: space-between; align-items: baseline; gap: 8px;
    margin-bottom: 6px; flex-wrap: wrap;
  }
  label { font-weight: 600; font-size: 0.92rem; }
  .hint { color: var(--muted); font-size: 0.82rem; }
  .row { display: flex; gap: 8px; align-items: center; }
  input[type="text"], input[type="password"], input[type="number"] {
    width: 100%; padding: 10px 12px; border-radius: 10px;
    border: 1px solid var(--border); background: #0a101d; color: var(--text);
    font-size: 0.92rem; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    outline: none; transition: border-color 0.15s;
  }
  input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-glow); }
  .btn {
    padding: 10px 16px; border-radius: 10px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--text); font-weight: 600; font-size: 0.88rem;
    cursor: pointer; white-space: nowrap; transition: 0.15s; display: inline-flex;
    align-items: center; gap: 6px;
  }
  .btn:hover:not(:disabled) { border-color: var(--accent); background: #1d2f4d; }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn.primary {
    background: linear-gradient(135deg, #38bdf8, #2563eb); color: #fff; border: none;
    padding: 12px 22px; font-size: 0.95rem;
  }
  .btn.primary:hover:not(:disabled) { filter: brightness(1.08); }
  .btn.danger { background: rgba(239,68,68,0.16); border-color: rgba(239,68,68,0.45); color: #fca5a5; }
  .btn.sm { padding: 7px 11px; font-size: 0.82rem; }
  .status-msg {
    margin-top: 7px; font-size: 0.84rem; padding: 7px 10px; border-radius: 8px; display: none;
  }
  .status-msg.show { display: block; }
  .status-msg.ok { background: var(--ok-bg); color: #86efac; border: 1px solid rgba(34,197,94,0.3); }
  .status-msg.warn { background: var(--warn-bg); color: #fde68a; border: 1px solid rgba(245,158,11,0.3); }
  .status-msg.err { background: var(--err-bg); color: #fca5a5; border: 1px solid rgba(239,68,68,0.3); }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  @media (max-width: 720px) { .stepper, .grid2 { grid-template-columns: 1fr; } }
  .choice {
    border: 1px solid var(--border); border-radius: 12px; padding: 14px; cursor: pointer;
    background: #0e1626; transition: 0.15s; display: flex; gap: 10px; align-items: flex-start;
  }
  .choice.selected { border-color: var(--accent); background: rgba(56,189,248,0.09); }
  .choice input { margin-top: 3px; accent-color: var(--accent); }
  .toggle-row {
    display: flex; justify-content: space-between; align-items: center; gap: 12px;
    padding: 12px 0; border-bottom: 1px solid rgba(37,54,87,0.6);
  }
  .toggle-row:last-child { border-bottom: none; padding-bottom: 0; }
  .toggle-row input[type="checkbox"] { width: 20px; height: 20px; accent-color: var(--accent); cursor: pointer; }
  .actions { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: 20px; flex-wrap: wrap; }
  .hidden { display: none !important; }
  .progress-bar {
    height: 12px; background: #0a101d; border-radius: 999px; overflow: hidden;
    border: 1px solid var(--border); margin: 10px 0 18px;
  }
  .progress-fill {
    height: 100%; width: 0%; background: linear-gradient(90deg, #38bdf8, #3b82f6, #22c55e);
    transition: width 0.25s ease;
  }
  .timeline { display: flex; flex-direction: column; gap: 10px; }
  .tl-item {
    display: flex; align-items: center; gap: 12px; padding: 12px 14px;
    border-radius: 11px; background: #0d1525; border: 1px solid var(--border);
  }
  .tl-item.running { border-color: var(--accent); background: rgba(56,189,248,0.08); }
  .tl-item.done { border-color: rgba(34,197,94,0.4); }
  .tl-item.error { border-color: rgba(239,68,68,0.5); background: var(--err-bg); }
  .tl-badge {
    width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center;
    font-size: 0.85rem; font-weight: 700; flex-shrink: 0; background: var(--panel2);
  }
  .tl-item.done .tl-badge { background: var(--ok); color: #052e16; }
  .tl-item.running .tl-badge { background: var(--accent); color: #041322; }
  .tl-item.error .tl-badge { background: var(--err); color: #fff; }
  .tl-body { flex: 1; min-width: 0; }
  .tl-title { font-weight: 600; font-size: 0.92rem; }
  .tl-detail { color: var(--muted); font-size: 0.82rem; word-break: break-word; }
  .tl-pct { font-size: 0.82rem; font-weight: 600; color: var(--accent); }
  .log-box {
    background: #060a13; border: 1px solid var(--border); border-radius: 10px;
    padding: 12px; max-height: 260px; overflow-y: auto; font-size: 0.78rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: #cbd5e1;
    white-space: pre-wrap; word-break: break-word; margin-top: 10px;
  }
  .log-err { color: #fca5a5; }
  .log-warn { color: #fde68a; }
  .checklist { list-style: none; padding: 0; margin: 10px 0 0; }
  .checklist li {
    padding: 12px 14px; border-radius: 10px; background: #0d1525;
    border: 1px solid var(--border); margin-bottom: 10px;
  }
  .checklist li strong { color: var(--accent); }
  .privacy-box {
    background: rgba(34,197,94,0.08); border: 1px solid rgba(34,197,94,0.3);
    border-radius: 10px; padding: 10px 13px; font-size: 0.84rem; color: #bbf7d0;
    margin-bottom: 16px;
  }
  /* File Browser Modal */
  .modal-bg {
    position: fixed; inset: 0; background: rgba(2,6,23,0.78);
    display: grid; place-items: center; padding: 16px; z-index: 99;
  }
  .modal {
    width: 100%; max-width: 680px; max-height: 84vh; display: flex; flex-direction: column;
    background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
    overflow: hidden; box-shadow: 0 24px 60px rgba(0,0,0,0.6);
  }
  .modal-head {
    padding: 14px 18px; border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
  }
  .modal-shortcuts {
    padding: 10px 18px; display: flex; gap: 8px; flex-wrap: wrap;
    border-bottom: 1px solid var(--border); background: #0e1626;
  }
  .modal-path {
    padding: 8px 18px; font-family: ui-monospace, monospace; font-size: 0.82rem;
    color: var(--accent); background: #09101d; border-bottom: 1px solid var(--border);
    overflow-x: auto; white-space: nowrap;
  }
  .modal-list { overflow-y: auto; flex: 1; padding: 8px; }
  .fb-item {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 9px 12px; border-radius: 8px; cursor: pointer; font-size: 0.9rem;
  }
  .fb-item:hover { background: var(--panel2); }
  .fb-item.selected { background: rgba(56,189,248,0.18); border: 1px solid var(--accent); }
  .fb-name { display: flex; align-items: center; gap: 9px; overflow: hidden; text-overflow: ellipsis; }
  .fb-meta { color: var(--muted); font-size: 0.78rem; white-space: nowrap; }
  .modal-foot {
    padding: 12px 18px; border-top: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
  }
  .sys-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 8px; margin-top: 10px; }
  .sys-item {
    font-size: 0.82rem; padding: 8px 10px; border-radius: 8px; background: #0d1525;
    border: 1px solid var(--border); display: flex; justify-content: space-between; gap: 8px;
  }
  details summary { cursor: pointer; color: var(--muted); font-size: 0.88rem; font-weight: 600; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1><span>Ounce2NX</span> · Persona 3 Reload Setup Wizard</h1>
      <p>Beginner-friendly Switch 1 builder — no terminal commands needed.</p>
    </div>
    <div style="display:flex; gap:8px; align-items:center;">
      <span id="toolkitPill" class="pill">Checking tools…</span>
      <button class="btn sm" onclick="shutdownWizard()" title="Close the local wizard server">Exit</button>
    </div>
  </header>

  <div class="stepper">
    <div id="tab1" class="step-tab active" onclick="goStep(1)">
      <div class="step-num">1</div><div class="step-title">Your Files</div>
    </div>
    <div id="tab2" class="step-tab" onclick="goStep(2)">
      <div class="step-num">2</div><div class="step-title">Options</div>
    </div>
    <div id="tab3" class="step-tab" onclick="goStep(3)">
      <div class="step-num">3</div><div class="step-title">Build</div>
    </div>
    <div id="tab4" class="step-tab" onclick="goStep(4)">
      <div class="step-num">4</div><div class="step-title">Install on Switch</div>
    </div>
  </div>

  <!-- STEP 1: FILES -->
  <section id="step1">
    <div class="privacy-box">
      <strong>100% Local &amp; Private:</strong> Everything runs right on your PC. Your UE4 encryption key stays in memory only and is never written to disk or logs.
    </div>

    <div id="toolkitWarn" class="card hidden" style="border-color: rgba(239,68,68,0.5);">
      <h3 style="color:#fca5a5;">Some Ounce2NX components are missing</h3>
      <p class="sub">If you cloned the repository from source, download the prebuilt <strong>Ounce2NX-P3R-Setup-Wizard</strong> release bundle from GitHub Releases so everything comes prebuilt.</p>
      <div id="sysChecks" class="sys-grid"></div>
    </div>

    <div class="card">
      <h2>1. Your Persona 3 Reload Dump (v1.03 / Update 262144)</h2>
      <p class="sub">Pick either your unpacked dump folder (containing <code>exefs/</code> and <code>romfs/</code>) or a <code>.nup</code> dump file.</p>
      <div class="field">
        <div class="row">
          <input id="dumpPath" type="text" placeholder="/path/to/p3r-dump  or  Persona3Reload.nup" onchange="validateDump()">
          <button class="btn" onclick="openBrowser('dumpPath', 'any', 'Select your P3R dump folder or .nup file')">Browse…</button>
        </div>
        <div id="dumpStatus" class="status-msg"></div>
      </div>
    </div>

    <div class="card">
      <h2>2. Your Switch Console Keys (<code>prod.keys</code>)</h2>
      <p class="sub">Needed to package the installable <code>Persona 3 Reload.nsp</code> launcher for your Switch 1.</p>
      <div class="field">
        <div class="row">
          <input id="prodKeys" type="text" placeholder="~/.switch/prod.keys" onchange="validateProdKeys()">
          <button class="btn" onclick="openBrowser('prodKeys', 'file', 'Select your Switch prod.keys file')">Browse…</button>
        </div>
        <div id="prodStatus" class="status-msg"></div>
      </div>
    </div>

    <div class="card">
      <h2>3. UE4 Archive Tools (<code>repak</code> &amp; <code>retoc</code>)</h2>
      <p class="sub">Download the Linux x86_64 release of both open-source tools below. You can pick the downloaded <code>.tar.xz</code> / <code>.zip</code> file directly — the wizard unpacks it for you automatically!</p>

      <div class="grid2">
        <div class="field">
          <div class="field-head">
            <label for="repakPath">repak</label>
            <a class="hint" href="https://github.com/trumank/repak/releases" target="_blank" rel="noopener">Download repak (Linux x86_64) ↗</a>
          </div>
          <div class="row">
            <input id="repakPath" type="text" placeholder="repak or repak_cli-...tar.xz" onchange="validateTool('repak')">
            <button class="btn sm" onclick="openBrowser('repakPath', 'file', 'Select repak binary or downloaded .tar.xz/.zip')">Browse…</button>
          </div>
          <div id="repakStatus" class="status-msg"></div>
        </div>

        <div class="field">
          <div class="field-head">
            <label for="retocPath">retoc</label>
            <a class="hint" href="https://github.com/trumank/retoc/releases" target="_blank" rel="noopener">Download retoc (Linux x86_64) ↗</a>
          </div>
          <div class="row">
            <input id="retocPath" type="text" placeholder="retoc or retoc_cli-...tar.xz" onchange="validateTool('retoc')">
            <button class="btn sm" onclick="openBrowser('retocPath', 'file', 'Select retoc binary or downloaded .tar.xz/.zip')">Browse…</button>
          </div>
          <div id="retocStatus" class="status-msg"></div>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>4. Your UE4 Encryption Key</h2>
      <p class="sub">64-character hex key (with or without <code>0x</code>) used locally by <code>repak</code> and <code>retoc</code> to unpack your dump's shaders and config files.</p>
      <div class="field">
        <div class="row">
          <input id="aesKey" type="password" autocomplete="off" spellcheck="false" placeholder="0x... (64 hex characters)" oninput="validateKeyFormat()">
          <button class="btn sm" type="button" onclick="toggleKeyVis()">Show</button>
          <button id="testKeyBtn" class="btn sm" type="button" onclick="testAesKey()">Test Key</button>
        </div>
        <div id="keyStatus" class="status-msg"></div>
      </div>
    </div>

    <details class="card">
      <summary>Bundled Ounce2NX Toolkit Status</summary>
      <div id="sysChecksAll" class="sys-grid"></div>
    </details>

    <div class="actions">
      <span class="hint" id="step1Hint">Fill in the 4 cards above to continue.</span>
      <button id="next1Btn" class="btn primary" onclick="continueToOptions()">Continue to Options →</button>
    </div>
  </section>

  <!-- STEP 2: OPTIONS -->
  <section id="step2" class="hidden">
    <div class="card">
      <h2>Where should the Switch files go?</h2>
      <p class="sub">Choose an empty output folder (or select your plugged-in Switch SD card root directly to avoid copying 22 GiB twice).</p>
      <div class="field">
        <div class="row">
          <input id="outputDir" type="text">
          <button class="btn" onclick="openBrowser('outputDir', 'dir', 'Choose output folder (or mounted SD card root)')">Browse…</button>
        </div>
      </div>

      <div class="grid2" style="margin-top: 14px;">
        <label id="modeFullCard" class="choice selected" onclick="selectExportMode('full')">
          <input type="radio" name="exportMode" value="full" checked>
          <div>
            <strong>Ready-to-Copy SD Card Folder (Recommended)</strong>
            <div class="hint" style="margin-top:4px;">Copies everything into one drag-and-drop folder and automatically splits &ge;4 GiB game files for FAT32 SD cards.</div>
          </div>
        </label>
        <label id="modeGenCard" class="choice" onclick="selectExportMode('generated_only')">
          <input type="radio" name="exportMode" value="generated_only">
          <div>
            <strong>Generated Files Only (~150 MiB)</strong>
            <div class="hint" style="margin-top:4px;">Saves disk space by outputting only <code>shaders.pack</code>, <code>pakchunk6-Sage.pak</code>, <code>__chunks</code>, <code>game.ini</code>, and the <code>.nsp</code>.</div>
          </div>
        </label>
      </div>
    </div>

    <div class="card">
      <h2>Optional Extras</h2>
      <div class="field">
        <div class="field-head">
          <label for="iconPath">Custom HOME Menu Icon (optional)</label>
          <span class="hint">Any JPG or PNG — auto-cropped to 256×256 for Switch HOME</span>
        </div>
        <div class="row">
          <input id="iconPath" type="text" placeholder="Leave blank for default icon">
          <button class="btn sm" onclick="openBrowser('iconPath', 'file', 'Choose a PNG or JPG image for the Switch HOME icon')">Browse…</button>
        </div>
      </div>

      <div class="toggle-row">
        <div>
          <strong>Include EdiZon Cheats (12 verified cheats)</strong>
          <div class="hint">All cheats start OFF by default in <code>toggles.txt</code>. Toggle anytime in EdiZon Overlay or Breeze.</div>
        </div>
        <input id="includeCheats" type="checkbox" checked>
      </div>

      <div class="toggle-row">
        <div>
          <strong>Show bottom Ounce2NX banner overlay in-game</strong>
          <div class="hint">Keep OFF for a clean full-screen game view. You can also toggle it anytime in <code>Ounce2NX.nro</code>.</div>
        </div>
        <input id="showOverlay" type="checkbox">
      </div>

      <div class="toggle-row">
        <div>
          <strong>CPU Threads for Shader Compilation</strong>
          <div class="hint">More threads finish faster. Safe default leaves 2 threads free so your PC stays responsive.</div>
        </div>
        <input id="threads" type="number" min="1" max="64" style="width:90px; text-align:center;">
      </div>
    </div>

    <div class="actions">
      <button class="btn" onclick="goStep(1)">← Back</button>
      <button id="startBuildBtn" class="btn primary" onclick="startBuild()">Start Build for Switch 1 ▶</button>
    </div>
  </section>

  <!-- STEP 3: BUILD -->
  <section id="step3" class="hidden">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:baseline; gap:12px; flex-wrap:wrap;">
        <h2 id="buildHeading">Building Persona 3 Reload for Switch 1…</h2>
        <span id="buildEta" class="hint" style="font-weight:600; color:var(--accent);"></span>
      </div>
      <p class="sub" id="buildSub">Shader compilation takes ~10–30 minutes depending on your CPU. You can safely stop and resume later without losing progress.</p>

      <div class="progress-bar"><div id="overallFill" class="progress-fill"></div></div>

      <div id="buildErrBox" class="status-msg err" style="margin-bottom:14px;"></div>

      <div id="timeline" class="timeline"></div>

      <details style="margin-top:16px;">
        <summary>Live Build Log (keys redacted)</summary>
        <div id="logBox" class="log-box"></div>
      </details>

      <div class="actions">
        <button id="stopBtn" class="btn danger" onclick="stopBuild()">Stop Build</button>
        <div style="display:flex; gap:10px;">
          <button id="retryBtn" class="btn hidden" onclick="goStep(1)">← Fix Settings &amp; Resume</button>
          <button id="viewDoneBtn" class="btn primary hidden" onclick="goStep(4)">See Switch Install Steps →</button>
        </div>
      </div>
    </div>
  </section>

  <!-- STEP 4: DONE -->
  <section id="step4" class="hidden">
    <div class="card" style="border-color: rgba(34,197,94,0.5);">
      <h2 style="color:#86efac;">All Done! Your Switch 1 Files Are Ready</h2>
      <p class="sub" id="doneSummary">Everything built cleanly and verified.</p>
      <div class="row" style="margin-bottom:14px;">
        <input id="doneOutPath" type="text" readonly>
        <button class="btn" onclick="openOutputFolder()">Open Folder</button>
      </div>

      <h3>Follow these 3 simple steps on your Switch:</h3>
      <ol class="checklist">
        <li>
          <strong>Step 1 — Copy to your Switch SD Card:</strong><br>
          Open the output folder above and copy the <code>switch/</code> (and <code>atmosphere/</code> if cheats were enabled) folder straight to the <strong>root of your Switch SD card</strong>. Merge folders if asked.<br>
          <span id="doneSplitNote" class="hint"></span>
        </li>
        <li>
          <strong>Step 2 — Install the Title (NSP):</strong><br>
          Insert the SD card into your Switch, open <strong>DBI</strong> (or TinWoo/Awoo), browse to <code>sdmc:/switch/ounce2nx/install/Persona 3 Reload.nsp</code>, and install it.
        </li>
        <li>
          <strong>Step 3 — Launch &amp; Play!</strong><br>
          Start <strong>Persona 3 Reload</strong> from your Switch HOME menu! First boot loads the shader pack (~15–20 seconds).<br>
          <span class="hint"><strong>Overclocking required (<code>sys-clk</code>):</strong><br>
          • <strong>Handheld (on battery):</strong> CPU <code>1224 MHz</code>, GPU <code>614 MHz</code> (Mariko/OLED/Lite; V1 Erista: <code>460 MHz</code> on battery or <code>614 MHz</code> charging), MEM <code>1600 MHz</code>.<br>
          • <strong>Charging / Docked:</strong> CPU <code>1581 MHz</code>, GPU <code>614 MHz</code> (locked 30 FPS) or <code>768 MHz</code> (near-native 720p), MEM <code>1600 MHz</code>.</span>
        </li>
      </ol>

      <div class="actions">
        <button class="btn" onclick="goStep(1)">Build Again / Change Options</button>
        <button class="btn primary" onclick="shutdownWizard()">Finish &amp; Close Wizard</button>
      </div>
    </div>
  </section>
</div>

<!-- FILE BROWSER MODAL -->
<div id="fbModal" class="modal-bg hidden">
  <div class="modal">
    <div class="modal-head">
      <strong id="fbTitle">Select File or Folder</strong>
      <button class="btn sm" onclick="closeBrowser()">✕</button>
    </div>
    <div id="fbShortcuts" class="modal-shortcuts"></div>
    <div id="fbPath" class="modal-path"></div>
    <div id="fbList" class="modal-list"></div>
    <div class="modal-foot">
      <span id="fbHint" class="hint">Click a folder to open it, or select and confirm.</span>
      <div style="display:flex; gap:8px;">
        <button class="btn sm" onclick="closeBrowser()">Cancel</button>
        <button id="fbChooseBtn" class="btn primary sm" onclick="confirmBrowser()">Select</button>
      </div>
    </div>
  </div>
</div>

<script>
const TOKEN = __SESSION_TOKEN__;
let curStep = 1;
let pollTimer = null;
let toolkitReady = false;
let fbTarget = "";
let fbMode = "any"; // file | dir | any
let fbCurDir = "";
let fbSelected = "";
let fbShortcuts = [];

async function api(path, body = null) {
  const opts = {
    method: body ? "POST" : "GET",
    headers: { "X-O2N-Token": TOKEN, "Content-Type": "application/json" }
  };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  return await res.json();
}

function setStatus(id, kind, text) {
  const el = document.getElementById(id);
  el.className = "status-msg show " + kind;
  el.textContent = text;
}

function goStep(n) {
  curStep = n;
  for (let i = 1; i <= 4; i++) {
    document.getElementById("step" + i).classList.toggle("hidden", i !== n);
    document.getElementById("tab" + i).classList.toggle("active", i === n);
  }
}

function selectExportMode(mode) {
  document.querySelectorAll('input[name="exportMode"]').forEach(r => r.checked = (r.value === mode));
  document.getElementById("modeFullCard").classList.toggle("selected", mode === "full");
  document.getElementById("modeGenCard").classList.toggle("selected", mode === "generated_only");
}

function toggleKeyVis() {
  const el = document.getElementById("aesKey");
  el.type = (el.type === "password") ? "text" : "password";
}

function validateKeyFormat() {
  const v = document.getElementById("aesKey").value.trim().replace(/^0x/i, "");
  if (!v) { document.getElementById("keyStatus").className = "status-msg"; return false; }
  if (/^[0-9a-fA-F]{64}$/.test(v)) {
    setStatus("keyStatus", "ok", "Format looks good (64 hex characters). Click 'Test Key' to verify against your dump.");
    return true;
  }
  setStatus("keyStatus", "warn", `Currently ${v.length} characters — UE4 AES keys must be exactly 64 hex characters (0-9, A-F).`);
  return false;
}

async function validateDump() {
  const p = document.getElementById("dumpPath").value;
  if (!p.trim()) return false;
  const r = await api("/api/validate_dump", { path: p });
  if (r.path) document.getElementById("dumpPath").value = r.path;
  setStatus("dumpStatus", r.ok ? "ok" : "err", r.message);
  return !!r.ok;
}

async function validateProdKeys() {
  const p = document.getElementById("prodKeys").value;
  if (!p.trim()) return false;
  const r = await api("/api/validate_keys", { path: p });
  if (r.path) document.getElementById("prodKeys").value = r.path;
  setStatus("prodStatus", r.ok ? "ok" : "err", r.message);
  return !!r.ok;
}

async function validateTool(name) {
  const inp = document.getElementById(name + "Path");
  if (!inp.value.trim()) return false;
  setStatus(name + "Status", "warn", `Checking ${name}…`);
  const r = await api("/api/prepare_tool", { tool: name, path: inp.value });
  if (r.path) inp.value = r.path;
  setStatus(name + "Status", r.ok ? "ok" : "err", r.message);
  return !!r.ok;
}

async function continueToOptions() {
  const hint = document.getElementById("step1Hint");
  hint.textContent = "Checking your selections…";
  const okDump = await validateDump();
  const okKeys = await validateProdKeys();
  const okRepak = await validateTool("repak");
  const okRetoc = await validateTool("retoc");
  const okAes = validateKeyFormat();
  const missing = [];
  if (!okDump) missing.push("Game Dump");
  if (!okKeys) missing.push("prod.keys");
  if (!okRepak) missing.push("repak");
  if (!okRetoc) missing.push("retoc");
  if (!okAes) missing.push("UE4 AES Key");
  if (missing.length) {
    hint.style.color = "#fca5a5";
    hint.textContent = "Please complete: " + missing.join(", ") + ".";
    return;
  }
  hint.style.color = "#86efac";
  hint.textContent = "All inputs look good!";
  document.getElementById("tab1").classList.add("done");
  goStep(2);
}

async function testAesKey() {
  const key = document.getElementById("aesKey").value;
  const dump = document.getElementById("dumpPath").value;
  const repak = document.getElementById("repakPath").value;
  setStatus("keyStatus", "warn", "Testing key against pakchunk0-Sage.pak…");
  const r = await api("/api/test_key", { aes_key: key, dump_path: dump, repak: repak });
  setStatus("keyStatus", r.ok ? "ok" : "err", r.message);
}

async function init() {
  const d = await api("/api/init");
  toolkitReady = d.toolkit.ready;
  const pill = document.getElementById("toolkitPill");
  pill.textContent = toolkitReady ? "✓ Ounce2NX Toolkit Ready" : "⚠ Missing Toolkit Files";
  pill.className = "pill " + (toolkitReady ? "ok" : "err");

  const renderChecks = (elId) => {
    const el = document.getElementById(elId);
    el.innerHTML = d.toolkit.checks.map(c =>
      `<div class="sys-item"><span>${c.ok ? "✅" : (c.required ? "❌" : "⚠️")} ${c.label}</span><span class="hint">${c.detail}</span></div>`
    ).join("");
  };
  renderChecks("sysChecks");
  renderChecks("sysChecksAll");
  if (!toolkitReady) document.getElementById("toolkitWarn").classList.remove("hidden");

  if (!d.toolkit.cheats_supported) {
    document.getElementById("includeCheats").checked = false;
    document.getElementById("includeCheats").disabled = true;
  }

  document.getElementById("outputDir").value = d.defaults.output_dir;
  document.getElementById("threads").value = d.defaults.threads;
  fbShortcuts = d.shortcuts || [];

  if (d.detected.prod_keys) {
    document.getElementById("prodKeys").value = d.detected.prod_keys;
    validateProdKeys();
  }
  if (d.detected.repak) {
    document.getElementById("repakPath").value = d.detected.repak;
    validateTool("repak");
  }
  if (d.detected.retoc) {
    document.getElementById("retocPath").value = d.detected.retoc;
    validateTool("retoc");
  }
  pollStatus();
}

// --- File Browser Modal ---
async function openBrowser(targetId, mode, title) {
  fbTarget = targetId;
  fbMode = mode;
  fbSelected = "";
  document.getElementById("fbTitle").textContent = title;
  document.getElementById("fbShortcuts").innerHTML = fbShortcuts.map(s =>
    `<button class="btn sm" onclick="loadDir(${JSON.stringify(s.path)})">${s.label}</button>`
  ).join("");
  document.getElementById("fbModal").classList.remove("hidden");
  const cur = document.getElementById(targetId).value.trim();
  await loadDir(cur || (fbShortcuts[0] ? fbShortcuts[0].path : "/"));
}

function closeBrowser() {
  document.getElementById("fbModal").classList.add("hidden");
}

async function loadDir(path) {
  const r = await api("/api/browse", { path: path });
  if (!r.ok) return;
  fbCurDir = r.dir;
  fbSelected = (fbMode === "dir" || fbMode === "any") ? r.dir : "";
  document.getElementById("fbPath").textContent = r.dir;
  const list = document.getElementById("fbList");
  let html = "";
  if (r.parent) {
    html += `<div class="fb-item" onclick="loadDir(${JSON.stringify(r.parent)})"><div class="fb-name">⬆️ <strong>.. (Parent folder)</strong></div><span class="fb-meta">Folder</span></div>`;
  }
  for (const e of r.entries) {
    const icon = e.is_dir ? "📁" : "📄";
    const meta = e.is_dir ? "Folder" : e.size_str;
    if (e.is_dir) {
      html += `<div class="fb-item" ondblclick="loadDir(${JSON.stringify(e.path)})" onclick="selectEntry(this, ${JSON.stringify(e.path)}, true)">
        <div class="fb-name">${icon} ${escapeHtml(e.name)}</div>
        <div style="display:flex; gap:8px; align-items:center;">
          <span class="fb-meta">${meta}</span>
          <button class="btn sm" onclick="event.stopPropagation(); loadDir(${JSON.stringify(e.path)})">Open</button>
        </div>
      </div>`;
    } else if (fbMode !== "dir") {
      html += `<div class="fb-item" ondblclick="pickImmediate(${JSON.stringify(e.path)})" onclick="selectEntry(this, ${JSON.stringify(e.path)}, false)">
        <div class="fb-name">${icon} ${escapeHtml(e.name)}</div>
        <span class="fb-meta">${meta}</span>
      </div>`;
    }
  }
  if (!r.entries.length) {
    html += `<div class="hint" style="padding:18px; text-align:center;">(Empty folder)</div>`;
  }
  list.innerHTML = html;
  updateBrowserBtn();
}

function selectEntry(el, path, isDir) {
  document.querySelectorAll("#fbList .fb-item").forEach(x => x.classList.remove("selected"));
  el.classList.add("selected");
  fbSelected = path;
  updateBrowserBtn();
}

function pickImmediate(path) {
  fbSelected = path;
  confirmBrowser();
}

function updateBrowserBtn() {
  const btn = document.getElementById("fbChooseBtn");
  const chosen = fbSelected || (fbMode !== "file" ? fbCurDir : "");
  btn.disabled = !chosen;
  btn.textContent = chosen ? "Select" : "Choose a file";
}

function confirmBrowser() {
  const chosen = fbSelected || (fbMode !== "file" ? fbCurDir : "");
  if (!chosen) return;
  document.getElementById(fbTarget).value = chosen;
  closeBrowser();
  if (fbTarget === "dumpPath") validateDump();
  else if (fbTarget === "prodKeys") validateProdKeys();
  else if (fbTarget === "repakPath") validateTool("repak");
  else if (fbTarget === "retocPath") validateTool("retoc");
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

// --- Build Execution & Live Polling ---
async function startBuild() {
  const mode = document.querySelector('input[name="exportMode"]:checked').value;
  const payload = {
    dump_path: document.getElementById("dumpPath").value,
    prod_keys: document.getElementById("prodKeys").value,
    repak: document.getElementById("repakPath").value,
    retoc: document.getElementById("retocPath").value,
    aes_key: document.getElementById("aesKey").value,
    output_dir: document.getElementById("outputDir").value,
    export_mode: mode,
    icon_path: document.getElementById("iconPath").value,
    include_cheats: document.getElementById("includeCheats").checked,
    show_overlay: document.getElementById("showOverlay").checked,
    threads: parseInt(document.getElementById("threads").value || "4", 10),
  };
  const r = await api("/api/start", payload);
  if (!r.ok) {
    alert(r.message || "Could not start build.");
    return;
  }
  goStep(3);
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(pollStatus, 900);
  pollStatus();
}

async function stopBuild() {
  await api("/api/stop", {});
}

async function pollStatus() {
  const st = await api("/api/status");
  if (st.status === "idle") return;

  document.getElementById("overallFill").style.width = st.overall_pct + "%";
  document.getElementById("buildEta").textContent = st.eta || (st.status === "running" ? `${st.overall_pct}%` : "");

  const tl = document.getElementById("timeline");
  tl.innerHTML = st.steps.map((s, i) => {
    const icon = s.status === "done" ? "✓" : (s.status === "error" ? "!" : (i + 1));
    const pctStr = s.status === "running" && s.pct > 0 ? `${Math.round(s.pct)}%` : (s.status === "done" ? "Done" : "");
    return `<div class="tl-item ${s.status}">
      <div class="tl-badge">${icon}</div>
      <div class="tl-body">
        <div class="tl-title">${escapeHtml(s.title)}</div>
        <div class="tl-detail">${escapeHtml(s.detail || (s.status === "pending" ? "Waiting…" : ""))}</div>
      </div>
      <div class="tl-pct">${pctStr}</div>
    </div>`;
  }).join("");

  const lb = document.getElementById("logBox");
  const atBottom = lb.scrollHeight - lb.scrollTop - lb.clientHeight < 40;
  lb.innerHTML = st.logs.map(l => {
    const cls = l.level === "error" ? "log-err" : (l.level === "warn" ? "log-warn" : "");
    return `<div class="${cls}">[${l.ts}] ${escapeHtml(l.text)}</div>`;
  }).join("");
  if (atBottom) lb.scrollTop = lb.scrollHeight;

  const errBox = document.getElementById("buildErrBox");
  if (st.status === "error" || st.status === "cancelled") {
    errBox.textContent = st.error || "Build stopped.";
    errBox.className = "status-msg show err";
    document.getElementById("buildHeading").textContent = st.status === "cancelled" ? "Build Paused / Stopped" : "Build Paused Due to an Error";
    document.getElementById("stopBtn").classList.add("hidden");
    document.getElementById("retryBtn").classList.remove("hidden");
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  } else if (st.status === "done") {
    errBox.className = "status-msg";
    document.getElementById("buildHeading").textContent = "Build Complete!";
    document.getElementById("stopBtn").classList.add("hidden");
    document.getElementById("retryBtn").classList.add("hidden");
    document.getElementById("viewDoneBtn").classList.remove("hidden");
    document.getElementById("tab3").classList.add("done");
    document.getElementById("tab4").classList.add("done");

    const sum = st.summary || {};
    document.getElementById("doneOutPath").value = sum.output_dir || st.output_dir;
    document.getElementById("doneSummary").textContent =
      `Compiled ${sum.shaders_compiled || 0} / ${sum.shaders_extracted || 0} Switch 1 shaders (${sum.pack_size || ""}), verified pakchunk6-Sage.pak, and built ${sum.nsp_name || "Persona 3 Reload.nsp"}` +
      (sum.cheats_bid ? ` + 12 EdiZon cheats (${sum.cheats_bid}).` : ".");
    document.getElementById("doneSplitNote").textContent =
      (sum.split_files && sum.split_files.length)
        ? `All large files (${sum.split_files.join(", ")}) were automatically split into FAT32-safe .o2n-parts folders!`
        : (sum.export_mode === "generated_only"
            ? "Generated-files-only mode: also copy your dump's exefs/ and romfs/ to updates/262144/, keeping our updated __chunks and pakchunk6-Sage.pak."
            : "");

    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (curStep === 3) goStep(4);
  } else if (st.status === "running") {
    errBox.className = "status-msg";
    document.getElementById("stopBtn").classList.remove("hidden");
    document.getElementById("retryBtn").classList.add("hidden");
    document.getElementById("viewDoneBtn").classList.add("hidden");
  }
}

async function openOutputFolder() {
  await api("/api/open_folder", { path: document.getElementById("doneOutPath").value });
}

async function shutdownWizard() {
  if (confirm("Close the Ounce2NX Persona 3 Reload Setup Wizard?")) {
    await api("/api/shutdown", {});
    document.body.innerHTML = `<div style="max-width:520px;margin:100px auto;text-align:center;font-family:sans-serif;color:#e2e8f0;">
      <h2>Wizard Closed</h2><p style="color:#94a3b8;">You can safely close this browser tab now.</p></div>`;
  }
}

init();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# HTTP Server
# ---------------------------------------------------------------------------

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_handler(runner: WizardRunner, shutdown_cb):
    html_bytes = HTML_TEMPLATE.replace("__SESSION_TOKEN__", json.dumps(SESSION_TOKEN)).encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return  # Keep terminal clean

        def _send_json(self, data: dict, status: int = 200) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_token(self) -> bool:
            if self.headers.get("X-O2N-Token") != SESSION_TOKEN:
                self._send_json({"ok": False, "message": "Invalid session token."}, status=403)
                return False
            return True

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0") or "0")
            if n <= 0 or n > 1_000_000:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if not self._check_token():
                return

            if parsed.path == "/api/init":
                home = os.path.expanduser("~")
                shortcuts = [{"label": "Home", "path": home}]
                for sub in ("Downloads", "Desktop", "Documents"):
                    p = os.path.join(home, sub)
                    if os.path.isdir(p):
                        shortcuts.append({"label": sub, "path": p})
                if os.path.isdir("/mnt/c/Users"):
                    shortcuts.append({"label": "Windows C:\\Users", "path": "/mnt/c/Users"})
                shortcuts.append({"label": "Root /", "path": "/"})
                self._send_json({
                    "ok": True,
                    "wsl": is_wsl(),
                    "toolkit": check_toolkit_status(),
                    "shortcuts": shortcuts,
                    "defaults": {
                        "output_dir": default_output_dir(),
                        "work_dir": runner.work_dir,
                        "threads": max(1, (os.cpu_count() or 4) - 2),
                    },
                    "detected": {
                        "prod_keys": auto_detect_prod_keys(),
                        "repak": auto_detect_tool("repak", runner.work_dir),
                        "retoc": auto_detect_tool("retoc", runner.work_dir),
                    },
                })
                return

            if parsed.path == "/api/status":
                self._send_json(runner.snapshot())
                return

            self._send_json({"ok": False, "message": "Not found"}, status=404)

        def do_POST(self):
            if not self._check_token():
                return
            parsed = urllib.parse.urlparse(self.path)
            body = self._read_json()

            if parsed.path == "/api/browse":
                raw = normalize_user_path(body.get("path", "")) or os.path.expanduser("~")
                if os.path.isfile(raw):
                    raw = os.path.dirname(raw)
                if not os.path.isdir(raw):
                    raw = os.path.expanduser("~")
                entries = []
                try:
                    with os.scandir(raw) as it:
                        for ent in it:
                            if ent.name.startswith(".") and ent.name not in (".switch",):
                                continue
                            try:
                                is_d = ent.is_dir()
                                sz = 0 if is_d else ent.stat().st_size
                                entries.append({
                                    "name": ent.name,
                                    "path": os.path.join(raw, ent.name),
                                    "is_dir": is_d,
                                    "size_str": "" if is_d else format_bytes(sz),
                                })
                            except OSError:
                                continue
                except OSError as e:
                    self._send_json({"ok": False, "message": str(e)})
                    return
                entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
                parent = os.path.dirname(raw) if raw != os.path.dirname(raw) else ""
                self._send_json({"ok": True, "dir": raw, "parent": parent, "entries": entries[:500]})
                return

            if parsed.path == "/api/validate_dump":
                self._send_json(resolve_dump_input(body.get("path", "")))
                return

            if parsed.path == "/api/validate_keys":
                self._send_json(validate_prod_keys(body.get("path", "")))
                return

            if parsed.path == "/api/prepare_tool":
                tool = body.get("tool", "")
                if tool not in ("repak", "retoc"):
                    self._send_json({"ok": False, "message": "Unknown tool."})
                    return
                self._send_json(prepare_ue4_tool(body.get("path", ""), tool, runner.work_dir))
                return

            if parsed.path == "/api/test_key":
                key_hex = sanitize_key(body.get("aes_key", ""))
                if not is_valid_aes_key(key_hex):
                    self._send_json({"ok": False, "message": "Key must be 64 hexadecimal characters (0-9, A-F)."})
                    return
                dump_info = resolve_dump_input(body.get("dump_path", ""))
                if not dump_info["ok"]:
                    self._send_json({"ok": False, "message": "Pick a valid dump folder first so we can test the key."})
                    return
                if dump_info["kind"] == "nup":
                    self._send_json({"ok": True, "message": "Key format is valid (will be tested once the .nup is extracted)."})
                    return
                repak_info = prepare_ue4_tool(body.get("repak", ""), "repak", runner.work_dir)
                if not repak_info["ok"]:
                    self._send_json({"ok": False, "message": "Pick a valid repak tool first so we can test the key."})
                    return
                pak0 = os.path.join(dump_info["paks"], "pakchunk0-Sage.pak")
                try:
                    r = subprocess.run(
                        [repak_info["path"], "-a", key_hex, "list", pak0],
                        capture_output=True, text=True, timeout=20,
                    )
                    if r.returncode == 0 and "BaseScalability.ini" in r.stdout:
                        self._send_json({"ok": True, "message": "Key verified against your dump's pakchunk0-Sage.pak!"})
                    else:
                        self._send_json({"ok": False, "message": "Key did not decrypt pakchunk0-Sage.pak — double-check all 64 characters."})
                except Exception as e:
                    self._send_json({"ok": False, "message": f"Key test failed: {redact_text(str(e), key_hex)}"})
                return

            if parsed.path == "/api/start":
                ok, msg = runner.start(body)
                self._send_json({"ok": ok, "message": msg})
                return

            if parsed.path == "/api/stop":
                runner.stop()
                self._send_json({"ok": True})
                return

            if parsed.path == "/api/open_folder":
                p = normalize_user_path(body.get("path", ""))
                if p and os.path.isdir(p):
                    try:
                        if is_wsl() and shutil.which("explorer.exe") and shutil.which("wslpath"):
                            win_p = subprocess.check_output(["wslpath", "-w", p], text=True).strip()
                            subprocess.Popen(["explorer.exe", win_p])
                        elif shutil.which("xdg-open"):
                            subprocess.Popen(["xdg-open", p])
                    except Exception:
                        pass
                self._send_json({"ok": True})
                return

            if parsed.path == "/api/shutdown":
                runner.stop()
                self._send_json({"ok": True})
                threading.Thread(target=shutdown_cb, daemon=True).start()
                return

            self._send_json({"ok": False, "message": "Not found"}, status=404)

    return Handler


def open_browser_url(url: str) -> None:
    if is_wsl():
        for cmd in (["cmd.exe", "/c", "start", "", url], ["wslview", url]):
            if shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                except OSError:
                    pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description="Ounce2NX Persona 3 Reload beginner setup wizard")
    ap.add_argument("--port", type=int, default=0, help="Local port (0 = auto)")
    ap.add_argument("--work-dir", default=default_work_dir(), help="Working directory for resumable shader builds")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser")
    args = ap.parse_args()

    runner = WizardRunner(os.path.abspath(os.path.expanduser(args.work_dir)))
    srv_holder: list[ThreadingHTTPServer] = []

    def do_shutdown():
        time.sleep(0.25)
        if srv_holder:
            srv_holder[0].shutdown()

    handler_cls = make_handler(runner, do_shutdown)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), handler_cls)
    srv_holder.append(srv)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    print("=" * 64, flush=True)
    print(" Ounce2NX — Persona 3 Reload Beginner Setup Wizard", flush=True)
    print(f" Open in your browser: {url}", flush=True)
    print(" Press Ctrl+C (or click Exit in the browser) to close.", flush=True)
    print("=" * 64, flush=True)

    if not args.no_browser:
        threading.Timer(0.4, open_browser_url, args=(url,)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nClosing wizard...", flush=True)
    finally:
        runner.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
