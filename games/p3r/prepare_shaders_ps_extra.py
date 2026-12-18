"""Rebuild clean-room Switch 1 extra fragment shader replacements from hash-pinned P3R translations.

Targets upstream Ounce2NX v0.1.6 o2n_xlate GLSL directly with standard GLSL 450
uniform/SSBO/static-sampler bindings (zero o2nLoad, zero custom uam builtins,
100% .json ABI & SPH header parity). Contains no copyrighted shader source -- only
structural optimizations, duplicate gather elimination, centered bilinear bloom
downsampling, exact UI gamma fast paths, and G-buffer live-range restructuring.
"""

import argparse
from collections.abc import Mapping
import gzip
import hashlib
from pathlib import Path
import re


PROFILE = Path(__file__).resolve().parent
TEMP_RE = re.compile(r"\btemp_\d+\b")
DECL_RE = re.compile(r"^    (?:precise )?\w+ (temp_\d+);$")


def digest(data):
    return hashlib.sha256(data).hexdigest()[:16]


def dead_temp_elim(lines):
    """Exact backward reachability over temp_* assignments.

    Eliminates provably dead temporaries and dead pure fetches while preserving
    all outputs, control flow, side effects, and implicit-derivative calls.
    """
    main_idx = lines.index("void main()")
    body_start = main_idx + 2
    i = body_start
    decls = []
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        decls.append(lines[i])
        i += 1
    header = lines[:body_start]
    body = lines[i:]

    side_effect_tokens = ("texture(", "dFdx(", "dFdy(", "imageStore", "atomic")
    while True:
        deps = {}
        live = set()
        assign_idx = {}
        for idx, line in enumerate(body):
            m = re.match(r"^ +(temp_\d+) = (.*);$", line)
            if m and not any(tok in m[2] for tok in side_effect_tokens):
                lhs, rhs = m[1], m[2]
                deps.setdefault(lhs, set()).update(TEMP_RE.findall(rhs))
                assign_idx[idx] = lhs
            else:
                live.update(TEMP_RE.findall(line))

        work = list(live)
        while work:
            var = work.pop()
            for dep in deps.get(var, ()):
                if dep not in live:
                    live.add(dep)
                    work.append(dep)

        new_body = [
            line for idx, line in enumerate(body)
            if idx not in assign_idx or assign_idx[idx] in live
        ]

        cleaned = []
        j = 0
        removed_empty = False
        while j < len(new_body):
            if (
                j + 2 < len(new_body)
                and re.match(r"^( +)if \(", new_body[j])
                and new_body[j + 1].strip() == "{"
                and new_body[j + 2].strip() == "}"
                and (j + 3 >= len(new_body) or not new_body[j + 3].strip().startswith("else"))
            ):
                j += 3
                removed_empty = True
                continue
            cleaned.append(new_body[j])
            j += 1

        if len(cleaned) == len(body) and not removed_empty:
            break
        body = cleaned

    used = set(TEMP_RE.findall("\n".join(body)))
    kept_decls = [dl for dl in decls if DECL_RE.fullmatch(dl)[1] in used]
    return header + kept_decls + body


def fold_decals(lines):
    """Fold the three mask-bit tests inside the guaranteed mask-7 nonzero decal branch."""
    lines = lines.copy()
    flags = set()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.fullmatch(r" +(\w+) = \((temp_\d+) & [124]\) != 0;", line)
        if m:
            flags.add(m[1])
            lines[i] = None
            i += 1
            continue
        guard = re.fullmatch(r"( +)if \((!?)(temp_\d+)\)", line)
        if guard and guard[3] in flags:
            pad = guard[1]
            end = lines.index(pad + "}", i + 1)
            if not guard[2]:
                lines[i] = None
                lines[i + 1] = None
                for j in range(i + 2, end):
                    lines[j] = lines[j][4:]
                lines[end] = None
            else:
                for j in range(i, end + 1):
                    lines[j] = None
            i = end + 1
            continue
        i += 1
    return [line for line in lines if line is not None]


def delay_light_volume(lines):
    """Delay SH3 light-volume vec4 textureLod pairs until each channel's dot product,
    and pre-collapse emissive scalars before the light-volume SH tail."""
    lines = lines.copy()
    sh_idxs = [i for i, l in enumerate(lines) if "3.87297916" in l and "fp_c3.data[157]." in l]
    if len(sh_idxs) != 3:
        return lines

    tex_defs = {}
    for i in range(sh_idxs[0]):
        m = re.match(
            r"^    (temp_\d+) = textureLod\(fp_t_cb1114128_\w+, vec3\((temp_\d+), (temp_\d+), (temp_\d+)\), 0\.0\)\.xyzw;$",
            lines[i],
        )
        if m:
            tex_defs[m[1]] = (i, lines[i])

    to_remove = set()
    insert_before = {}
    for sh_i in sh_idxs:
        used_vars = sorted(
            set(re.findall(r"\b(temp_\d+)\.[xyzw]\b", lines[sh_i])),
            key=lambda v: tex_defs[v][0] if v in tex_defs else 999999,
        )
        pair = [v for v in used_vars if v in tex_defs]
        for v in pair:
            to_remove.add(tex_defs[v][0])
        insert_before[sh_i] = [tex_defs[v][1] for v in pair]

    def_locs = {}
    for i, l in enumerate(lines):
        m = re.match(r"^( +)(temp_\d+) =", l)
        if m:
            def_locs.setdefault(m[2], []).append((i, len(m[1])))

    emissive_stmts = []
    emissive_max_def = 0
    out_mods = {}
    for ch in ("x", "y", "z"):
        oi = next((i for i, l in enumerate(lines) if l.startswith(f"    out_attr0.{ch} = ")), None)
        if oi is None:
            continue
        line = lines[oi]
        m = re.search(r"(max\(0\.0, .*\))\) \* fp_c3\.data\[135\]\.y;$", line)
        if not m:
            continue
        expr = m[1]
        vars_used = set(TEMP_RE.findall(expr))
        if vars_used and all(
            v in def_locs and len(def_locs[v]) == 1 and def_locs[v][0][1] == 4 and def_locs[v][0][0] < sh_idxs[0]
            for v in vars_used
        ):
            emissive_max_def = max(emissive_max_def, *(def_locs[v][0][0] for v in vars_used))
            emissive_stmts.append(f"    precise float em_{ch} = {expr};")
            out_mods[oi] = line[:m.start(1)] + f"em_{ch}" + line[m.end(1):]

    if len(emissive_stmts) == 3:
        for oi, new_line in out_mods.items():
            lines[oi] = new_line
        insert_before[emissive_max_def + 1] = emissive_stmts + insert_before.get(emissive_max_def + 1, [])

    out = []
    for i, line in enumerate(lines):
        if i in to_remove:
            continue
        if i in insert_before:
            out.extend(insert_before[i])
        out.append(line)
    return out


def _pop_var(lines, var):
    idx = next(i for i, l in enumerate(lines) if l.startswith(f"    {var} = "))
    return lines.pop(idx)


# --- 46-shadows-bloom-ui: ShadowQuality=2 duplicate SSS textureGather fix -----

