#!/usr/bin/env bash
# Builds dist/Ounce2NX-x86_64.AppImage: the desktop app with everything it
# needs on a Linux computer, for the commit checked out here (docs/gui.md,
# "AppImage"):
#
#   usr/bin/ounce2nx-gui (+ resources/, engine/)   the app, SDL2 built in;
#                                                  resources/licenses: the
#                                                  licence texts of all this
#                                                  (scripts/collect-licenses.py)
#   usr/share/ounce2nx/source/                     the AppImage runtime's
#                                                  source and libfuse's
#   usr/share/ounce2nx/payload/
#     payload.json                                 the commit, a SHA-256 each
#     source.zip                                   git archive of the commit
#     ounce2nx-toolkit-linux-x86_64.zip            its prebuilt tools
#                                                  (scripts/build-toolkit.py)
#     hacbrewpack-source-<commit>.zip              hacBrewPack's source (GPL-2.0)
#     python/                                      Python with the extractor's
#                                                  packages (without dbm and
#                                                  tkinter)
#
# At its first start the app installs the payload into its data folder
# (tools/engine/o2n_fetch.py bundled): nothing runs from the AppImage's own
# folder afterwards, which goes away when it closes.
#
# usage: scripts/build-appimage.sh [--toolkit DIR] [--out DIR] [--allow-libs]
#   --toolkit   where build-toolkit.py wrote the toolkit (default dist/)
#   --allow-libs  skip the check that the app runs on Ubuntu 22.04 and newer
#               (a local test only)
#
# Needs git, cmake, ninja, a C++ compiler, curl, squashfs-tools (mksquashfs)
# and the development files SDL2 needs for X11, Wayland and OpenGL (Ubuntu:
# see .github/workflows/release.yml). Build a release's on Ubuntu 22.04.
# Environment: O2N_APPIMAGE_REPO (owner/repo; default the origin remote or
# GITHUB_REPOSITORY), O2N_APPIMAGE_REF (default the branch or tag).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Pinned downloads (a SHA-256 each).
PY_REL=20261026
PY_NAME="cpython-3.12.16+$PY_REL"
PY_FILE="$PY_NAME-x86_64-unknown-linux-gnu-install_only.tar.gz"
PY_SHA=6a79e922e50006b601f29e688407659da1c2b86ebcd4e9c7254cf234be8b89de
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_REL/${PY_FILE//+/%2B}"
RT_TAG=20251108
RT_SHA=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
RT_URL="https://github.com/AppImage/type2-runtime/releases/download/$RT_TAG/runtime-x86_64"
# The AppImage runtime's source (the commit of its tag), and libfuse's, which
# it links (LGPL-2.1): carried in the AppImage, to rebuild the runtime.
RT_COMMIT=dd6cebedcbddde9c82f89b011e8e1d40b6e43868
FUSE_FILE=fuse-3.15.0.tar.xz
FUSE_SHA=70589cfd5e1cff7ccd6ac91c86c01be340b227285c5e200baa284e401eea2ca0
FUSE_URL="https://github.com/libfuse/libfuse/releases/download/fuse-3.15.0/$FUSE_FILE"

TOOLKIT_DIR="$ROOT/dist"
OUT="$ROOT/dist"
ALLOW_LIBS=0
while [ $# -gt 0 ]; do
    case "$1" in
        --toolkit) TOOLKIT_DIR="$(cd "$2" && pwd)"; shift 2 ;;
        --out) mkdir -p "$2"; OUT="$(cd "$2" && pwd)"; shift 2 ;;
        --allow-libs) ALLOW_LIBS=1; shift ;;
        *) echo "usage: $0 [--toolkit DIR] [--out DIR] [--allow-libs]" >&2; exit 2 ;;
    esac
done

fail() {
    echo "build-appimage: $*" >&2
    exit 1
}
for t in git cmake ninja curl mksquashfs sha256sum python3; do
    command -v "$t" >/dev/null 2>&1 || fail "$t is required"
done
[ "$(uname -m)" = x86_64 ] || fail "x86-64 only so far"

