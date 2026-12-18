#!/usr/bin/env python3
"""Generate Atmosphère/EdiZon cheats for Persona 3 Reload (v1.03 / 262144) on Ounce2NX.

Because Ounce2NX wraps the Switch 2 executable inside its own Switch 1 NSO
(`build/o2n-game.nso`), Atmosphère `dmnt:cht` sees `o2n-game.nso` as `MAIN` and
uses its Build ID. This script automatically reads your compiled `o2n-game.nso`
Build ID and `g_b.dst` / `g_b.stack_mapped` offsets from `o2n-game.elf` to emit:
  - <BUILD_ID>.txt  (all 12 cheats / 27 toggleable entries)
  - toggles.txt     (all false by default so conflicting tiers never collide)

Copy both files to `sdmc:/atmosphere/contents/0100537DBA0B4000/cheats/`.
"""

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys

MAIN_REL_TO_DST = 0x20000


def fmt_hex(v: int) -> str:
    return f"{v & 0xFFFFFFFF:08X}"


def read_nso_build_id(nso_path: str) -> str:
    with open(nso_path, "rb") as f:
        hdr = f.read(0x60)
    if hdr[:4] != b"NSO0":
        sys.exit(f"Not an NSO0 file: {nso_path}")
    return hdr[0x40:0x48].hex().upper()


def find_readelf() -> str:
    for cand in ("aarch64-none-elf-readelf", "readelf"):
        if subprocess.run(["which", cand], capture_output=True).returncode == 0:
            return cand
    sys.exit("Neither aarch64-none-elf-readelf nor readelf found in PATH (pass --dst-off / --stack-off manually)")


def detect_gb_offsets(elf_path: str) -> tuple[int, int]:
    """Read g_b base address and struct Boot member offsets (dst, stack_mapped) from ELF + DWARF."""
    readelf = find_readelf()
    syms = subprocess.run([readelf, "-sW", elf_path], capture_output=True, text=True, check=True).stdout
    gb_addr = None
    for line in syms.splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[7] == "g_b":
            gb_addr = int(parts[1], 16)
            break
    if gb_addr is None:
        sys.exit(f"Could not find symbol `g_b` in {elf_path}")

    # Parse DWARF: find DW_TAG_typedef "Boot" -> DW_AT_type -> DW_TAG_structure_type members.
    dwarf = subprocess.run([readelf, "--debug-dump=info", elf_path], capture_output=True, text=True, check=True).stdout
    structs = {}  # struct_die_hex -> {member_name: offset}
    boot_type_die = None

    cur_tag = None
    cur_die = None
    cur_struct = None
    cur_struct_depth = None
    cur_name = None
    cur_type_ref = None

    for line in dwarf.splitlines():
        m_tag = re.match(r"\s*<(\d+)><([0-9a-f]+)>:\s+Abbrev Number:.*\(DW_TAG_(\w+)\)", line)
        if m_tag:
            depth, die, tag = int(m_tag.group(1)), m_tag.group(2), m_tag.group(3)
            if cur_tag == "typedef" and cur_name == "Boot" and cur_type_ref:
                boot_type_die = cur_type_ref
            if cur_struct is not None and depth <= cur_struct_depth:
                cur_struct = None
                cur_struct_depth = None
            cur_tag, cur_die, cur_name, cur_type_ref = tag, die, None, None
            if tag == "structure_type":
                cur_struct = die
                cur_struct_depth = depth
                structs[die] = {}
            continue

        if "DW_AT_name" in line:
            cur_name = line.rsplit(":", 1)[-1].strip()
        elif "DW_AT_type" in line:
            m_ref = re.search(r"<0x([0-9a-f]+)>", line)
            if m_ref:
                cur_type_ref = m_ref.group(1)
        elif cur_tag == "member" and cur_struct is not None and cur_name and "DW_AT_data_member_location" in line:
            val_str = line.rsplit(":", 1)[-1].strip()
            try:
                structs[cur_struct][cur_name] = int(val_str, 0)
            except ValueError:
                pass

    if cur_tag == "typedef" and cur_name == "Boot" and cur_type_ref:
        boot_type_die = cur_type_ref

    members = structs.get(boot_type_die, {})
    dst_mem = members.get("dst")
    stack_mem = members.get("stack_mapped")

    if dst_mem is None or stack_mem is None:
        sys.exit(f"Could not locate Boot.dst / Boot.stack_mapped in DWARF of {elf_path} (pass --dst-off / --stack-off)")
    return gb_addr + dst_mem, gb_addr + stack_mem