def shadow_q2_simple_dedup(source):
    """Deduplicate the redundant identical-UV SSS textureGather in non-profile
    ShadowQuality=2 projection shaders (59b1c35043607230, 6b5b1356c9e6d584).

    Self-shadow skip requires shadingModel == 12 while SSS requires shadingModel in
    {2, 3, 5, 6, 7, 9} (mutually exclusive). Nesting SSS inside the PCF branch
    reuses the gathered 2x2 depth quad and bilinear weights (TLD4 2 -> 1, bit-exact).
    """
    lines = source.copy()
    tg_idxs = [i for i, l in enumerate(lines) if "textureGather(" in l]
    if len(tg_idxs) != 2:
        raise ValueError(f"Expected 2 textureGather calls, found {len(tg_idxs)}")
    i_tg1, i_tg2 = tg_idxs
    pat = (
        r"^        (temp_\d+) = textureGather\(([^,]+), vec2\(\(floor\((temp_\d+)\) \+ 0\.5\) "
        r"\* fp_c3\.data\[1\]\.z, \(floor\((temp_\d+)\) \+ 0\.5\) \* fp_c3\.data\[1\]\.w\), 0\)\.xyzw;$"
    )
    m1 = re.match(pat, lines[i_tg1])
    m2 = re.match(pat, lines[i_tg2])
    if not (m1 and m2 and m1[2] == m2[2]):
        raise ValueError("Unexpected ShadowQuality=2 textureGather signature")
    g1, u1, v1 = m1[1], m1[3], m1[4]
    g2, u2, v2 = m2[1], m2[3], m2[4]

    i_if1 = next(i for i in range(i_tg1 - 1, 0, -1) if lines[i].startswith("    if (int("))
    i_if1_end = lines.index("    }", i_if1)
    i_if2 = next(i for i in range(i_if1_end + 1, i_tg1) if lines[i].startswith("    if (!("))
    i_if2_end = lines.index("    }", i_if2)

    i_sss_no = next(i for i in range(i_if2_end + 1, i_tg2) if re.fullmatch(r"    if \(!temp_\d+\)", lines[i]))
    sss_pred = re.fullmatch(r"    if \(!(temp_\d+)\)", lines[i_sss_no])[1]
    i_sss_no_end = lines.index("    }", i_sss_no)
    i_sss_yes = next(i for i in range(i_sss_no_end + 1, i_tg2) if lines[i] == f"    if (!(!{sss_pred}))")
    i_sss_yes_end = lines.index("    }", i_sss_yes)

    if2_body = lines[i_if2 + 2:i_if2_end]
    fx1 = next(
        re.match(rf"^        (temp_\d+) = {u1} \+ \(-\(floor\({u1}\)\)\);$", l)[1]
        for l in if2_body
        if re.match(rf"^        temp_\d+ = {u1} \+ \(-\(floor\({u1}\)\)\);$", l)
    )
    fy_expr1 = f"{v1} + (-(floor({v1})))"
    new_if2_body = []
    for l in if2_body:
        if fy_expr1 in l:
            new_if2_body.append(f"        precise float sssFracY = {fy_expr1};")
            new_if2_body.append(l.replace(fy_expr1, "sssFracY"))
        else:
            new_if2_body.append(l)

    sss_yes_body = lines[i_sss_yes + 2:i_sss_yes_end]
    sss_out = re.match(r"^        (temp_\d+) = ", sss_yes_body[-1])[1]
    between_12 = lines[i_if1_end + 1:i_if2]
    between_2s = lines[i_if2_end + 1:i_sss_no]
    pcf_copy = between_2s[0]
    extra_after = [
        l for l in lines[i_sss_no_end + 1:i_sss_yes]
        if not re.fullmatch(r"    temp_\d+ = temp_\d+;", l)
    ]

    fx2 = next(
        re.match(rf"^        (temp_\d+) = {u2} \+ \(-\(floor\({u2}\)\)\);$", l)[1]
        for l in sss_yes_body
        if re.match(rf"^        temp_\d+ = {u2} \+ \(-\(floor\({u2}\)\)\);$", l)
    )
    fy_expr2 = f"{v2} + (-(floor({v2})))"

    new_sss_yes = []
    for l in sss_yes_body:
        if re.match(rf"^        ({u2}|{v2}|{g2}|{fx2}) = ", l):
            continue
        l2 = l.replace(fy_expr2, "sssFracY")
        l2 = re.sub(rf"\b{g2}\b", g1, l2)
        l2 = re.sub(rf"\b{fx2}\b", fx1, l2)
        new_sss_yes.append("    " + l2)

    out = lines[:i_if1]
    out.append(lines[i_if1])
    out.append("    {")
    out.extend(lines[i_if1 + 2:i_if1_end])
    out.extend("    " + l for l in between_12)
    out.append(f"        {sss_out} = 1.0;")
    out.append("    }")
    out.append("    else")
    out.append("    {")
    out.extend(new_if2_body)
    out.append(f"        if ({sss_pred})")
    out.append("        {")
    out.extend(new_sss_yes)
    out.append("        }")
    out.append("        else")
    out.append("        {")
    out.append(f"            {sss_out} = 1.0;")
    out.append("        }")
    out.append("    }")
    out.append(pcf_copy)
    out.extend(extra_after)
    out.extend(lines[i_sss_yes_end + 1:])
    return dead_temp_elim(out)