COMMIT="$(git rev-parse HEAD)"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "build-appimage: warning: the tree has changes; the payload holds commit ${COMMIT:0:12} only" >&2
fi
REPO_NAME="${O2N_APPIMAGE_REPO:-${GITHUB_REPOSITORY:-}}"
if [ -z "$REPO_NAME" ]; then
    REPO_NAME="$(git remote get-url origin 2>/dev/null | sed -E 's#.*github\.com[:/]##; s#\.git$##' || true)"
fi
[[ "$REPO_NAME" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || fail "no owner/repo (set O2N_APPIMAGE_REPO)"
REF="${O2N_APPIMAGE_REF:-$(git symbolic-ref --quiet --short HEAD 2>/dev/null || git describe --tags --exact-match 2>/dev/null || echo "$COMMIT")}"

TK="$TOOLKIT_DIR/ounce2nx-toolkit-linux-x86_64.zip"
[ -f "$TK" ] || fail "$TK is missing (scripts/build-toolkit.py)"
HBP="$(ls "$TOOLKIT_DIR"/hacbrewpack-source-*.zip 2>/dev/null | head -n 1)"
[ -n "$HBP" ] || fail "no hacbrewpack-source-*.zip in $TOOLKIT_DIR (scripts/build-toolkit.py)"
python3 -I - "$TK" "$COMMIT" <<'EOF' || fail "the toolkit is not of commit ${COMMIT:0:12}"
import json, sys, zipfile
m = json.loads(zipfile.ZipFile(sys.argv[1]).read("manifest.json"))
sys.exit(0 if m.get("commit") == sys.argv[2] and m.get("os") == "linux" else 1)
EOF

WORK="$ROOT/build/appimage"
CACHE="$ROOT/build/appimage-cache"
APPDIR="$WORK/AppDir"
mkdir -p "$CACHE"
rm -rf "${WORK:?}"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/ounce2nx/payload"

fetch() { # <url> <file> <sha256>
    if [ ! -f "$CACHE/$2" ] || [ "$(sha256sum "$CACHE/$2" | cut -c1-64)" != "$3" ]; then
        curl -fsSL -A "generic-client" -o "$CACHE/$2.part" "$1"
        mv -f "$CACHE/$2.part" "$CACHE/$2"
    fi
    [ "$(sha256sum "$CACHE/$2" | cut -c1-64)" = "$3" ] || fail "$2 does not match its SHA-256"
}

# --- the app, with SDL2 built in ------------------------------------------------
./scripts/fetch-borealis.sh >/dev/null
./scripts/fetch-pfd.sh >/dev/null
./scripts/fetch-fonts.sh >/dev/null
# borealis's own SDL2 (a submodule at the commit borealis names).
git -C external/borealis submodule update --init --depth 1 library/lib/extern/SDL
GUI="$ROOT/build/gui-appimage"
# The app plays no sound (borealis starts no SDL audio).
cmake -S src/gui -B "$GUI" -G Ninja -DCMAKE_BUILD_TYPE=Release -DO2N_GUI_SYSTEM_SDL2=OFF \
    -DSDL_AUDIO=OFF >/dev/null
ninja -C "$GUI" ounce2nx-gui
# An SDL2 without these opens no window: each needs its development files.
cfg="$(find "$GUI" -name SDL_config.h -path '*include*' | head -n 1)"
[ -n "$cfg" ] || fail "SDL2's SDL_config.h was not generated"
for d in SDL_VIDEO_DRIVER_X11 SDL_VIDEO_DRIVER_WAYLAND SDL_VIDEO_OPENGL SDL_VIDEO_OPENGL_EGL; do
    grep -Eq "^#define $d 1" "$cfg" || fail "SDL2 was built without $d (install its development files)"
done
if [ "$ALLOW_LIBS" = 0 ]; then
    python3 -I scripts/build-toolkit.py --check "$GUI/ounce2nx-gui"
fi
cp "$GUI/ounce2nx-gui" "$APPDIR/usr/bin/"
cp -r "$GUI/resources" "$GUI/engine" "$APPDIR/usr/bin/"

# --- the payload --------------------------------------------------------------
PAY="$APPDIR/usr/share/ounce2nx/payload"
fetch "$PY_URL" "$PY_FILE" "$PY_SHA"
tar -xzf "$CACHE/$PY_FILE" -C "$PAY"
[ -x "$PAY/python/bin/python3" ] || fail "the Python archive holds no python/bin/python3"
"$PAY/python/bin/python3" -I -m pip install --quiet --no-cache-dir --disable-pip-version-check \
    --only-binary=:all: -r tools/shaders/requirements.txt
"$PAY/python/bin/python3" -I -c 'import lz4.block
try:
    from compression import zstd
except ImportError:
    from backports import zstd' || fail "the extractor's packages do not import"
find "$PAY/python" -name __pycache__ -type d -prune -exec rm -rf {} +
# Unused, and left out for their licences: dbm (Berkeley DB asks for the
# source of every program that uses it) and tkinter with Tcl/Tk and IDLE.
PYL="$PAY/python/lib"
rm -f "${PYL:?}"/python3.12/lib-dynload/_dbm.cpython-312-x86_64-linux-gnu.so \
    "${PYL:?}"/python3.12/lib-dynload/_tkinter.cpython-312-x86_64-linux-gnu.so \
    "${PYL:?}/libtcl9.0.so" "${PYL:?}/libtcl9tk9.0.so" \
    "$PAY/python/bin/idle3" "$PAY/python/bin/idle3.12"
rm -rf "${PYL:?}/itcl4.3.8" "${PYL:?}/tcl9" "${PYL:?}/tcl9.0" "${PYL:?}/thread3.0.6" \
    "${PYL:?}/tk9.0" "${PYL:?}/python3.12/tkinter" "${PYL:?}/python3.12/idlelib" \
    "${PYL:?}/python3.12/turtledemo" "${PYL:?}/python3.12/turtle.py"
left="$(find "$PAY/python" \( -name '_dbm*' -o -name '_tkinter*' -o -name 'libtcl*' -o -name 'libtk*' \) -print)"
[ -z "$left" ] || fail "Python still holds $left"
# The licence texts cover these packages only (scripts/collect-licenses.py).
for d in "$PYL"/python3.12/site-packages/*.dist-info; do
    case "$(basename "$d")" in
        pip-*|lz4-*|backports_zstd-*) ;;
        *) fail "Python holds $(basename "$d"), which scripts/collect-licenses.py does not list" ;;
    esac
done
grep -Fq "$PY_NAME-" third_party/licenses/README.md ||
    fail "third_party/licenses/python is not from $PY_NAME"
# The licences of what the AppImage carries besides the app's own.
python3 -I scripts/collect-licenses.py gui appimage --gui-build "$GUI" \
    --out "$APPDIR/usr/bin/resources/licenses"

# The AppImage runtime's source and libfuse's.
SRC="$APPDIR/usr/share/ounce2nx/source"
mkdir -p "$SRC"
fetch "$FUSE_URL" "$FUSE_FILE" "$FUSE_SHA"
cp "$CACHE/$FUSE_FILE" "$SRC/"
RT_SRC="$CACHE/type2-runtime"
if [ ! -d "$RT_SRC/.git" ]; then
    git clone --quiet https://github.com/AppImage/type2-runtime "$RT_SRC"
fi
git -C "$RT_SRC" fetch --quiet origin "$RT_COMMIT"
git -C "$RT_SRC" archive --format=tar.gz --prefix="type2-runtime-$RT_TAG/" \
    -o "$SRC/type2-runtime-$RT_TAG.tar.gz" "$RT_COMMIT"
cat > "$SRC/README.txt" <<EOF
The AppImage runtime, the program at the start of this AppImage, is
type2-runtime $RT_TAG (commit $RT_COMMIT) with libfuse 3.15.0 linked in.
libfuse is under the LGPL-2.1 (usr/bin/resources/licenses/libfuse.txt).

  type2-runtime-$RT_TAG.tar.gz   the runtime's source and its build scripts
                                 (scripts/build-runtime.sh); it patches libfuse
                                 with patches/libfuse/mount.c.diff
  $FUSE_FILE              libfuse's source, the archive those scripts
                                 download (SHA-256 $FUSE_SHA)
EOF

git archive --format=zip --prefix="${REPO_NAME#*/}-$COMMIT/" -o "$PAY/source.zip" "$COMMIT"
cp "$TK" "$PAY/"
cp "$HBP" "$PAY/"
python3 -I - "$PAY" "$REPO_NAME" "$REF" "$COMMIT" "$PY_NAME" "$(basename "$TK")" "$(basename "$HBP")" <<'EOF'
import hashlib, json, os, sys
pay, repo, ref, commit, py, tk, hbp = sys.argv[1:8]
def sha(n):
    h = hashlib.sha256()
    with open(os.path.join(pay, n), "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
owner, name = repo.split("/")
doc = {"owner": owner, "repo": name, "ref": ref, "commit": commit, "python": py,
       "source": "source.zip", "source_sha256": sha("source.zip"),
       "toolkit": tk, "toolkit_sha256": sha(tk),
       "hacbrewpack_source": hbp, "hacbrewpack_source_sha256": sha(hbp)}
with open(os.path.join(pay, "payload.json"), "w") as f:
    json.dump(doc, f, indent=1)
EOF

# --- the AppImage -------------------------------------------------------------
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
# Starts the app. No library path is set: the programs it starts (zenity,
# gio, ffmpeg) are the system's own.
HERE="$(dirname "$(readlink -f "$0")")"
if [ "${1:-}" = "--p3r-wizard" ]; then
    shift
    DATA="${XDG_DATA_HOME:-$HOME/.local/share}/ounce2nx"
    PAY="$HERE/usr/share/ounce2nx/payload"
    PY0="$PAY/python/bin/python3"
    eval "$("$PY0" -I -X utf8 -c '
import json, shlex, subprocess, sys
out = subprocess.check_output(
    [sys.argv[1], "-I", "-X", "utf8", sys.argv[2], "bundled", sys.argv[3], sys.argv[4]],
    text=True,
)
for line in out.splitlines():
    d = json.loads(line)
    if d.get("t") == "result":
        print("CO=" + shlex.quote(d["data"]["dir"]))
        print("PY=" + shlex.quote(d["data"]["python"]))
' "$PY0" "$HERE/usr/bin/engine/o2n_fetch.py" "$PAY" "$DATA")"
    exec "$PY" -s -X utf8 "$CO/games/p3r/tools/p3r_wizard.py" "$@"
fi
exec "$HERE/usr/bin/ounce2nx-gui" "$@"
EOF
chmod 755 "$APPDIR/AppRun"
cat > "$APPDIR/ounce2nx.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Ounce2NX
Comment=Switch 2 games on a Switch 1
Exec=ounce2nx-gui
Icon=ounce2nx
Categories=Utility;
Terminal=false
EOF
if command -v magick >/dev/null 2>&1; then
    magick src/settings/icon.jpg "$APPDIR/ounce2nx.png"
elif command -v convert >/dev/null 2>&1; then
    convert src/settings/icon.jpg "$APPDIR/ounce2nx.png"
else
    cp src/settings/res/img/o2n_icon.png "$APPDIR/ounce2nx.png"
fi
ln -s ounce2nx.png "$APPDIR/.DirIcon"

fetch "$RT_URL" runtime-x86_64 "$RT_SHA"
mksquashfs "$APPDIR" "$WORK/app.squashfs" -all-root -noappend -comp zstd -quiet >/dev/null
mkdir -p "$OUT"
cat "$CACHE/runtime-x86_64" "$WORK/app.squashfs" > "$OUT/Ounce2NX-x86_64.AppImage.part"
chmod 755 "$OUT/Ounce2NX-x86_64.AppImage.part"
mv -f "$OUT/Ounce2NX-x86_64.AppImage.part" "$OUT/Ounce2NX-x86_64.AppImage"
echo "build-appimage: $OUT/Ounce2NX-x86_64.AppImage ($(du -m "$OUT/Ounce2NX-x86_64.AppImage" | cut -f1) MiB, commit ${COMMIT:0:12}, $REPO_NAME $REF)"
