#!/usr/bin/env python3
"""Scan unpacked UE4.27 Switch 2 files for LSLGS NVN2 shaders into an Ounce2NX extract dir.

Clean-room helper: contains no encryption keys or archive decryption code.
First unpack your own game dump's archives with standard upstream UE4 tools
(e.g. `repak` for `.pak` files and `retoc` for `.utoc`/`.ucas` IoStore bundles),
then point this script at the unpacked folder(s) to populate an Ounce2NX shader
extract directory ready for `tools/shaders/o2n_shbuild.py` and `o2n_shpack.py`.
"""

import argparse
import collections
import concurrent.futures as cf
import hashlib
import os
import struct
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools", "shaders"))
import o2n_shextract as shx  # noqa: E402

CTL_MAGIC = bytes.fromhex("34127698")
KEY_CTL = 0x48
STAGES = ("vs", "hs", "ds", "gs", "ps", "cs")
SPH_STAGE = {1: "vs", 2: "hs", 3: "ds", 4: "gs", 5: "ps"}
TAKEN = set(STAGES)
TAG_LSLGS = b"LSLGS"


def shader_key(ctl: bytes, code: bytes) -> str:
    head = bytes(ctl[:0x30]) + bytes(4) + bytes(ctl[0x34:KEY_CTL])
    return hashlib.sha256(head + bytes(code)).hexdigest()[:16]


def nvn2_stage(ctl: bytes, code: bytes):
    if len(ctl) > 0x56 and ctl[0x56] in (5, 6, 7, 8):
        return {5: "cs", 6: "ts", 7: "ms", 8: "rt"}[ctl[0x56]]
    if len(code) < 4:
        return None
    w = struct.unpack_from("<I", code, 0)[0]
    if (w >> 10) & 0xF == 0 and w & 0x1F == 1:
        return "vs"
    return SPH_STAGE.get((w >> 10) & 0xF)


class Collector:
    def __init__(self):
        self.items = {}
        self.skipped = collections.Counter()

    def add(self, label: str, ctl: bytes, code: bytes):
        if len(ctl) < KEY_CTL or ctl[:4] != CTL_MAGIC or ctl[4:8] != b"\xc9\0\0\0":
            self.skipped["bad_ctl"] += 1
            return
        st = nvn2_stage(ctl, code)
        if st not in TAKEN:
            self.skipped[st or "unknown"] += 1
            return
        k = shader_key(ctl, code)
        if k not in self.items:
            self.items[k] = (st, bytes(ctl), bytes(code), label)


def scan_lslgs_bytes(data: bytes, label: str, col: Collector) -> int:
    pos = 0
    found = 0
    while True:
        p = data.find(TAG_LSLGS, pos)
        if p < 0:
            break
        matched = False
        for delta in (1, 0, 2, 3):
            cs = p - delta
            if cs < 4:
                continue
            (clen,) = struct.unpack_from("<I", data, cs - 4)
            end = cs + clen
            if clen < 16 or clen > 2_000_000 or end + 5 > len(data):
                continue
            ulen, freq = struct.unpack_from("<IB", data, end)
            if freq > 8 or ulen < clen or ulen > 4_000_000:
                continue
            raw = data[cs:end]
            try:
                dec = raw if clen == ulen else shx.lz4_block(raw, ulen)
                if len(dec) == ulen and dec.startswith(TAG_LSLGS):
                    shx.lslgsc_shader(dec, f"{label}@{cs}", col)
                    found += 1
                    pos = end + 5
                    matched = True
                    break
            except Exception:
                pass
        if not matched:
            pos = p + 5
    return found


def scan_file(path: str, base: str):
    col = Collector()
    rel = os.path.relpath(path, base) if base else os.path.basename(path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return col
    if TAG_LSLGS in data:
        scan_lslgs_bytes(data, rel, col)
    return col


def collect_files(inputs: list[str]) -> list[tuple[str, str]]:
    files = []
    for inp in inputs:
        if os.path.isfile(inp):
            files.append((inp, os.path.dirname(inp)))
        elif os.path.isdir(inp):
            for dp, _, fs in os.walk(inp):
                for fn in sorted(fs):
                    files.append((os.path.join(dp, fn), inp))
        else:
            sys.exit(f"Input path not found: {inp}")
    return files


def write_extract_dir(out_dir: str, items: dict, part_name: str | None = None) -> tuple[int, int]:
    """Write or incrementally append shaders in Ounce2NX o2n_shextract.py layout:
      - parts/<part_name>.bin (concatenated ctl + code blobs)
      - shaders.tsv (7 columns: key, stage, part, offset, control, code, source)
      - programs.tsv (header if absent)
    """
    os.makedirs(out_dir, exist_ok=True)
    parts_dir = os.path.join(out_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)

    tsv_path = os.path.join(out_dir, "shaders.tsv")
    existing = {}
    if os.path.isfile(tsv_path):
        with open(tsv_path, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 7 and parts[0] != "key":
                    existing[parts[0]] = parts

    new_items = [(k, items[k]) for k in sorted(items) if k not in existing]
    added = len(new_items)

    if new_items:
        if not part_name:
            idx = 0
            while os.path.exists(os.path.join(parts_dir, f"ue4_{idx}.bin")):
                idx += 1
            part_name = f"ue4_{idx}.bin"
        part_path = os.path.join(parts_dir, part_name)
        offset = 0
        with open(part_path, "wb") as pf:
            for k, (st, ctl, code, label) in new_items:
                pf.write(ctl)
                pf.write(code)
                existing[k] = [k, st, part_name, str(offset), str(len(ctl)), str(len(code)), label]
                offset += len(ctl) + len(code)

    with open(tsv_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("key\tstage\tpart\toffset\tcontrol\tcode\tsource\n")
        for k in sorted(existing):
            f.write("\t".join(existing[k]) + "\n")

    prog_path = os.path.join(out_dir, "programs.tsv")
    if not os.path.isfile(prog_path):
        with open(prog_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("vs\ths\tds\tgs\tps\n")

    return added, len(existing)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs", nargs="+", help="Unpacked file(s) or folder(s) to scan for LSLGS shaders")
    ap.add_argument("-o", "--out", required=True, help="Output Ounce2NX shader extract directory")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 4, help="Worker threads")
    ap.add_argument("--part-name", help="Optional part file name inside <out>/parts/ (default: auto ue4_<n>.bin)")
    args = ap.parse_args()

    files = collect_files(args.inputs)
    merged = {}
    stage_counts = collections.Counter()

    with cf.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futs = [pool.submit(scan_file, p, b) for p, b in files]
        for fut in cf.as_completed(futs):
            col = fut.result()
            for k, val in col.items.items():
                if k not in merged:
                    merged[k] = val
                    stage_counts[val[0]] += 1

    added, total = write_extract_dir(args.out, merged, part_name=args.part_name)
    summary = ", ".join(f"{st}={stage_counts[st]}" for st in STAGES if stage_counts[st])
    print(f"Scanned {len(files)} file(s): found {len(merged)} unique shaders ({summary or 'none'})")
    print(f"Wrote {args.out}/shaders.tsv (+{added} new, {total} total)")


if __name__ == "__main__":
    main()