def shadow_q2_profile_dedup(source):
    """Deduplicate the redundant identical-UV SSS textureGather and flatten the
    shading-model predicate ladder in SubsurfaceProfile ShadowQuality=2 shaders
    (86406fa5ece952f0, 96a3841b12195e40; TLD4 2 -> 1, bit-exact)."""
    lines = source.copy()
    tg_idxs = [i for i, l in enumerate(lines) if "textureGather(" in l]
    if len(tg_idxs) != 2:
        raise ValueError(f"Expected 2 textureGather calls, found {len(tg_idxs)}")
    i_tg1, i_tg2 = tg_idxs
    m1 = re.match(
        r"^        (temp_\d+) = textureGather\(([^,]+), vec2\(\(floor\((temp_\d+)\) \+ 0\.5\) "
        r"\* fp_c3\.data\[1\]\.z, \(floor\((temp_\d+)\) \+ 0\.5\) \* fp_c3\.data\[1\]\.w\), 0\)\.xyzw;$",
        lines[i_tg1],
    )
    m2 = re.match(
        r"^            (temp_\d+) = textureGather\(([^,]+), vec2\(\(floor\((temp_\d+)\) \+ 0\.5\) "
        r"\* fp_c3\.data\[1\]\.z, \(floor\((temp_\d+)\) \+ 0\.5\) \* fp_c3\.data\[1\]\.w\), 0\)\.xyzw;$",
        lines[i_tg2],
    )
    if not (m1 and m2 and m1[2] == m2[2]):
        raise ValueError("Unexpected SubsurfaceProfile textureGather signature")
    g1, u1, v1 = m1[1], m1[3], m1[4]
    g2, u2, v2 = m2[1], m2[3], m2[4]

    i_if1 = next(i for i in range(i_tg1 - 1, 0, -1) if lines[i].startswith("    if (int("))
    i_if1_end = lines.index("    }", i_if1)
    i_if2 = next(i for i in range(i_if1_end + 1, i_tg1) if lines[i].startswith("    if (!("))
    i_if2_end = lines.index("    }", i_if2)

    between_12 = lines[i_if1_end + 1:i_if2]
    z_lines = [l for l in between_12 if "fp_c3.data[5].z" in l]
    other_12 = [l for l in between_12 if "fp_c3.data[5].z" not in l]
    if len(z_lines) != 1:
        raise ValueError("Expected shadow Z calculation between self-shadow branches")

    i_ladder = next(
        i for i in range(i_if2_end + 1, i_tg2)
        if re.fullmatch(r"    if \(!\(!\(temp_\d+ >= 5\)\)\)", lines[i])
    )
    sm_var = re.fullmatch(r"    if \(!\(!\((temp_\d+) >= 5\)\)\)", lines[i_ladder])[1]
    between_2_lad = lines[i_if2_end + 1:i_ladder]

    i_sss = next(
        i for i in range(i_ladder, i_tg2)
        if lines[i].startswith("    if (!temp_") and "|| temp_" in lines[i]
    )
    i_sss_end = lines.index("    }", i_sss)
    i_sss_else_end = lines.index("    }", i_sss_end + 2)

    if2_body = lines[i_if2 + 2:i_if2_end]
    fx1 = next(
        re.match(rf"^        (temp_\d+) = {u1} \+ \(-\(floor\({u1}\)\)\);$", l)[1]
        for l in if2_body
        if re.match(rf"^        temp_\d+ = {u1} \+ \(-\(floor\({u1}\)\)\);$", l)
    )
    fy_expr1 = f"{v1} + (-(floor({v1})))"
    new_if2_body = []
    for l in if2_body:
        if fy_expr1 in l:
            new_if2_body.append(f"        precise float sssFracY = {fy_expr1};")
            new_if2_body.append(l.replace(fy_expr1, "sssFracY"))
        else:
            new_if2_body.append(l)

    sss_body = lines[i_sss + 2:i_sss_end]
    sss_else_body = lines[i_sss_end + 3:i_sss_else_end]
    fx2 = next(
        re.match(rf"^            (temp_\d+) = {u2} \+ \(-\(floor\({u2}\)\)\);$", l)[1]
        for l in sss_body
        if re.match(rf"^            temp_\d+ = {u2} \+ \(-\(floor\({u2}\)\)\);$", l)
    )
    fy_expr2 = f"{v2} + (-(floor({v2})))"

    new_sss_body = []
    for l in sss_body:
        if re.match(rf"^            ({u2}|{v2}|{g2}|{fx2}) = ", l):
            continue
        l2 = l.replace(fy_expr2, "sssFracY")
        l2 = re.sub(rf"\b{g2}\b", g1, l2)
        l2 = re.sub(rf"\b{fx2}\b", fx1, l2)
        new_sss_body.append("    " + l2)

    out = lines[:i_if1]
    out.extend(z_lines)
    out.append(lines[i_if1])
    out.append("    {")
    out.extend(lines[i_if1 + 2:i_if1_end])
    out.extend("    " + l for l in other_12)
    out.extend("    " + l for l in between_2_lad)
    out.extend(sss_else_body)
    out.append("    }")
    out.append("    else")
    out.append("    {")
    out.extend(new_if2_body)
    out.extend("    " + l for l in between_2_lad)
    out.append(f"        if ({sm_var} == 9 || uint({sm_var} + -5) < 3u || uint({sm_var} + -2) < 2u)")
    out.append("        {")
    out.extend(new_sss_body)
    out.append("        }")
    out.append("        else")
    out.append("        {")
    out.extend("    " + l for l in sss_else_body)
    out.append("        }")
    out.append("    }")
    out.extend(lines[i_sss_else_end + 1:])
    return dead_temp_elim(out)


# --- 46-shadows-bloom-ui: Bloom 640x360 HDR downsample ------------------------

def bloom_downsample_fast(source):
    """Replace 4 symmetric corner-offset RG11B10F textureLod reads in the 640x360
    bloom downsample pass (ec0e38e914d6f1aa) with 1 centered bilinear textureLod
    (TEX 4 -> 1, 16 -> 4 GPR, 40 -> 13 insns)."""
    lines = source.copy()
    tex_idxs = [i for i, l in enumerate(lines) if "textureLod(" in l]
    if len(tex_idxs) != 4:
        raise ValueError(f"Expected 4 textureLod taps, found {len(tex_idxs)}")
    sampler = re.match(r"^    temp_\d+ = textureLod\((fp_t_\w+), vec2\(", lines[tex_idxs[0]])[1]
    i_t2 = next(i for i, l in enumerate(lines) if "fp_c3.data[1].z" in l and "fp_c3.data[0].x" in l)
    out = lines[:i_t2] + [
        "    // Single centered bilinear tap replaces the 4 symmetric corner-offset HDR taps.",
        "    temp_2 = min(max(temp_0 * fp_c3.data[1].z, fp_c3.data[0].z), fp_c3.data[1].x);",
        "    temp_3 = min(max(temp_1 * fp_c3.data[1].w, fp_c3.data[0].w), fp_c3.data[1].y);",
        f"    temp_6 = textureLod({sampler}, vec2(temp_2, temp_3), 0.0).xyzw;",
        "    out_attr0.x = max(0.0, temp_6.x);",
        "    out_attr0.y = max(0.0, temp_6.y);",
        "    out_attr0.z = max(0.0, temp_6.z);",
        "    out_attr0.w = temp_6.w;",
        "    return;",
        "}",
    ]
    return dead_temp_elim(out)


# --- 46-shadows-bloom-ui: 1080p/720p UI/HUD SimpleElement gamma fast paths ----

def ui_simple_color_fast(source):
    """Add 100% bit-exact fast paths to untextured SimpleElement gamma PS
    (5603441cee0facd1): uniform gamma==1.0 bypass, coherent solid black/white
    0-SFU bypass, monochrome 1-channel pow, and pipelined IPA/log2 fallback."""
    main_idx = source.index("void main()")
    return source[:main_idx] + [
        "void main()",
        "{",
        "    precise float gamma = fp_c3.data[0].x;",
        "    precise vec4 c = in_attr0;",
        "    if (gamma == 1.0)",
        "    {",
        "        out_attr0.x = abs(c.x);",
        "        out_attr0.y = abs(c.y);",
        "        out_attr0.z = abs(c.z);",
        "        out_attr0.w = c.w;",
        "        return;",
        "    }",
        "    precise float r = abs(c.x);",
        "    precise float g = abs(c.y);",
        "    precise float b = abs(c.z);",
        "    if (r == g && g == b)",
        "    {",
        "        if (r == 1.0 || (r == 0.0 && gamma > 0.0))",
        "        {",
        "            out_attr0.x = r;",
        "            out_attr0.y = r;",
        "            out_attr0.z = r;",
        "            out_attr0.w = c.w;",
        "            return;",
        "        }",
        "        precise float v = exp2(log2(r) * gamma);",
        "        out_attr0.x = v;",
        "        out_attr0.y = v;",
        "        out_attr0.z = v;",
        "        out_attr0.w = c.w;",
        "        return;",
        "    }",
        "    precise float lr = log2(r);",
        "    precise float lg = log2(g);",
        "    precise float lb = log2(b);",
        "    out_attr0.x = exp2(lr * gamma);",
        "    out_attr0.y = exp2(lg * gamma);",
        "    out_attr0.z = exp2(lb * gamma);",
        "    out_attr0.w = c.w;",
        "    return;",
        "}",
    ]


