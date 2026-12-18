#!/usr/bin/env bash
# Builds the self-contained beginner-friendly Persona 3 Reload Setup Wizard zip
# (Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip) from an already-built
# Ounce2NX-x86_64.AppImage, reusing its bundled Python 3.12 (with lz4 and
# backports.zstd), source archive, prebuilt toolkit and licence texts.
#
# usage: scripts/build-p3r-wizard.sh <Ounce2NX-x86_64.AppImage> [--out DIR]
set -euo pipefail

IMG="$(readlink -f "${1:?usage: $0 <AppImage> [--out DIR]}")"
shift
OUT="out"
while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT="$2"; shift 2 ;;
        *) echo "build-p3r-wizard: unknown option $1" >&2; exit 2 ;;
    esac
done
mkdir -p "$OUT"
OUT="$(readlink -f "$OUT")"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fail() {
    echo "build-p3r-wizard: FAIL: $*" >&2
    exit 1
}

cd "$WORK"
"$IMG" --appimage-extract >/dev/null || fail "could not extract $IMG"
R="$WORK/squashfs-root"
PAY="$R/usr/share/ounce2nx/payload"
[ -f "$PAY/payload.json" ] || fail "payload.json missing in AppImage"

STAGE="$WORK/Ounce2NX-P3R-Setup-Wizard"
mkdir -p "$STAGE/app" "$STAGE/licenses"

# Copy bundled Python 3.12 (already stripped of dbm/tkinter by build-appimage.sh)
cp -a "$PAY/python" "$STAGE/python"
PY="$STAGE/python/bin/python3"
[ -x "$PY" ] || fail "bundled python3 missing"

# Unpack source.zip (stripping top-level prefix) + toolkit zip into stage/app
"$PY" -I - "$PAY" "$STAGE/app" <<'EOF'
import json, os, stat, sys, zipfile

pay, app = sys.argv[1:3]
meta = json.load(open(os.path.join(pay, "payload.json"), encoding="utf-8"))