def generate_cheats(off_dst: int, off_stack_mapped: int) -> tuple[str, str]:
    def guard_open() -> list[str]:
        return [
            f"11050000 {fmt_hex(off_stack_mapped)} 00000001",
            f"58000000 {fmt_hex(off_dst)}",
            "C0860400 00000000 00000000",
        ]

    def guard_close() -> list[str]:
        return ["20000000", "20000000"]

    def emit_word_if_eq(main_off: int, expect_word: int, write_word: int) -> list[str]:
        rel = MAIN_REL_TO_DST + main_off
        return [
            f"54012000 {fmt_hex(rel)}",
            f"C0451400 {fmt_hex(expect_word)}",
            f"40030000 00000000 {fmt_hex(write_word)}",
            f"A4300200 {fmt_hex(rel)}",
            "20000000",
        ]

    def emit_word_anchored(main_off: int, anchor_off: int, anchor_word: int, write_word: int) -> list[str]:
        rel_a = MAIN_REL_TO_DST + anchor_off
        rel_t = MAIN_REL_TO_DST + main_off
        return [
            f"54012000 {fmt_hex(rel_a)}",
            f"C0451400 {fmt_hex(anchor_word)}",
            f"54012000 {fmt_hex(rel_t)}",
            f"C0461400 {fmt_hex(write_word)}",
            f"40030000 00000000 {fmt_hex(write_word)}",
            f"A4300200 {fmt_hex(rel_t)}",
            "20000000",
            "20000000",
        ]

    def emit_cave_lines(cave_neg: int, cave_words: list[int]) -> list[str]:
        lines = [f"98120100 00000000 {fmt_hex(cave_neg)}"]
        i = 0
        while i + 2 <= len(cave_words):
            lines.append(f"68021000 {fmt_hex(cave_words[i + 1])} {fmt_hex(cave_words[i])}")
            i += 2
        if i < len(cave_words):
            lines.append(f"64020000 00000000 {fmt_hex(cave_words[i])}")
        return lines

    def emit_cave_hook_if_eq(main_off: int, orig_word: int, b_word: int, cave_neg: int, cave_words: list[int]) -> list[str]:
        rel = MAIN_REL_TO_DST + main_off
        return (
            [f"54012000 {fmt_hex(rel)}", f"C0451400 {fmt_hex(orig_word)}"]
            + emit_cave_lines(cave_neg, cave_words)
            + [f"40030000 00000000 {fmt_hex(b_word)}", f"A4300200 {fmt_hex(rel)}", "20000000"]
        )

    def emit_cave_hook_anchored(main_off: int, anchor_off: int, anchor_word: int, b_word: int, cave_neg: int, cave_words: list[int]) -> list[str]:
        rel_a = MAIN_REL_TO_DST + anchor_off
        rel_t = MAIN_REL_TO_DST + main_off
        return (
            [
                f"54012000 {fmt_hex(rel_a)}",
                f"C0451400 {fmt_hex(anchor_word)}",
                f"54012000 {fmt_hex(rel_t)}",
                f"C0461400 {fmt_hex(b_word)}",
            ]
            + emit_cave_lines(cave_neg, cave_words)
            + [f"40030000 00000000 {fmt_hex(b_word)}", f"A4300200 {fmt_hex(rel_t)}", "20000000", "20000000"]
        )

    def make_cheat(name: str, body_lines: list[str]) -> tuple[str, list[str]]:
        assert len(name) < 64
        return (name, guard_open() + body_lines + guard_close())

    # Disjoint pre-patch Perm_Rx cave slots in [g_b.dst - 0x1000, g_b.dst - 0x0EE0)
    cave_inf_hp = (0x1000, [0x79400809, 0x7100093F, 0x54000080, 0x7100003F, 0x5400004A, 0x5284E1E1, 0x0B010108, 0x14386BB4])
    cave_inf_sp = (0x0FC0, [0x79400809, 0x7100093F, 0x54000080, 0x7100003F, 0x5400004A, 0x5284E1E1, 0x0B010108, 0x14386BB4])
    cave_ohk    = (0x0F80, [0x79400809, 0x7100093F, 0x54000081, 0x7100003F, 0x5400004A, 0x2A1F03E8, 0x0AA87D14, 0x14386B95])
    cave_mon2x  = (0x0F40, [0x7100003F, 0x5400004D, 0x531F7821, 0x0B010100, 0x14392359])
    cave_mon4x  = (0x0F20, [0x7100003F, 0x5400004D, 0x531E7421, 0x0B010100, 0x14392351])
    cave_mon8x  = (0x0F00, [0x7100003F, 0x5400004D, 0x531D7021, 0x0B010100, 0x14392349])

    cheats = [
        make_cheat(
            "Infinite HP (Party Only) (ON)",
            emit_cave_hook_if_eq(0x00DF9EE8, 0x0B010108, 0x17C79446, *cave_inf_hp)
            + emit_word_if_eq(0x00DEF4F0, 0x540002E1, 0x54000A61),
        ),
        make_cheat(
            "Infinite HP (Party Only) (OFF)",
            emit_word_if_eq(0x00DF9EE8, 0x17C79446, 0x0B010108)
            + emit_word_if_eq(0x00DEF4F0, 0x54000A61, 0x540002E1),
        ),
        make_cheat(
            "Infinite SP (Party Only) (ON)",
            emit_word_if_eq(0x00DEF508, 0x540000A1, 0x540009A1)
            + emit_cave_hook_if_eq(0x00DF9F28, 0x0B010108, 0x17C79446, *cave_inf_sp),
        ),
        make_cheat(
            "Infinite SP (Party Only) (OFF)",
            emit_word_if_eq(0x00DEF508, 0x540009A1, 0x540000A1)
            + emit_word_if_eq(0x00DF9F28, 0x17C79446, 0x0B010108),
        ),
        make_cheat(
            "1-Hit Kill (Enemies Only) (ON)",
            emit_cave_hook_if_eq(0x00DF9EEC, 0x0AA87D14, 0x17C79465, *cave_ohk),
        ),
        make_cheat(
            "1-Hit Kill (Enemies Only) (OFF)",
            emit_word_if_eq(0x00DF9EEC, 0x17C79465, 0x0AA87D14),
        ),
        make_cheat(
            "Max Money (9,999,999)",
            emit_word_anchored(0x00E27DF4, 0x00E27DF0, 0x72A01302, 0x2A0203E0)
            + emit_word_anchored(0x00E27E30, 0x00E27E2C, 0x72A01302, 0x2A0203E0),
        ),
        make_cheat(
            "Money Multiplier 2x",
            emit_word_anchored(0x00E27DF4, 0x00E27DF0, 0x72A01302, 0x97F441D3)
            + emit_cave_hook_anchored(0x00E27E30, 0x00E27E2C, 0x72A01302, 0x17C6DCA4, *cave_mon2x),
        ),
        make_cheat(
            "Money Multiplier 4x",
            emit_word_anchored(0x00E27DF4, 0x00E27DF0, 0x72A01302, 0x97F441D3)
            + emit_cave_hook_anchored(0x00E27E30, 0x00E27E2C, 0x72A01302, 0x17C6DCAC, *cave_mon4x),
        ),
        make_cheat(
            "Money Multiplier 8x",
            emit_word_anchored(0x00E27DF4, 0x00E27DF0, 0x72A01302, 0x97F441D3)
            + emit_cave_hook_anchored(0x00E27E30, 0x00E27E2C, 0x72A01302, 0x17C6DCB4, *cave_mon8x),
        ),
        make_cheat(
            "Money Cheats (OFF)",
            emit_word_anchored(0x00E27DF4, 0x00E27DF0, 0x72A01302, 0x97F441D3)
            + emit_word_anchored(0x00E27E30, 0x00E27E2C, 0x72A01302, 0x0B010100),
        ),
        make_cheat(
            "EXP Multiplier 2x",
            emit_word_anchored(0x013D0A8C, 0x013D0A88, 0xD63F0100, 0x1E201000),
        ),
        make_cheat(
            "EXP Multiplier 4x",
            emit_word_anchored(0x013D0A8C, 0x013D0A88, 0xD63F0100, 0x1E221000),
        ),
        make_cheat(
            "EXP Multiplier 8x",
            emit_word_anchored(0x013D0A8C, 0x013D0A88, 0xD63F0100, 0x1E241000),
        ),
        make_cheat(
            "EXP Multiplier (OFF)",
            emit_word_anchored(0x013D0A8C, 0x013D0A88, 0xD63F0100, 0xBD401FA0),
        ),
        make_cheat(
            "No Item Consumption (ON)",
            emit_word_if_eq(0x009E9988, 0x51000401, 0x2A0003E1)
            + emit_word_if_eq(0x00FAB354, 0x51000401, 0x2A0003E1)
            + emit_word_if_eq(0x00DB3C74, 0x51000401, 0x2A0003E1)
            + emit_word_if_eq(0x00FA8C6C, 0x51000516, 0x2A0803F6),
        ),
        make_cheat(
            "No Item Consumption (OFF)",
            emit_word_if_eq(0x009E9988, 0x2A0003E1, 0x51000401)
            + emit_word_if_eq(0x00FAB354, 0x2A0003E1, 0x51000401)
            + emit_word_if_eq(0x00DB3C74, 0x2A0003E1, 0x51000401)
            + emit_word_if_eq(0x00FA8C6C, 0x2A0803F6, 0x51000516),
        ),
        make_cheat(
            "Max Social Stats on Gain (ON)",
            emit_word_if_eq(0x00B987F8, 0x0B130100, 0x52807CE0)
            + emit_word_if_eq(0x00B98A2C, 0x0B130100, 0x52807CE0)
            + emit_word_if_eq(0x00B55420, 0x0B33214A, 0x52807CEA),
        ),
        make_cheat(
            "Max Social Stats on Gain (OFF)",
            emit_word_if_eq(0x00B987F8, 0x52807CE0, 0x0B130100)
            + emit_word_if_eq(0x00B98A2C, 0x52807CE0, 0x0B130100)
            + emit_word_if_eq(0x00B55420, 0x52807CEA, 0x0B33214A),
        ),
        make_cheat(
            "Max Theurgy Gauge (Party Only) (ON)",
            emit_word_if_eq(0x00DF9974, 0x1A89B108, 0x2A0903E8)
            + emit_word_if_eq(0x009EF3A4, 0x1A9FB7E0, 0x52800020)
            + emit_word_if_eq(0x009DEA70, 0x2A1F03E1, 0x52807D01)
            + emit_word_if_eq(0x009DEAF0, 0x2A1F03E1, 0x52807D01),
        ),
        make_cheat(
            "Max Theurgy Gauge (Party Only) (OFF)",
            emit_word_if_eq(0x00DF9974, 0x2A0903E8, 0x1A89B108)
            + emit_word_if_eq(0x009EF3A4, 0x52800020, 0x1A9FB7E0)
            + emit_word_if_eq(0x009DEA70, 0x52807D01, 0x2A1F03E1)
            + emit_word_if_eq(0x009DEAF0, 0x52807D01, 0x2A1F03E1),
        ),
        make_cheat(
            "100% Critical Hit (Party Only) (ON)",
            emit_word_if_eq(0x00DB04A4, 0xAA1403E0, 0x1400007C),
        ),
        make_cheat(
            "100% Critical Hit (Party Only) (OFF)",
            emit_word_if_eq(0x00DB04A4, 0x1400007C, 0xAA1403E0),
        ),
        make_cheat(
            "Free Persona Compendium (ON)",
            emit_word_if_eq(0x012FAC5C, 0xB4000673, 0x14000033),
        ),
        make_cheat(
            "Free Persona Compendium (OFF)",
            emit_word_if_eq(0x012FAC5C, 0x14000033, 0xB4000673),
        ),
        make_cheat(
            "100% Shuffle Time (ON)",
            emit_word_if_eq(0x00A916F4, 0x5400006A, 0xD503201F),
        ),
        make_cheat(
            "100% Shuffle Time (OFF)",
            emit_word_if_eq(0x00A916F4, 0xD503201F, 0x5400006A),
        ),
    ]

    cheat_text = "\n\n".join(f"[{name}]\n" + "\n".join(lines) for name, lines in cheats) + "\n"
    toggle_text = "".join(f"[{name}]\nfalse\n" for name, _ in cheats)
    return cheat_text, toggle_text


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--nso", default="build/o2n-game.nso", help="Compiled Ounce2NX NSO (to read Build ID)")
    ap.add_argument("--elf", default="build/o2n-game.elf", help="Compiled Ounce2NX ELF (to read g_b offsets)")
    ap.add_argument("--offsets-json", help="Precomputed JSON file with build_id, dst, stack_mapped (bundled in releases)")
    ap.add_argument("--dump-offsets", help="Write detected build_id, dst, stack_mapped to JSON and exit")
    ap.add_argument("--build-id", help="Override 16-hex-char NSO Build ID")
    ap.add_argument("--dst-off", type=lambda s: int(s, 0), help="Override MAIN-relative offset of g_b.dst")
    ap.add_argument("--stack-off", type=lambda s: int(s, 0), help="Override MAIN-relative offset of g_b.stack_mapped")
    ap.add_argument("-o", "--out-dir", default="build/cheats", help="Output directory for <BUILD_ID>.txt and toggles.txt")
    args = ap.parse_args()

    bid = args.build_id.upper() if args.build_id else read_nso_build_id(args.nso)
    if args.dst_off is not None and args.stack_off is not None:
        off_dst, off_stack = args.dst_off, args.stack_off
    elif args.offsets_json and os.path.isfile(args.offsets_json):
        meta = json.load(open(args.offsets_json, encoding="utf-8"))
        meta_bid = str(meta.get("build_id", "")).upper()
        if meta_bid and meta_bid != bid:
            sys.exit(f"Offsets JSON Build ID ({meta_bid}) does not match {args.nso} ({bid})")
        off_dst = int(meta["dst"])
        off_stack = int(meta["stack_mapped"])
    else:
        off_dst, off_stack = detect_gb_offsets(args.elf)

    if args.dump_offsets:
        os.makedirs(os.path.dirname(os.path.abspath(args.dump_offsets)), exist_ok=True)
        with open(args.dump_offsets, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"build_id": bid, "dst": off_dst, "stack_mapped": off_stack}, f, indent=2)
            f.write("\n")
        print(f"Wrote {args.dump_offsets} (Build ID {bid}, dst={off_dst:#x}, stack_mapped={off_stack:#x})")
        return

    cheat_text, toggle_text = generate_cheats(off_dst, off_stack)
    os.makedirs(args.out_dir, exist_ok=True)
    cheat_path = os.path.join(args.out_dir, f"{bid}.txt")
    toggle_path = os.path.join(args.out_dir, "toggles.txt")
    with open(cheat_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(cheat_text)
    with open(toggle_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(toggle_text)

    print(f"Build ID: {bid} | g_b.dst=MAIN+{off_dst:#x} | g_b.stack_mapped=MAIN+{off_stack:#x}")
    print(f"Wrote {cheat_path} ({len(cheat_text)} B, sha256={hashlib.sha256(cheat_text.encode()).hexdigest()})")
    print(f"Wrote {toggle_path} ({len(toggle_text)} B, sha256={hashlib.sha256(toggle_text.encode()).hexdigest()})")


if __name__ == "__main__":
    main()