def ui_simple_tex_fast(source):
    """Factor texture color-weight interpolation and add uniform gamma==1.0
    0-SFU early exit + pipelined log2 fallback to textured SimpleElement PS
    (802e87f55c68407c; 48 -> 41 static insns, 28 dyn insns & 0 gamma SFUs on linear)."""
    main_idx = source.index("void main()")
    tex_line = next(l for l in source[main_idx:] if "texture(" in l)
    sampler = re.search(r"texture\((fp_t_\w+),", tex_line)[1]
    return source[:main_idx] + [
        "void main()",
        "{",
        f"    precise vec4 temp_0 = texture({sampler}, vec2(in_attr1.x, in_attr1.y)).xyzw;",
        "    precise float cz = fp_c3.data[0].z;",
        "    precise float dy = fp_c3.data[0].y + (-(cz));",
        "    precise float gamma = fp_c3.data[0].x;",
        "    precise float r = in_attr0.x * fma(temp_0.x, dy, cz);",
        "    precise float g = in_attr0.y * fma(temp_0.y, dy, cz);",
        "    precise float b = in_attr0.z * fma(temp_0.z, dy, cz);",
        "    precise float a = in_attr0.w * fma(temp_0.w, fp_c3.data[0].w + (-(fp_c3.data[1].x)), fp_c3.data[1].x);",
        "    if (gamma == 1.0)",
        "    {",
        "        out_attr0.x = abs(r);",
        "        out_attr0.y = abs(g);",
        "        out_attr0.z = abs(b);",
        "        out_attr0.w = a;",
        "        return;",
        "    }",
        "    precise float lr = log2(abs(r));",
        "    precise float lg = log2(abs(g));",
        "    precise float lb = log2(abs(b));",
        "    out_attr0.x = exp2(lr * gamma);",
        "    out_attr0.y = exp2(lg * gamma);",
        "    out_attr0.z = exp2(lb * gamma);",
        "    out_attr0.w = a;",
        "    return;",
        "}",
    ]


# --- 47-gbuffer-extra: 6 additional hot G-buffer material PS (100% parity) ----

def gbuffer_e4b9_fast(source):
    """Optimize e4b975e7d58e7c8d (79 -> 44 GPR, 24 -> 40 warps, 1001 -> 907 insns):
    collapse 9 scattered depth-mode branches + mask-7 DBuffer diamond, sink early
    material textures, phase-order specular/rim chains before albedo, hoist
    pre-decal emissive terms, rematerialize tail screen coords, and delay SH3 pairs."""
    lines = source.copy()
    i_16 = next(i for i, l in enumerate(lines) if l == "    temp_16 = temp_8;")
    i_17 = next(i for i, l in enumerate(lines) if l == "    temp_17 = temp_16;")
    lines[i_16:i_17 + 1] = []

    i_79 = next(i for i, l in enumerate(lines) if l == "    temp_79 = temp_66;")
    i_107 = next(i for i, l in enumerate(lines) if l == "    temp_107 = temp_106;")
    keep_mid = []
    skip_vars = {
        "temp_79", "temp_80", "temp_81", "temp_82", "temp_83", "temp_84", "temp_86",
        "temp_87", "temp_93", "temp_94", "temp_95", "temp_96", "temp_97", "temp_100",
        "temp_103", "temp_104", "temp_105", "temp_106", "temp_107",
    }
    j = i_79
    while j <= i_107:
        l = lines[j]
        if l in ("    if (temp_64)", "    if (!temp_64)"):
            j = lines.index("    }", j) + 1
            continue
        m = re.match(r"^    (temp_\d+) = ", l)
        if not (m and m[1] in skip_vars):
            keep_mid.append(l)
        j += 1
    lines[i_79:i_107 + 1] = keep_mid + [
        "    temp_107 = temp_64 ? (fma(temp_18 * temp_76, fp_c3.data[65].x, fp_c3.data[65].y) + 1.0 / fma(temp_18 * temp_76, fp_c3.data[65].z, (-(fp_c3.data[65].w)))) : temp_76;",
    ]

    i_163 = next(i for i, l in enumerate(lines) if l == "    temp_163 = temp_124;")
    i_293 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_7))")
    i_344 = next(i for i, l in enumerate(lines) if l == "    temp_344 = temp_192;")
    pure_mat_vars = {
        "temp_172", "temp_173", "temp_174", "temp_175", "temp_176", "temp_177",
        "temp_178", "temp_179", "temp_180", "temp_181", "temp_182", "temp_190",
        "temp_194", "temp_201", "temp_202", "temp_203", "temp_204", "temp_205",
        "temp_206", "temp_207", "temp_213",
    }
    pure_mat = [
        l for l in lines[i_163:i_293]
        if (m := re.match(r"^    (temp_\d+) = ", l)) and m[1] in pure_mat_vars
    ]
    decal_block = [
        "    // Fold the guaranteed mask-7 DBuffer decal diamond into a single guarded branch.",
        "    temp_336 = temp_180;",
        "    temp_337 = temp_174;",
        "    temp_338 = temp_177;",
        "    temp_339 = 0.0;",
        "    temp_340 = temp_194;",
        "    temp_341 = temp_206;",
        "    temp_342 = temp_213;",
        "    temp_343 = temp_178;",
        "    temp_344 = 0x3F800000;",
        "    if (0.0 < fp_c4.data[20].x && 0.0 < fp_c3.data[195].w && floatBitsToInt(texelFetch(fp_t_cb16_38, ivec2(int(trunc(gl_FragCoord.x)), int(trunc(gl_FragCoord.y))), 0).x) != 0)",
        "    {",
        "        precise float du = fma(fma(gl_FragCoord.x + (-(fp_c3.data[129].x)), fp_c3.data[130].z, -0.5) * 2.0, fp_c3.data[66].x, fp_c3.data[66].w);",
        "        precise float dv = fma(fma(gl_FragCoord.y + (-(fp_c3.data[129].y)), fp_c3.data[130].w, -0.5) * -2.0, fp_c3.data[66].y, fp_c3.data[66].z);",
        "        temp_270 = textureLod(fp_t_cb1114128_10140030, vec2(du, dv), 0.0).xyzw;",
        "        temp_323 = fma(temp_174, temp_270.w, fma(temp_270.y, 2.0, -1.00392163));",
        "        temp_324 = fma(temp_177, temp_270.w, fma(temp_270.x, 2.0, -1.00392163));",
        "        temp_325 = fma(temp_180, temp_270.w, fma(temp_270.z, 2.0, -1.00392163));",
        "        temp_326 = inversesqrt(fma(temp_325, temp_325, fma(temp_324, temp_324, temp_323 * temp_323)));",
        "        temp_336 = temp_325 * temp_326;",
        "        temp_337 = temp_323 * temp_326;",
        "        temp_338 = temp_324 * temp_326;",
        "        temp_287 = textureLod(fp_t_cb1114128_1014002C, vec2(du, dv), 0.0).xyzw;",
        "        temp_340 = fma(temp_194, temp_287.w, temp_287.x);",
        "        temp_341 = fma(temp_206, temp_287.w, temp_287.y);",
        "        temp_342 = fma(temp_213, temp_287.w, temp_287.z);",
        "        temp_296 = textureLod(fp_t_cb1114128_10140034, vec2(du, dv), 0.0).xyzw;",
        "        temp_339 = temp_296.y;",
        "        temp_343 = fma(temp_178, temp_296.w, temp_296.x);",
        "        temp_344 = floatBitsToInt(temp_296.z + temp_296.w);",
        "    }",
    ]
    lines[i_163:i_344 + 1] = pure_mat + decal_block

    tex_defs = {}
    for v in ("temp_9", "temp_10", "temp_11", "temp_12", "temp_13", "temp_14", "temp_15"):
        tex_defs[v] = _pop_var(lines, v).replace("vec2(temp_5, temp_6)", "vec2(in_attr3.x, in_attr3.y)")

    norm_lines = [_pop_var(lines, v) for v in ("temp_156", "temp_158", "temp_174", "temp_177", "temp_180")]
    i_61 = next(i for i, l in enumerate(lines) if l.startswith("    temp_61 = "))
    lines[i_61 + 1:i_61 + 1] = norm_lines

    chain_a_vars = [
        "temp_112", "temp_115", "temp_117", "temp_118", "temp_119", "temp_124",
        "temp_134", "temp_138", "temp_139", "temp_140",
        "temp_142", "temp_146", "temp_147", "temp_151", "temp_157",
        "temp_143", "temp_148", "temp_149", "temp_155",
        "temp_350", "temp_351", "temp_352", "temp_355", "temp_356",
    ]
    chain_a = [_pop_var(lines, v) for v in chain_a_vars]
    pre_a = [_pop_var(lines, v) for v in ("temp_111", "temp_113", "temp_133", "temp_141", "temp_144", "temp_145")]
    l_137 = _pop_var(lines, "temp_137")
    em_rest = [_pop_var(lines, v) for v in (
        "temp_353", "temp_354", "temp_380", "temp_381", "temp_383", "temp_384",
        "temp_385", "temp_386", "temp_387", "temp_388", "temp_389",
    )]

    i_110 = next(i for i, l in enumerate(lines) if l.startswith("    temp_110 = "))
    idx_350 = next(i for i, l in enumerate(chain_a) if l.startswith("    temp_350 = "))
    chain_a[idx_350:idx_350] = [tex_defs["temp_13"], tex_defs["temp_14"], tex_defs["temp_15"]]
    head_t9 = [tex_defs["temp_9"]] + [chain_a.pop(0) for _ in range(3)]
    lines[i_110 + 1:i_110 + 1] = (
        [l_137] + head_t9 + [tex_defs["temp_11"], tex_defs["temp_12"]]
        + pre_a + chain_a + [tex_defs["temp_10"]]
    )

    anchor = next(i for i, l in enumerate(lines) if l.startswith("    // Fold the guaranteed mask-7 DBuffer"))
    lines[anchor:anchor] = em_rest

    for idx, l in enumerate(lines):
        if l.startswith("    temp_382 = temp_1 *"):
            lines[idx] = re.sub(r"\btemp_1\b", "gl_FragCoord.y", l)
        elif l.startswith("    temp_390 = temp_0 *"):
            lines[idx] = re.sub(r"\btemp_0\b", "gl_FragCoord.x", l)

    return dead_temp_elim(delay_light_volume(lines))