src_zip = os.path.join(pay, meta["source"])
with zipfile.ZipFile(src_zip, "r") as zf:
    for info in zf.infolist():
        parts = info.filename.split("/", 1)
        if len(parts) < 2 or not parts[1]:
            continue
        rel = parts[1]
        dst = os.path.join(app, *rel.split("/"))
        if info.is_dir():
            os.makedirs(dst, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with zf.open(info, "r") as src, open(dst, "wb") as out:
            out.write(src.read())
        mode = (info.external_attr >> 16) & 0o777
        if mode:
            os.chmod(dst, mode)

tk_zip = os.path.join(pay, meta["toolkit"])
with zipfile.ZipFile(tk_zip, "r") as zf:
    for info in zf.infolist():
        if info.filename == "manifest.json" or info.is_dir():
            continue
        dst = os.path.join(app, *info.filename.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with zf.open(info, "r") as src, open(dst, "wb") as out:
            out.write(src.read())
        mode = (info.external_attr >> 16) & 0o777
        if mode:
            os.chmod(dst, mode)
EOF

# Collect licence texts for everything carried in this zip
cp -a "$STAGE/app/build/licenses/." "$STAGE/licenses/"
if [ -d "$R/usr/bin/resources/licenses/python" ]; then
    cp -a "$R/usr/bin/resources/licenses/python" "$STAGE/licenses/python"
fi
for f in Ounce2NX.txt lz4-library.txt; do
    if [ -f "$R/usr/bin/resources/licenses/$f" ]; then
        cp "$R/usr/bin/resources/licenses/$f" "$STAGE/licenses/$f"
    fi
done

# Linux / SteamOS / WSL2 one-click launcher
cat > "$STAGE/Start-P3R-Wizard.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
unset PYTHONPATH PYTHONHOME DOTNET_ROOT
# Ensure executable bits even if unpacked by an archiver that dropped POSIX modes
chmod +x "$HERE"/python/bin/python3* "$HERE"/app/external/bin/* "$HERE"/app/external/xlate/o2n_xlate 2>/dev/null || true
# Prefer the real python3.12 binary over the python3 symlink (safe if unzipped in Windows Explorer)
PY="$HERE/python/bin/python3.12"
[ -x "$PY" ] || PY="$HERE/python/bin/python3"
exec "$PY" -s -X utf8 "$HERE/app/games/p3r/tools/p3r_wizard.py" "$@"
EOF
chmod 755 "$STAGE/Start-P3R-Wizard.sh"

# Windows (WSL2) double-click launcher (CRLF)
"$PY" -I - "$STAGE/Start-P3R-Wizard-Windows-WSL.bat" <<'EOF'
import sys
bat = """@echo off
cd /d "%~dp0"
title Ounce2NX - Persona 3 Reload Setup Wizard
echo Starting Ounce2NX Persona 3 Reload Setup Wizard via WSL2...
echo.
where wsl >nul 2>&1
if errorlevel 1 (
    echo WSL2 is not installed on this Windows PC yet.
    echo To install it once, open PowerShell as Administrator and run:
    echo     wsl --install -d Ubuntu
    echo Then restart your PC and double-click this file again!
    echo.
    pause
    exit /b 1
)
wsl.exe bash -c "bash ./Start-P3R-Wizard.sh"
if errorlevel 1 (
    echo.
    echo The wizard exited with an error. Press any key to close.
    pause
)
"""
with open(sys.argv[1], "wb") as f:
    f.write(bat.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
EOF

# Friendly quickstart note
cat > "$STAGE/START_HERE.txt" <<'EOF'
Ounce2NX — Persona 3 Reload Beginner Setup Wizard (Switch 1)
============================================================

1. Start the Setup Wizard:
   - On Linux / SteamOS:  Double-click or run  ./Start-P3R-Wizard.sh
   - On Windows (WSL2):   Double-click         Start-P3R-Wizard-Windows-WSL.bat

   Your web browser will open automatically with the step-by-step Setup Wizard.
   (Nothing needs to be installed — Python, .NET, o2n-uam, hacbrewpack, and
   the Ounce2NX Switch 1 runtime are already bundled in this folder.)

2. Have these 4 items of your own ready:
   - Your Switch 2 dump of Persona 3 Reload v1.03 (update 262144 folder or .nup)
   - Your Switch 1 console keys (prod.keys)
   - Upstream Linux x86_64 repak and retoc tools (download links are inside the wizard)
   - Your 64-character UE4 encryption key (kept in RAM only, never saved to disk)

3. Follow the 4 steps in your browser, then copy the finished SD_CARD_READY
   folder onto your Switch SD card and install Persona 3 Reload.nsp with DBI!

Licence notices for all bundled components are in the `licenses/` folder.
EOF

# Self-test the staged bundle in an isolated environment (no host Python / .NET / devkitPro)
mkdir -p "$WORK/testbin" "$WORK/testhome"
for u in bash sh env cat grep sed rm mktemp readlink dirname uname head openssl chmod; do
    p="$(command -v "$u" || true)"
    if [ -n "$p" ]; then ln -s "$p" "$WORK/testbin/$u"; fi
done
PATH="$WORK/testbin" HOME="$WORK/testhome" "$PY" -s - "$STAGE/Start-P3R-Wizard.sh" <<'EOF' || fail "self-test failed"
import json, re, subprocess, sys, urllib.request

p = subprocess.Popen(
    [sys.argv[1], "--no-browser", "--port", "0"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
)
url = None
for _ in range(40):
    ln = p.stdout.readline()
    m = re.search(r"(http://127\.0\.0\.1:\d+/)", ln)
    if m:
        url = m.group(1)
        break
assert url, "wizard did not start"
html = urllib.request.urlopen(url, timeout=5).read().decode("utf-8")
tok = re.search(r'const TOKEN = "([^"]+)"', html).group(1)
req = urllib.request.Request(url + "api/init", headers={"X-O2N-Token": tok})
init = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
assert init["ok"] and init["toolkit"]["ready"], f"toolkit not ready: {init['toolkit']}"
assert init["toolkit"]["cheats_supported"], "cheats metadata missing"
req_sd = urllib.request.Request(url + "api/shutdown", data=b"{}", method="POST",
                                headers={"X-O2N-Token": tok, "Content-Type": "application/json"})
urllib.request.urlopen(req_sd, timeout=5).read()
p.wait(timeout=5)
print("build-p3r-wizard: self-test OK (toolkit ready, cheats supported)")
EOF

# Create the release zip preserving POSIX permissions and symlinks cleanly
OUT_ZIP="$OUT/Ounce2NX-P3R-Setup-Wizard-linux-x86_64.zip"
rm -f "$OUT_ZIP.part"
"$PY" -I - "$WORK" "Ounce2NX-P3R-Setup-Wizard" "$OUT_ZIP.part" <<'EOF'
import os, stat, sys, zipfile

root, top, out_zip = sys.argv[1:4]
base = os.path.join(root, top)
with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
    for dp, dirs, files in os.walk(base):
        dirs.sort()
        files.sort()
        for name in dirs:
            full = os.path.join(dp, name)
            if os.path.islink(full):
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                zi = zipfile.ZipInfo(rel)
                zi.create_system = 3
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, os.readlink(full))
        for name in files:
            full = os.path.join(dp, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full):
                zi = zipfile.ZipInfo(rel)
                zi.create_system = 3
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, os.readlink(full))
            else:
                st = os.stat(full)
                zi = zipfile.ZipInfo.from_file(full, rel)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = 3
                zi.external_attr = (st.st_mode & 0o177777) << 16
                with open(full, "rb") as f:
                    zf.writestr(zi, f.read())
EOF
mv -f "$OUT_ZIP.part" "$OUT_ZIP"
echo "build-p3r-wizard: $OUT_ZIP ($(du -m "$OUT_ZIP" | cut -f1) MiB)"