def gbuffer_28ea_fast(source):
    """Optimize 28eafc8d20dee6f6 (55 -> 36 GPR, 36 -> 48 warps, 786 -> 695 insns):
    sink early texture fetch, collapse mask-7 DBuffer diamond, simplify shadow-mask
    branch, hoist pre-decal emissive terms, and rematerialize tail screen coords."""
    lines = source.copy()
    t28_lines = [_pop_var(lines, v) for v in ("temp_28", "temp_29", "temp_30", "temp_31")]
    i_92 = next(i for i, l in enumerate(lines) if l.startswith("    temp_92 = "))
    lines[i_92:i_92] = t28_lines

    i_148 = next(i for i, l in enumerate(lines) if l == "    temp_148 = floatBitsToInt(temp_125);")
    i_301 = next(i for i, l in enumerate(lines) if l == "    temp_301 = temp_158;")
    lines[i_148:i_301 + 1] = [
        "    // Fold the guaranteed mask-7 DBuffer decal diamond into a single guarded branch.",
        "    temp_292 = temp_139;",
        "    temp_293 = temp_132;",
        "    temp_294 = temp_140;",
        "    temp_295 = floatBitsToInt(temp_147);",
        "    temp_296 = floatBitsToInt(temp_146);",
        "    temp_298 = floatBitsToInt(temp_141);",
        "    temp_299 = 0;",
        "    temp_300 = 0x3F800000;",
        "    temp_301 = floatBitsToInt(temp_145);",
        "    if (temp_142 && floatBitsToInt(texelFetch(fp_t_cb16_20, ivec2(int(trunc(gl_FragCoord.x)), int(trunc(gl_FragCoord.y))), 0).x) != 0)",
        "    {",
        "        precise float du = fma(fma(gl_FragCoord.x + (-(fp_c3.data[129].x)), fp_c3.data[130].z, -0.5) * 2.0, fp_c3.data[66].x, fp_c3.data[66].w);",
        "        precise float dv = fma(fma(gl_FragCoord.y + (-(fp_c3.data[129].y)), fp_c3.data[130].w, -0.5) * -2.0, fp_c3.data[66].y, fp_c3.data[66].z);",
        "        temp_242 = textureLod(fp_t_cb1114128_100C0014, vec2(du, dv), 0.0).xyzw;",
        "        temp_301 = floatBitsToInt(fma(temp_145, temp_242.w, temp_242.x));",
        "        temp_296 = floatBitsToInt(fma(temp_146, temp_242.w, temp_242.y));",
        "        temp_295 = floatBitsToInt(fma(temp_147, temp_242.w, temp_242.z));",
        "        temp_251 = textureLod(fp_t_cb1114128_100C001C, vec2(du, dv), 0.0).xyzw;",
        "        temp_298 = floatBitsToInt(fma(temp_141, temp_251.w, temp_251.x));",
        "        temp_299 = floatBitsToInt(temp_251.y);",
        "        temp_300 = floatBitsToInt(temp_251.z + temp_251.w);",
        "        temp_260 = textureLod(fp_t_cb1114128_100C0018, vec2(du, dv), 0.0).xyzw;",
        "        temp_288 = fma(temp_139, temp_260.w, fma(temp_260.y, 2.0, -1.00392163));",
        "        temp_289 = fma(temp_132, temp_260.w, fma(temp_260.x, 2.0, -1.00392163));",
        "        temp_290 = fma(temp_140, temp_260.w, fma(temp_260.z, 2.0, -1.00392163));",
        "        temp_291 = inversesqrt(fma(temp_290, temp_290, fma(temp_289, temp_289, temp_288 * temp_288)));",
        "        temp_292 = temp_288 * temp_291;",
        "        temp_293 = temp_289 * temp_291;",
        "        temp_294 = temp_290 * temp_291;",
        "    }",
    ]

    i_303 = next(i for i, l in enumerate(lines) if l == "    temp_303 = temp_297;")
    i_302_if2 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_302))")
    lines[i_303:i_302_if2 + 1] = [
        "    temp_305 = 0x3F800000;",
        "    if (temp_302)",
    ]

    em_lines = [_pop_var(lines, v) for v in ("temp_320", "temp_321", "temp_323")]
    em_out = []
    for ch in ("x", "y", "z"):
        oi = next(i for i, l in enumerate(lines) if l.startswith(f"    out_attr0.{ch} = "))
        rhs = lines[oi].split(" = ", 1)[1][:-1]
        em_out.append(f"    precise float em_{ch} = {rhs};")
        lines[oi] = f"    out_attr0.{ch} = em_{ch};"
    anchor = next(i for i, l in enumerate(lines) if l.startswith("    // Fold the guaranteed mask-7 DBuffer"))
    lines[anchor:anchor] = em_lines + em_out

    for idx, l in enumerate(lines):
        if l.startswith("    temp_316 = temp_0 *"):
            lines[idx] = re.sub(r"\btemp_0\b", "gl_FragCoord.y", l)
        elif l.startswith("    temp_317 = temp_1 *"):
            lines[idx] = re.sub(r"\btemp_1\b", "gl_FragCoord.x", l)

    return dead_temp_elim(lines)


def gbuffer_9762_fast(source):
    """Optimize 976276d38af79f48 (61 -> 40 GPR, 32 -> 48 warps, 617 -> 538 insns):
    delay SH3 light-volume pairs, sink indirection texelFetch, collapse mask-7
    DBuffer diamond + specular branches, sink 1-float emissive derivation after SH3,
    and rematerialize instance SSBO offsets."""
    lines = delay_light_volume(source)
    t15_line = _pop_var(lines, "temp_15")
    i_198 = next(i for i, l in enumerate(lines) if l.startswith("    temp_198 = "))
    lines.insert(i_198, t15_line)

    i_64 = next(i for i, l in enumerate(lines) if l == "    temp_64 = temp_58;")
    i_197 = next(i for i, l in enumerate(lines) if l == "    temp_197 = temp_77;")
    lines[i_64:i_197 + 1] = [
        "    // Fold the guaranteed mask-7 DBuffer decal diamond into a single guarded branch.",
        "    temp_189 = temp_39;",
        "    temp_190 = temp_41;",
        "    temp_191 = temp_40;",
        "    temp_192 = temp_60;",
        "    temp_193 = temp_61;",
        "    temp_194 = temp_54;",
        "    temp_195 = temp_59;",
        "    temp_196 = temp_62;",
        "    temp_197 = floatBitsToInt(temp_63);",
        "    if (temp_37 && floatBitsToInt(texelFetch(fp_t_cb16_3C, ivec2(int(trunc(gl_FragCoord.x)), int(trunc(gl_FragCoord.y))), 0).x) != 0)",
        "    {",
        "        precise float du = fma(fma(gl_FragCoord.x + (-(fp_c3.data[129].x)), fp_c3.data[130].z, -0.5) * 2.0, fp_c3.data[66].x, fp_c3.data[66].w);",
        "        precise float dv = fma(fma(gl_FragCoord.y + (-(fp_c3.data[129].y)), fp_c3.data[130].w, -0.5) * -2.0, fp_c3.data[66].y, fp_c3.data[66].z);",
        "        temp_131 = textureLod(fp_t_cb1114128_10140034, vec2(du, dv), 0.0).xyzw;",
        "        temp_185 = fma(temp_39, temp_131.w, fma(temp_131.y, 2.0, -1.00392163));",
        "        temp_186 = fma(temp_40, temp_131.w, fma(temp_131.x, 2.0, -1.00392163));",
        "        temp_187 = fma(temp_41, temp_131.w, fma(temp_131.z, 2.0, -1.00392163));",
        "        temp_188 = inversesqrt(fma(temp_187, temp_187, fma(temp_186, temp_186, temp_185 * temp_185)));",
        "        temp_189 = temp_185 * temp_188;",
        "        temp_190 = temp_187 * temp_188;",
        "        temp_191 = temp_186 * temp_188;",
        "        temp_148 = textureLod(fp_t_cb1114128_10140030, vec2(du, dv), 0.0).xyzw;",
        "        temp_195 = fma(temp_59, temp_148.w, temp_148.x);",
        "        temp_193 = fma(temp_61, temp_148.w, temp_148.y);",
        "        temp_196 = fma(temp_62, temp_148.w, temp_148.z);",
        "        temp_157 = textureLod(fp_t_cb1114128_10140038, vec2(du, dv), 0.0).xyzw;",
        "        temp_194 = fma(temp_54, temp_157.w, temp_157.x);",
        "        temp_192 = fma(temp_60, temp_157.w, temp_157.y);",
        "        temp_197 = floatBitsToInt(fma(temp_63, temp_157.w, temp_157.z));",
        "    }",
    ]

    em_src = [_pop_var(lines, v) for v in ("temp_48", "temp_50", "temp_52", "temp_55", "temp_58")]
    em_decl = [
        lines.pop(next(i for i, l in enumerate(lines) if l.startswith(f"    precise float em_{c} = ")))
        for c in ("x", "y", "z")
    ]
    for idx, l in enumerate(em_src):
        l = re.sub(r"\btemp_46\b", "(((-(fp_c4.data[0].x)) + 1.0) * temp_42)", l)
        l = re.sub(r"\btemp_43\b", "((-(fp_c4.data[0].x)) + 1.0)", l)
        l = re.sub(r"\btemp_25\b", "((-(fp_c6.data[1].z)) + fp_c5.data[2].z)", l)
        em_src[idx] = l

    i_220 = next(i for i, l in enumerate(lines) if l == "    temp_220 = floatBitsToInt(temp_208);")
    i_221 = next(i for i, l in enumerate(lines) if l == "    temp_221 = temp_220;")
    lines[i_220:i_221 + 1] = ["    temp_221 = 0x3F800000;"]

    for tv, res_v, a_v, b_v in (
        ("temp_236", "temp_237", "temp_233", "temp_234"),
        ("temp_239", "temp_240", "temp_235", "temp_238"),
        ("temp_244", "temp_245", "temp_242", "temp_243"),
    ):
        ia = next(i for i, l in enumerate(lines) if l == f"    {tv} = {b_v};")
        ib = next(i for i, l in enumerate(lines) if l == f"    {res_v} = {tv};")
        lines[ia:ib + 1] = [f"    {res_v} = temp_231 ? fma({a_v}, 0.449999988, {b_v}) : {b_v};"]

    for idx, l in enumerate(lines):
        if l.startswith("    out_attr1.w = "):
            lines[idx] = "    out_attr1.w = uintBitsToFloat(fp_s0.data[int(uint(floatBitsToInt(in_attr3.x) * 0x250 + 0x144) >> 2)]);"
        elif l.startswith("    out_attr4.x = "):
            lines[idx] = "    out_attr4.x = float(fp_s0.data[int(uint(floatBitsToInt(in_attr3.x) * 0x250 + 0x1B0) >> 2)]) * 0.00392156886;"

    dith = [_pop_var(lines, v) for v in ("temp_246", "temp_247", "temp_248", "temp_249", "temp_250")]
    i_o3w = next(i for i, l in enumerate(lines) if l.startswith("    out_attr3.w = "))
    lines[i_o3w:i_o3w] = dith

    diff_vars = (
        "temp_231", "temp_232", "temp_233", "temp_234", "temp_235", "temp_237",
        "temp_238", "temp_240", "temp_242", "temp_243", "temp_245",
    )
    diff_lines = [_pop_var(lines, v) for v in diff_vars]
    i_o0x = next(i for i, l in enumerate(lines) if l.startswith("    out_attr0.x = "))
    lines[i_o0x:i_o0x] = em_src + em_decl + diff_lines

    return dead_temp_elim(lines)


def gbuffer_de5d_fast(source):
    """Optimize de5dcd6386e57db7 (53 -> 27 GPR, 36 -> 64 warps, 438 -> 342 insns):
    collapse mask-7 DBuffer diamond, simplify shadow-mask branch, hoist pre-decal
    emissive terms, and sink dither to tail using gl_FragCoord.xy."""
    lines = source.copy()
    dith_lines = []
    for v in ("temp_17", "temp_19", "temp_42", "temp_44", "temp_54"):
        dl = _pop_var(lines, v)
        if v == "temp_17":
            dl = re.sub(r"\btemp_11\b", "gl_FragCoord.y", dl)
        elif v == "temp_19":
            dl = re.sub(r"\btemp_12\b", "gl_FragCoord.x", dl)
        dith_lines.append(dl)

    i_56 = next(i for i, l in enumerate(lines) if l == "    temp_56 = temp_0;")
    i_207 = next(i for i, l in enumerate(lines) if l == "    temp_207 = temp_95;")
    pure_de = [l for l in lines[i_56:i_207] if re.match(r"^    temp_(?:70|71|72) = clamp\(", l)]
    lines[i_56:i_207 + 1] = pure_de + [
        "    // Fold the guaranteed mask-7 DBuffer decal diamond into a single guarded branch.",
        "    temp_199 = temp_49;",
        "    temp_200 = temp_50;",
        "    temp_201 = temp_47;",
        "    temp_202 = floatBitsToInt(temp_55);",
        "    temp_203 = floatBitsToInt(temp_52);",
        "    temp_204 = floatBitsToInt(temp_34);",
        "    temp_205 = floatBitsToInt(temp_70);",
        "    temp_206 = floatBitsToInt(temp_71);",
        "    temp_207 = floatBitsToInt(temp_72);",
        "    if (temp_30 && floatBitsToInt(texelFetch(fp_t_cb16_20, ivec2(int(trunc(gl_FragCoord.x)), int(trunc(gl_FragCoord.y))), 0).x) != 0)",
        "    {",
        "        precise float du = fma(fma(gl_FragCoord.x + (-(fp_c3.data[129].x)), fp_c3.data[130].z, -0.5) * 2.0, fp_c3.data[66].x, fp_c3.data[66].w);",
        "        precise float dv = fma(fma(gl_FragCoord.y + (-(fp_c3.data[129].y)), fp_c3.data[130].w, -0.5) * -2.0, fp_c3.data[66].y, fp_c3.data[66].z);",
        "        temp_142 = textureLod(fp_t_cb1114128_100D0018, vec2(du, dv), 0.0).xyzw;",
        "        temp_195 = fma(temp_49, temp_142.w, fma(temp_142.y, 2.0, -1.00392163));",
        "        temp_196 = fma(temp_47, temp_142.w, fma(temp_142.x, 2.0, -1.00392163));",
        "        temp_197 = fma(temp_50, temp_142.w, fma(temp_142.z, 2.0, -1.00392163));",
        "        temp_198 = inversesqrt(fma(temp_197, temp_197, fma(temp_196, temp_196, temp_195 * temp_195)));",
        "        temp_199 = temp_195 * temp_198;",
        "        temp_200 = temp_197 * temp_198;",
        "        temp_201 = temp_196 * temp_198;",
        "        temp_159 = textureLod(fp_t_cb1114128_100D0014, vec2(du, dv), 0.0).xyzw;",
        "        temp_205 = floatBitsToInt(fma(temp_70, temp_159.w, temp_159.x));",
        "        temp_206 = floatBitsToInt(fma(temp_71, temp_159.w, temp_159.y));",
        "        temp_207 = floatBitsToInt(fma(temp_72, temp_159.w, temp_159.z));",
        "        temp_168 = textureLod(fp_t_cb1114128_100D001C, vec2(du, dv), 0.0).xyzw;",
        "        temp_202 = floatBitsToInt(fma(temp_55, temp_168.w, temp_168.x));",
        "        temp_203 = floatBitsToInt(fma(temp_52, temp_168.w, temp_168.y));",
        "        temp_204 = floatBitsToInt(fma(temp_34, temp_168.w, temp_168.z));",
        "    }",
    ]

    i_31a = next(i for i, l in enumerate(lines) if l == "    if (!temp_31)")
    i_31b = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_31))")
    lines[i_31a:i_31b + 1] = [
        "    temp_209 = 0x3F800000;",
        "    if (temp_31)",
    ]

    em_de = [_pop_var(lines, v) for v in ("temp_220", "temp_221", "temp_222", "temp_223", "temp_224", "temp_225")]
    em_out = []
    for ch in ("x", "y", "z"):
        oi = next(i for i, l in enumerate(lines) if l.startswith(f"    out_attr0.{ch} = "))
        rhs = lines[oi].split(" = ", 1)[1][:-1]
        em_out.append(f"    precise float em_{ch} = {rhs};")
        lines[oi] = f"    out_attr0.{ch} = em_{ch};"
    anchor = next(i for i, l in enumerate(lines) if l.startswith("    // Fold the guaranteed mask-7 DBuffer"))
    lines[anchor:anchor] = em_de + em_out

    i_o3w = next(i for i, l in enumerate(lines) if l.startswith("    out_attr3.w = "))
    lines[i_o3w:i_o3w] = dith_lines
    return dead_temp_elim(lines)


def gbuffer_ac23_fast(source):
    """Optimize ac23cdb660b307dc (57 -> 39 GPR, 32 -> 48 warps):
    delay SH3 light-volume pairs, sink early indirection/material textures to first
    use, and rematerialize tail dither gl_FragCoord.xy."""
    lines = dead_temp_elim(delay_light_volume(fold_decals(source)))
    for idx, l in enumerate(lines):
        if l.startswith("    temp_142 = temp_1 *"):
            lines[idx] = re.sub(r"\btemp_1\b", "gl_FragCoord.y", l)
        elif l.startswith("    temp_146 = temp_0 *"):
            lines[idx] = re.sub(r"\btemp_0\b", "gl_FragCoord.x", l)
    t18_line = _pop_var(lines, "temp_18")
    i_u18 = next(i for i, l in enumerate(lines) if re.search(r"\btemp_18\b", l) and not DECL_RE.fullmatch(l))
    lines.insert(i_u18, t18_line)
    t13_lines = [_pop_var(lines, v) for v in ("temp_13", "temp_14", "temp_15", "temp_16")]
    i_u13 = next(i for i, l in enumerate(lines) if re.search(r"\btemp_1[3456]\b", l) and not DECL_RE.fullmatch(l))
    lines[i_u13:i_u13] = t13_lines
    return dead_temp_elim(lines)


def gbuffer_931d_fast(source):
    """Optimize 931d5cee7d78b6d5 (26 -> 24 GPR, 246 -> 238 insns, 13 -> 10 SFUs):
    factor scrolling noise UV multiples, collapse 4+4 noise sums early, and replace
    exp2(log2(abs(x)) * 10.0) on clamped [0,1] input with exact 4-FMUL pow10."""
    lines = source.copy()
    t4_line = _pop_var(lines, "temp_4")
    i_t5 = next(i for i, l in enumerate(lines) if l.startswith("    temp_5 = "))
    i_t9 = next(i for i, l in enumerate(lines) if l.startswith("    temp_9 = "))
    i_t13 = next(i for i, l in enumerate(lines) if l.startswith("    temp_13 = "))

    def _factor_uv(line, u_scale, u_var, v_scale, v_var):
        line = re.sub(rf"fma\(temp_0, {re.escape(u_scale)}, ([^)]+)\)", rf"({u_var} + \1)", line)
        line = re.sub(rf"fma\(temp_1, {re.escape(v_scale)}, ([^)]+)\)", rf"({v_var} + \1)", line)
        line = re.sub(r"fma\(temp_2, -0\.100000001, (\([^)]+\))\)", r"(\1 + t_neg)", line)
        return line.replace("fp_c3.data[143].y", "bias")

    g1 = [_factor_uv(l, "fp_c5.data[19].x", "u0", "fp_c5.data[19].x", "v0") for l in lines[i_t5:i_t9]]
    g2 = [_factor_uv(l, "fp_c5.data[19].w", "u1", "fp_c5.data[20].x", "v1") for l in lines[i_t9:i_t13]]
    lines[i_t5:i_t13] = [
        "    precise float t_neg = -(temp_3);",
        "    precise float bias = fp_c3.data[143].y;",
        "    precise float u0 = temp_0 * fp_c5.data[19].x;",
        "    precise float v0 = temp_1 * fp_c5.data[19].x;",
        *g1,
        "    precise float n_sum1 = temp_5 + temp_6 + (temp_7 + temp_8);",
        "    precise float u1 = temp_0 * fp_c5.data[19].w;",
        "    precise float v1 = temp_1 * fp_c5.data[20].x;",
        *g2,
        "    precise float n_sum2 = temp_9 + temp_10 + (temp_11 + temp_12);",
        t4_line,
    ]
    for i, l in enumerate(lines):
        if l.startswith("    temp_34 = "):
            lines[i] = (
                l.replace("temp_5 + temp_6 + (temp_7 + temp_8)", "n_sum1")
                .replace("temp_9 + temp_10 + (temp_11 + temp_12)", "n_sum2")
            )
        elif l.startswith("    temp_38 = "):
            m_tail = re.search(r"(\* \(temp_37 \* [^;]+\));$", l)
            if not m_tail:
                raise ValueError("Expected pow10 tail multiplier in temp_38")
            lines[i:i + 1] = [
                "    precise float p2 = temp_35 * temp_35;",
                "    precise float p4 = p2 * p2;",
                f"    temp_38 = (p4 * p4 * p2) {m_tail[1]};",
            ]
            break
    return dead_temp_elim(lines)


# --- Rule table pinned to upstream v0.1.6 o2n_xlate .glsl.gz digests ---------

EXTRA_SPECS = [
    ("59b1c35043607230", "@shadow_ps:fast", "b88a559f1f47691a", "eed8c532348e45a8",
     shadow_q2_simple_dedup, "CSM ShadowQuality=2 deduplicated SSS textureGather"),
    ("6b5b1356c9e6d584", "@shadow_ps:fast", "1b43b141095d691b", "ab64f3db3e7ea0e9",
     shadow_q2_simple_dedup, "PerObject/Spot ShadowQuality=2 deduplicated SSS textureGather"),
    ("86406fa5ece952f0", "@shadow_ps:fast", "9a90b7892b1b0816", "df01251cbb244e43",
     shadow_q2_profile_dedup, "CSM ShadowQuality=2 SubsurfaceProfile deduplicated SSS textureGather"),
    ("96a3841b12195e40", "@shadow_ps:fast", "9988a7c48f96b865", "d71f4422310c8e0b",
     shadow_q2_profile_dedup, "PerObject/Spot ShadowQuality=2 SubsurfaceProfile deduplicated SSS textureGather"),
    ("ec0e38e914d6f1aa", "@bloom_ps:fast", "61495e9e61ebb8d5", "161eb9194f45e16b",
     bloom_downsample_fast, "640x360 HDR bloom 1-tap centered bilinear downsample"),
    ("5603441cee0facd1", "@ui_ps:fast", "7edfd83f9ab8fa47", "4a9f256df5bb9156",
     ui_simple_color_fast, "SimpleElement color UI exact gamma==1/black/white/grey fast path"),
    ("802e87f55c68407c", "@ui_ps:fast", "3eb80f06fb1fbf1b", "dd8f0a622b45e0ef",
     ui_simple_tex_fast, "SimpleElement texture UI factored blend + exact gamma==1 fast path"),
    ("e4b975e7d58e7c8d", "@gbuffer:fast", "31c39511e7816481", "d215dc65521b8bc1",
     gbuffer_e4b9_fast, "decals, light volume, phase-ordered material (79->44 GPR)"),
    ("28eafc8d20dee6f6", "@gbuffer:fast", "e758d70eb4f18520", "e3f15a4bd28baaf8",
     gbuffer_28ea_fast, "decals and hoisted emissive (55->36 GPR)"),
    ("976276d38af79f48", "@gbuffer:fast", "96054fe884625cec", "369626b7e1532543",
     gbuffer_9762_fast, "decals, light volume, sunk emissive (61->40 GPR)"),
    ("de5dcd6386e57db7", "@gbuffer:fast", "0710b6b97d44d638", "1ace618ea0668eea",
     gbuffer_de5d_fast, "decals, hoisted emissive, sunk dither (53->27 GPR)"),
    ("ac23cdb660b307dc", "@gbuffer:fast", "585acb55cb6d2ebf", "67204201502a5945",
     gbuffer_ac23_fast, "light volume and sunk textures (57->39 GPR)"),
    ("931d5cee7d78b6d5", "@gbuffer:fast", "98319f1847a1f4e7", "7520e920adc5e11e",
     gbuffer_931d_fast, "sky noise UV factoring and exact pow10 (26->24 GPR, -3 SFU)"),
]

RULES = {
    (orig_hash, group_name): (in_digest, transform)
    for orig_hash, group_name, in_digest, _out_hash, transform, _desc in EXTRA_SPECS
}


def _load_source_bytes(sources, key):
    """Read uncompressed GLSL UTF-8 bytes from a folder Path/str or mapping."""
    if isinstance(sources, Mapping):
        if key not in sources:
            return None
        val = sources[key]
        if isinstance(val, str):
            return val.encode("utf-8")
        if isinstance(val, (bytes, bytearray)):
            raw = bytes(val)
            return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        raise TypeError(f"Unsupported source type for {key}: {type(val).__name__}")

    folder = Path(sources)
    gz_path = folder / f"{key}.glsl.gz"
    if gz_path.exists():
        return gzip.decompress(gz_path.read_bytes())
    raw_path = folder / f"{key}.glsl"
    if raw_path.exists():
        return raw_path.read_bytes()
    return None


def generate_ps_extra_swaps(sources, out_dir):
    """Generate extra Switch 1 fragment shader replacements into out_dir.

    Args:
        sources: Path/str directory of `<orig_hash>.glsl.gz` (or `.glsl`) files,
            or a mapping `{orig_hash: glsl_text_or_bytes}`.
        out_dir: Destination directory for `<swap_hash>.glsl` files (or None to dry-run).

    Returns:
        List of `(orig_hash, swap_hash, group_name, desc)` tuples for all generated swaps.
    """
    pending = {}
    results = []
    for orig_hash, group_name, expected_in, expected_out, transform, desc in EXTRA_SPECS:
        data = _load_source_bytes(sources, orig_hash)
        if data is None:
            print(f"Skipping missing translation {orig_hash}.glsl.gz")
            continue
        if digest(data) != expected_in:
            raise ValueError(
                f"Unexpected translation for {orig_hash}, expected {expected_in}, got {digest(data)}"
            )
        lines = transform(data.decode("utf-8").splitlines())
        result = ("\n".join(lines) + "\n").encode("utf-8")
        swap_hash = digest(result)
        if swap_hash != expected_out:
            raise ValueError(f"{orig_hash} expected {expected_out}, got {swap_hash}")
        pending[swap_hash] = result
        results.append((orig_hash, swap_hash, group_name, desc))

    if pending and out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        for swap_hash, result in pending.items():
            (out_path / f"{swap_hash}.glsl").write_bytes(result)
    return results


def swaps():
    """Use patches 46-47 as authority for destination hashes, matching prepare_shaders.py."""
    for path in sorted((PROFILE / "patches").glob("*.ini")):
        if path.name[:2] in ("46", "47"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("shader_swap"):
                    option, key, destination = line.split("=", 1)[1].split()[:3]
                    expected, transform = RULES[key, option]
                    yield key, expected, transform, destination


def prepare(folder, out):
    pending = {}
    for key, expected, transform, destination in swaps():
        data = _load_source_bytes(folder, key)
        if data is None:
            print(f"Skipping missing translation {key}.glsl.gz")
            continue
        if digest(data) != expected:
            raise ValueError(f"Unexpected translation for {key}, expected {expected}, got {digest(data)}")
        lines = transform(data.decode("utf-8").splitlines())
        result = ("\n".join(lines) + "\n").encode("utf-8")
        if digest(result) != destination:
            raise ValueError(f"{key} expected {destination}, got {digest(result)}")
        pending[destination] = result

    if pending:
        out.mkdir(parents=True, exist_ok=True)
        for destination, result in pending.items():
            (out / (destination + ".glsl")).write_bytes(result)
    print(f"Prepared {len(pending)} extra PS shaders in {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glsl_dir", type=Path)
    parser.add_argument("--out", type=Path, default=PROFILE / "custom_shaders")
    args = parser.parse_args()
    prepare(args.glsl_dir, args.out)


if __name__ == "__main__":
    main()
