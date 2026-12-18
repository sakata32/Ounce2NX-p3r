"""Rebuild clean-room Switch 1 fragment shader replacements from hash-pinned P3R translations.

Targets upstream Ounce2NX v0.1.6 o2n_xlate GLSL directly with standard GLSL 450
uniform/SSBO/static-sampler bindings (zero o2nLoad, zero custom uam builtins,
100% .json ABI parity). Contains no copyrighted shader source -- only structural
optimizations, live-range restructuring, branch folding, and loop bounds.

Original P3R fragment shader optimization techniques credited to P4rfa1t/Ounce2NX (MIT).
"""

import argparse
import gzip
import hashlib
from pathlib import Path
import re


PROFILE = Path(__file__).resolve().parent
TEMP_RE = re.compile(r"\btemp_\d+\b")
DECL_RE = re.compile(r"^    (?:precise )?\w+ (temp_\d+);$")


def digest(data):
    return hashlib.sha256(data).hexdigest()[:16]


def dedent_block(lines, shift):
    if shift == 0:
        return list(lines)
    if shift > 0:
        pad = "    " * shift
        return [pad + line if line else line for line in lines]
    cut = -4 * shift
    prefix = " " * cut
    return [line[cut:] if line.startswith(prefix) else line for line in lines]


def dead_temp_elim(lines):
    """Exact backward reachability over temp_* assignments.

    Eliminates provably dead temporaries, dead textureLod fetches, and phantom
    loop-carried register cycles while preserving all outputs, control flow,
    side effects, and implicit-derivative texture/dFd* calls.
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


def auto_fuse_predicates(lines, only_vars=None):
    """Fuse runs of `if (P)` / `if (!P)` at identical indent separated only by pure assignments."""
    out = []
    i = 0
    while i < len(lines):
        m = re.fullmatch(r"( +)if \((!?)(temp_\d+)\)", lines[i])
        if m and (only_vars is None or m[3] in only_vars) and i + 1 < len(lines) and lines[i + 1] == m[1] + "{":
            pad, neg, var = m[1], m[2], m[3]
            test = f"if ({neg}{var})"
            opp = f"if ({'' if neg else '!'}{var})"
            end = lines.index(pad + "}", i + 1)
            if (
                (end + 1 < len(lines) and lines[end + 1].startswith(pad + "else"))
                or any(re.search(rf"\b{var}\s*=", s) for s in lines[i + 2:end])
            ):
                out.append(lines[i])
                i += 1
                continue

            j = end + 1
            last_end = end
            count = 1
            while j < len(lines):
                mj = re.fullmatch(r"( +)if \((!?)(temp_\d+)\)", lines[j])
                if mj and mj[1] == pad and mj[3] == var and j + 1 < len(lines) and lines[j + 1] == pad + "{":
                    ej = lines.index(pad + "}", j + 1)
                    if (
                        (ej + 1 < len(lines) and lines[ej + 1].startswith(pad + "else"))
                        or any(re.search(rf"\b{var}\s*=", s) for s in lines[j + 2:ej])
                    ):
                        break
                    count += 1
                    last_end = ej
                    j = ej + 1
                elif (
                    lines[j].startswith(pad + "temp_")
                    and lines[j].endswith(";")
                    and not lines[j].startswith(pad + f"{var} =")
                    and "texture" not in lines[j]
                ):
                    j += 1
                else:
                    break

            if count >= 2:
                yes, no = [], []
                k = i
                while k <= last_end:
                    s = lines[k].strip()
                    if s in (test, opp) and lines[k].startswith(pad) and not lines[k].startswith(pad + " "):
                        ek = lines.index(pad + "}", k + 1)
                        branch = yes if s == test else no
                        branch.extend(lines[k + 2:ek])
                        k = ek + 1
                    else:
                        yes.append("    " + lines[k])
                        no.append("    " + lines[k])
                        k += 1
                out.extend([f"{pad}{test}", f"{pad}{{"] + yes + [f"{pad}}}"])
                if no:
                    out.extend([f"{pad}else", f"{pad}{{"] + no + [f"{pad}}}"])
                i = last_end + 1
                continue

        out.append(lines[i])
        i += 1
    return out


# --- 37-ambient-occlusion ----------------------------------------------------

def ao_fast(source):
    """Drop the two innermost AO directions (12 -> 8 depth taps) and renormalize."""
    lines = source.copy()
    direction = "fma((-(max("
    sum_idx = next(i for i, l in enumerate(lines) if direction in l and "* 0.166663885;" in l)
    terms = lines[sum_idx].split(direction)
    if len(terms) != 7:
        raise ValueError(f"Expected 6 AO directions, found {len(terms) - 1}")
    prefix = direction.join(terms[:5])
    lines[sum_idx:sum_idx + 1] = [
        "    // Four directions, two radii per direction. Keep the normal-aware resolve.",
        prefix + "9.99999975E-05)))) * 0.24999375;",
    ]
    return dead_temp_elim(lines)


def ao_off(source):
    """Write full visibility (1.0) in the scalar AO target."""
    main_idx = source.index("void main()")
    return source[:main_idx + 2] + [
        "    // White means unoccluded in the scalar AO target.",
        "    out_attr0 = vec4(1.0);",
        "    return;",
        "}",
    ]


# --- 38-reflections ----------------------------------------------------------

SKY_LUMINANCE = (
    "fma(fp_c4.data[187].z, 0.109999999, "
    "fma(fp_c4.data[187].x, 0.300000012, fp_c4.data[187].y * 0.589999974))"
)


def _sky_blend_block(pad, dir_vec, norm_var, lod_expr, primary_tex, blend_tex,
                     out_lum, out_r, out_g, out_b, out_sr, out_sg, out_sb, weight_var):
    """Clean dual-sky cubemap blend preserving static sampler ABI and exact math."""
    p = pad
    return [
        f"{p}{{",
        f"{p}    precise vec3 skyDir = {dir_vec} * {norm_var};",
        f"{p}    precise float skyLod = {lod_expr};",
        f"{p}    precise vec3 sky = textureLod({primary_tex}, skyDir, skyLod).xyz;",
        f"{p}    if (0.0 < fp_c5.data[0].w)",
        f"{p}    {{",
        f"{p}        precise vec3 other = textureLod({blend_tex}, skyDir, skyLod).xyz;",
        f"{p}        sky = fma(other - sky, vec3(fp_c5.data[0].w), sky);",
        f"{p}    }}",
        f"{p}    sky *= fp_c4.data[187].xyz;",
        f"{p}    bool stationary = fp_c5.data[0].z < 1.0;",
        f"{p}    {out_lum} = stationary ? {SKY_LUMINANCE} * fp_c5.data[1].x : 0.0;",
        f"{p}    {out_r} = stationary ? 0.0 : sky.x;",
        f"{p}    {out_g} = stationary ? 0.0 : sky.y;",
        f"{p}    {out_b} = stationary ? 0.0 : sky.z;",
        f"{p}    {out_sr} = stationary ? {weight_var} * sky.x : 0.0;",
        f"{p}    {out_sg} = stationary ? {weight_var} * sky.y : 0.0;",
        f"{p}    {out_sb} = stationary ? {weight_var} * sky.z : 0.0;",
        f"{p}}}",
    ]


def _capture_sky_block(pad, dir_vec, inv_expr, lod_expr, primary_tex, blend_tex,
                       out_lum, base_lum, weight_lum,
                       out_r, out_g, out_b,
                       out_sr, out_sg, out_sb, base_sr, base_sg, base_sb, weight_spec):
    """Clean dual-sky cubemap blend for the capture-loop reflection shader."""
    p = pad
    return [
        f"{p}if (temp_333)",
        f"{p}{{",
        f"{p}    precise float invMax = {inv_expr};",
        f"{p}    precise float skyLod = {lod_expr};",
        f"{p}    precise vec3 skyDir = {dir_vec} * invMax;",
        f"{p}    precise vec3 sky = textureLod({primary_tex}, skyDir, skyLod).xyz;",
        f"{p}    if (0.0 < fp_c5.data[0].w)",
        f"{p}    {{",
        f"{p}        precise vec3 other = textureLod({blend_tex}, skyDir, skyLod).xyz;",
        f"{p}        sky = fma(other - sky, vec3(fp_c5.data[0].w), sky);",
        f"{p}    }}",
        f"{p}    sky *= fp_c4.data[187].xyz;",
        f"{p}    if (1.0 > fp_c5.data[0].z)",
        f"{p}    {{",
        f"{p}        {out_lum} = fma({SKY_LUMINANCE} * fp_c5.data[1].x, {weight_lum}, {base_lum});",
        f"{p}        {out_r} = 0.0;",
        f"{p}        {out_g} = 0.0;",
        f"{p}        {out_b} = 0.0;",
        f"{p}        {out_sr} = fma({weight_spec}, sky.x, {base_sr});",
        f"{p}        {out_sg} = fma({weight_spec}, sky.y, {base_sg});",
        f"{p}        {out_sb} = fma({weight_spec}, sky.z, {base_sb});",
        f"{p}    }}",
        f"{p}    else",
        f"{p}    {{",
        f"{p}        {out_r} = sky.x;",
        f"{p}        {out_g} = sky.y;",
        f"{p}        {out_b} = sky.z;",
        f"{p}    }}",
        f"{p}}}",
    ]


def _environment(source, *, lite):
    lines = source.copy()

    # Early exit for unlit/skybox pixels (shading model 0).
    i_t27 = next(i for i, l in enumerate(lines) if l == "    temp_27 = int(temp_25) & 15;")
    lines[i_t27 + 1:i_t27 + 1] = [
        "    if (temp_27 == 0)",
        "    {",
        "        out_attr0 = vec4(0.0);",
        "        return;",
        "    }",
    ]

    for i, l in enumerate(lines):
        if l.startswith("    temp_37 = temp_29 == 9 ||"):
            lines[i] = "    temp_37 = temp_27 >= 2 && temp_27 <= 9;"
        elif l == "    temp_82 = temp_27 != 0;":
            lines[i] = "    temp_82 = true;"

    # Direct subsurface model checks (models 5 and 9).
    g1_a = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_30))")
    g1_b = next(i for i in range(g1_a, g1_a + 30) if lines[i] == "    if (!temp_58 && !temp_57 || temp_56)")
    lines[g1_a:g1_b + 1] = [
        "    bool applySubsurface = temp_27 == 9 || temp_27 == 5;",
        "    if (applySubsurface)",
    ]

    g2_a = next(i for i, l in enumerate(lines) if l == "        if (!(!temp_30))")
    g2_end = lines.index("        }", next(i for i in range(g2_a, g2_a + 45) if lines[i] == "        else"))
    lines[g2_a:g2_end + 1] = [
        "        temp_272 = 0;",
        "        if (applySubsurface && !(0.0 != fp_c4.data[207].z))",
        "        {",
        "            temp_272 = floatBitsToInt(fma(temp_268, 0.109999999, fma(temp_266, 0.300000012, temp_267 * 0.589999974)));",
        "        }",
    ]

    # Unwrap the dead `temp_82` (model != 0) guards.
    while True:
        idx = next((i for i, l in enumerate(lines) if l == "    if (!temp_82)"), None)
        if idx is None:
            break
        end = lines.index("    }", idx)
        lines[idx:end + 1] = []
    i_82 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_82))")
    i_82_end = lines.index("    }", i_82)
    lines[i_82:i_82_end + 1] = dedent_block(lines[i_82 + 2:i_82_end], -1)

    # Early exit for hair (shading model 7) right after diffuse lighting.
    i_g7 = next(i for i, l in enumerate(lines) if l == "    if (!(!(temp_27 >= 7)))")
    i_refl = next(i for i in range(i_g7, i_g7 + 30) if lines[i] == "        if (!(!temp_82) || temp_294)")
    i_refl_end = lines.index("        }", i_refl)
    i_outer_end = lines.index("    }", i_refl_end)
    refl_body = dedent_block(lines[i_refl + 2:i_refl_end], -2)
    lines[i_g7:i_outer_end + 1] = [
        "    if (temp_27 == 7)",
        "    {",
        "        out_attr0 = vec4(temp_281, temp_282, temp_283, intBitsToFloat(temp_284));",
        "        return;",
        "    }",
    ] + refl_body

    # Strip both empty capture loops (capture count fed nothing else).
    l1_a = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_359))")
    l1_b = next(i for i in range(l1_a, l1_a + 25) if lines[i] == "    temp_372 = false;")
    lines[l1_a:l1_b + 1] = ["    // The capture count fed only two empty loops. Keep both sky cube blends."]
    l2_a = next(i for i, l in enumerate(lines) if l == "        if (!(!temp_359))")
    l2_b = next(i for i in range(l2_a, l2_a + 25) if lines[i] == "        temp_497 = false;")
    lines[l2_a:l2_b + 1] = []

    # Delay clear-coat SSR RGB attenuation until after base sky blend.
    i_ssr = next(i for i, l in enumerate(lines) if l == "    if (temp_81)")
    i_ssr_e = next(i for i in range(i_ssr, i_ssr + 55) if lines[i] == "    temp_368 = temp_367;")
    lines[i_ssr:i_ssr_e + 1] = [
        "    temp_362 = temp_81 ? temp_348 : fma(temp_39, temp_331, temp_348);",
    ]
    i_t475 = next(i for i, l in enumerate(lines) if l.startswith("    temp_475 = fma("))
    lines[i_t475:i_t475] = [
        "    temp_358 = temp_81 ? temp_328 : fma(temp_39, -temp_328, temp_328);",
        "    temp_365 = temp_81 ? temp_329 : fma(temp_39, -temp_329, temp_329);",
        "    temp_368 = temp_81 ? temp_330 : fma(temp_39, -temp_330, temp_330);",
    ]

    # Delay clear-coat BRDF LUT lookup into the clear-coat branch.
    i_cc_tex = next(i for i, l in enumerate(lines) if "temp_467 = textureLod(" in l)
    cc_lut_tex = lines[i_cc_tex].strip()
    i_cc_lut = i_cc_tex - 2
    assert lines[i_cc_lut] == "    if (!temp_81)"
    i_cc_lut_e = lines.index("    }", i_cc_lut)
    lines[i_cc_lut:i_cc_lut_e + 1] = []
    # Remove the redundant pre-branch temp_480/481 copies.
    i_t480 = next(i for i, l in enumerate(lines) if l == "    temp_480 = temp_465;")
    i_t481 = next(i for i, l in enumerate(lines) if l == "    temp_481 = temp_466;")
    assert i_t480 >= 4 and lines[i_t480 - 4] == "    if (!temp_81)"
    lines[i_t480 - 4:i_t481 + 1] = []

    i_cc_main = next(
        i for i, l in enumerate(lines)
        if l == "    if (!temp_81)" and i + 2 < len(lines) and "temp_490 = " in lines[i + 2]
    )
    lines[i_cc_main + 2:i_cc_main + 2] = [
        "        " + cc_lut_tex,
        "        temp_480 = temp_467.x;",
        "        temp_481 = temp_467.y;",
    ]

    # Fuse both sky cubemap blends.
    s1_if = next(i for i, l in enumerate(lines) if l == "    if (!temp_333)")
    s1_else = lines.index("    else", s1_if)
    s1_end = lines.index("    }", s1_else)
    lines[s1_else + 1:s1_end + 1] = _sky_blend_block(
        "    ",
        "vec3(temp_343, temp_345, temp_344)",
        "(1.0 / max(abs(temp_344), max(abs(temp_343), abs(temp_345))))",
        "(-(fma(log2(max(temp_7, 0.00100000005)), -1.20000005, 1.0))) + (fp_c5.data[0].x + -1.0)",
        "fp_t_cb1114128_10100014", "fp_t_cb1114128_10110018",
        "temp_374", "temp_375", "temp_376", "temp_377",
        "temp_378", "temp_379", "temp_380", "temp_369",
    )

    s2_if = next(i for i, l in enumerate(lines) if l == "        if (!temp_333)")
    s2_else = lines.index("        else", s2_if)
    s2_end = lines.index("        }", s2_else)
    lines[s2_else + 1:s2_end + 1] = _sky_blend_block(
        "        ",
        "vec3(temp_338, temp_337, temp_339)",
        "(1.0 / max(abs(temp_339), max(abs(temp_338), abs(temp_337))))",
        "fp_c5.data[0].x + -1.0 + (-(fma(log2(max(temp_42, 0.00100000005)), -1.20000005, 1.0)))",
        "fp_t_cb1114128_10100014", "fp_t_cb1114128_10110018",
        "temp_499", "temp_502", "temp_500", "temp_501",
        "temp_503", "temp_504", "temp_505", "temp_494",
    )

    if lite:
        # Share sky SH coefficients between diffuse lighting and reflection irradiance,
        # evaluating one channel at a time (including model 6 back-face SH).
        m6_a = next(i for i, l in enumerate(lines) if l == "    if (!temp_154)")
        m6_e = lines.index("    }", m6_a)
        m6_r = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_160 = "))
        m6_g = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_161 = "))
        m6_b = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_165 = "))
        lines[m6_a:m6_e + 1] = []

        i_t264 = next(i for i, l in enumerate(lines) if l.startswith("    temp_264 = max(0.0,"))
        sh_r = lines[i_t264].split(" = ", 1)[1][:-1]
        l_b = lines[i_t264 + 1]
        sh_b = l_b[l_b.index("max(0.0,"):l_b.index(" * fp_c4.data[187].z")]
        l_g = lines[i_t264 + 3]
        sh_g = l_g[l_g.index("max(0.0,"):l_g.index(" * fp_c4.data[187].y")]

        def remap_m6(stmt):
            stmt = stmt.replace("temp_177", "(temp_245 * uintBitsToFloat(fp_s0.data[21]))")
            for old, new in (
                ("temp_173", "temp_245"), ("temp_174", "temp_247"), ("temp_175", "temp_252"),
                ("temp_176", "temp_253"), ("temp_178", "temp_255"),
                ("temp_160", "temp_180"), ("temp_161", "temp_181"), ("temp_165", "temp_182"),
            ):
                stmt = stmt.replace(old, new)
            return stmt

        lines[i_t264:i_t264 + 4] = [
            "    // Evaluate diffuse and reflection sky SH irradiance one channel at a time.",
            "    temp_180 = 0.0;",
            "    temp_181 = 0.0;",
            "    temp_182 = 0.0;",
            f"    precise float captureR = {sh_r};",
            f"    if (temp_27 == 6) {{ {remap_m6(m6_r)} }}",
            "    temp_264 = captureR;",
            "    temp_266 = fma(fma(temp_157, captureR * fp_c4.data[187].x, temp_261), temp_251, temp_180) * fp_c4.data[135].y;",
            f"    precise float captureG = {sh_g};",
            f"    if (temp_27 == 6) {{ {remap_m6(m6_g)} }}",
            "    temp_267 = fma(fma(temp_157, captureG * fp_c4.data[187].y, temp_258 * fp_c3.data[0].y), temp_260, temp_181) * fp_c4.data[135].y;",
            f"    precise float captureB = {sh_b};",
            f"    if (temp_27 == 6) {{ {remap_m6(m6_b)} }}",
            "    temp_265 = fma(fma(temp_157, captureB * fp_c4.data[187].z, temp_258 * fp_c3.data[0].z), temp_263, temp_182);",
        ]

        i_t299 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_299))")
        i_t299_e = lines.index("    }", i_t299)
        tint = (
            "fma(captureB * fp_c4.data[187].z, 0.109999999, "
            "fma(captureR * fp_c4.data[187].x, 0.300000012, captureG * fp_c4.data[187].y * 0.589999974))"
        )
        lines[i_t299:i_t299_e + 1] = [
            "    if (temp_299)",
            "    {",
            f"        temp_309 = fma(temp_286, fp_c4.data[135].z, sqrt(fma(temp_36, temp_36, fma(temp_34, temp_34, temp_35 * temp_35))) * {tint});",
            "    }",
        ]

    return dead_temp_elim(auto_fuse_predicates(lines))


def environment_fast(source):
    return _environment(source, lite=False)


def environment_lite(source):
    return _environment(source, lite=True)


def _capture(source, *, lite):
    lines = source.copy()

    # Early exit for unlit/skybox pixels (shading model 0).
    i_t24 = next(i for i, l in enumerate(lines) if l == "    temp_24 = int(temp_23) & 15;")
    lines[i_t24 + 1:i_t24 + 1] = [
        "    if (temp_24 == 0)",
        "    {",
        "        out_attr0 = vec4(0.0);",
        "        return;",
        "    }",
    ]

    for i, l in enumerate(lines):
        if l.startswith("    temp_36 = temp_26 == 9 ||"):
            lines[i] = "    temp_36 = temp_24 >= 2 && temp_24 <= 9;"
        elif l == "    temp_84 = temp_24 != 0;":
            lines[i] = "    temp_84 = true;"

    # Direct subsurface model checks (models 5 and 9).
    g1_a = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_27))")
    g1_b = next(i for i in range(g1_a, g1_a + 30) if lines[i] == "    if (!temp_55 && !temp_54 || temp_53)")
    lines[g1_a:g1_b + 1] = [
        "    bool applySubsurface = temp_24 == 9 || temp_24 == 5;",
        "    if (applySubsurface)",
    ]

    g2_a = next(i for i, l in enumerate(lines) if l == "        if (!(!temp_27))")
    g2_end = lines.index("        }", next(i for i in range(g2_a, g2_a + 45) if lines[i] == "        else"))
    lines[g2_a:g2_end + 1] = [
        "        temp_251 = 0;",
        "        if (applySubsurface && !(0.0 != fp_c4.data[207].z))",
        "        {",
        "            temp_251 = floatBitsToInt(fma(temp_246, 0.109999999, fma(temp_244, 0.300000012, temp_245 * 0.589999974)));",
        "        }",
    ]

    # Unwrap dead `temp_84` (model != 0) guards.
    i_n84 = next(i for i, l in enumerate(lines) if l == "    if (!temp_84)")
    i_n84_e = lines.index("    }", i_n84)
    lines[i_n84:i_n84_e + 1] = []
    i_84 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_84))")
    i_84_e = lines.index("    }", i_84)
    lines[i_84:i_84_e + 1] = dedent_block(lines[i_84 + 2:i_84_e], -1)

    # Early exit for hair (shading model 7) right after diffuse lighting.
    i_g7 = next(i for i, l in enumerate(lines) if l == "    if (!(!(temp_24 >= 7)))")
    i_refl = next(i for i in range(i_g7, i_g7 + 30) if lines[i] == "        if (!(!temp_84) || temp_275)")
    i_refl_end = lines.index("        }", i_refl)
    i_outer_end = lines.index("    }", i_refl_end)
    refl_body = dedent_block(lines[i_refl + 2:i_refl_end], -2)
    lines[i_g7:i_outer_end + 1] = [
        "    if (temp_24 == 7)",
        "    {",
        "        out_attr0 = vec4(temp_262, temp_263, temp_264, intBitsToFloat(temp_265));",
        "        return;",
        "    }",
    ] + refl_body

    # A tile without captures never reads the capture list offset.
    i_t286 = next(i for i, l in enumerate(lines) if l.startswith("    temp_286 = texelFetch(fp_t_cb16_8, temp_280 + 1).x;"))
    t286_line = lines.pop(i_t286)
    i_t317 = next(i for i, l in enumerate(lines) if l.startswith("    temp_317 = min(floatBitsToUint(texelFetch(fp_t_cb16_8, temp_280).x)"))
    lines[i_t317 + 1:i_t317 + 1] = [
        "    temp_286 = 0.0;",
        "    if (temp_317 != 0u)",
        "    {",
        "    " + t286_line,
        "    }",
    ]

    # Clean loop exits: accumulators hold the last completed iteration on both exit and break.
    e1_a = next(i for i, l in enumerate(lines) if l == "        if (!temp_402)")
    e1_if_end = lines.index("    }", e1_a)
    lines[e1_a:e1_if_end] = [
        "        temp_447 = temp_373;",
        "        temp_448 = temp_374;",
        "        temp_449 = temp_375;",
    ]
    e2_a = next(i for i, l in enumerate(lines) if l == "            if (!temp_629)")
    e2_if_end = lines.index("        }", e2_a)
    lines[e2_a:e2_if_end] = [
        "            temp_678 = temp_602;",
        "            temp_679 = temp_604;",
    ]

    # Delay SSR clear-coat RGB attenuation until after base capture loop & base sky blend.
    i_ssr1 = next(i for i, l in enumerate(lines) if l == "    if (temp_83)")
    i_ssr1_e = next(i for i in range(i_ssr1, i_ssr1 + 35) if lines[i] == "    temp_332 = temp_331;")
    lines[i_ssr1:i_ssr1_e + 1] = ["    temp_327 = int(temp_317) != 0;"]
    i_ssr2 = next(i for i, l in enumerate(lines) if l == "    if (temp_83)")
    i_ssr2_e = next(i for i in range(i_ssr2, i_ssr2 + 35) if lines[i] == "    temp_366 = temp_365;")
    lines[i_ssr2:i_ssr2_e + 1] = [
        "    temp_366 = temp_83 ? temp_350 : fma(temp_40, temp_285, temp_350);",
    ]
    i_t575 = next(i for i, l in enumerate(lines) if l.startswith("    temp_575 = fma("))
    lines[i_t575:i_t575] = [
        "    temp_361 = temp_83 ? temp_282 : fma(temp_40, -temp_282, temp_282);",
        "    temp_329 = temp_83 ? temp_283 : fma(temp_40, -temp_283, temp_283);",
        "    temp_332 = temp_83 ? temp_284 : fma(temp_40, -temp_284, temp_284);",
    ]

    # Delay clear-coat BRDF LUT lookup into the clear-coat branch and clean sky defaults.
    i_cc_tex = next(i for i, l in enumerate(lines) if "temp_472 = textureLod(" in l)
    cc_lut_tex = lines[i_cc_tex].strip()
    i_cc_lut = i_cc_tex - 2
    assert lines[i_cc_lut] == "    if (!temp_83)"
    i_cc_lut_e = lines.index("    }", i_cc_lut)
    lines[i_cc_lut:i_cc_lut_e + 1] = []

    # Simplify base sky default zero-init (kills phantom loop-1 variables).
    i_bdef_a = next(i for i, l in enumerate(lines) if l == "    if (!temp_333)")
    i_bdef_e = next(i for i in range(i_bdef_a, i_bdef_a + 45) if lines[i] == "    if (!(!temp_333))")
    lines[i_bdef_a:i_bdef_e] = [
        "    temp_485 = fma(fp_c4.data[157].x, 0.300000012, fp_c4.data[157].y * 0.589999974);",
        "    temp_489 = fma(fp_c4.data[157].z, 0.109999999, temp_485);",
        "    temp_493 = temp_489 * temp_456;",
        "    temp_495 = temp_493;",
        "    temp_496 = 0.0;",
        "    temp_487 = 0.0;",
        "    temp_491 = 0.0;",
    ]

    # Simplify coat sky default zero-init (kills phantom loop-2 variables).
    i_cdef_a = next(i for i, l in enumerate(lines) if l == "        if (!temp_333)")
    i_cdef_e = next(i for i in range(i_cdef_a, i_cdef_a + 20) if lines[i] == "        if (!(!temp_333))")
    lines[i_cdef_a:i_cdef_e] = [
        "        temp_708 = 0.0;",
        "        temp_709 = 0.0;",
        "        temp_710 = 0.0;",
    ]

    i_cc_main = next(
        i for i, l in enumerate(lines)
        if l == "    if (!temp_83)" and i + 2 < len(lines) and "temp_585 = " in lines[i + 2]
    )
    lines[i_cc_main + 2:i_cc_main + 2] = [
        "        " + cc_lut_tex,
        "        temp_497 = temp_472.x;",
        "        temp_498 = temp_472.y;",
    ]

    # Fuse base & clear-coat sky cubemap blends.
    sb_a = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_333))")
    sb_e = lines.index("    }", sb_a)
    lines[sb_a:sb_e + 1] = _capture_sky_block(
        "    ",
        "vec3(temp_347, temp_349, temp_348)",
        "1.0 / max(abs(temp_348), max(abs(temp_347), abs(temp_349)))",
        "(-(fma(log2(max(temp_6, 0.00100000005)), -1.20000005, 1.0))) + (-1.0 + fp_c5.data[0].x)",
        "fp_t_cb1114128_10110014", "fp_t_cb1114128_10120018",
        "temp_495", "temp_493", "temp_459",
        "temp_496", "temp_487", "temp_491",
        "temp_481", "temp_482", "temp_483",
        "temp_475", "temp_476", "temp_477", "temp_460",
    )

    sc_a = next(i for i, l in enumerate(lines) if l == "        if (!(!temp_333))")
    sc_e = lines.index("        }", sc_a)
    lines[sc_a:sc_e + 1] = _capture_sky_block(
        "        ",
        "vec3(temp_342, temp_344, temp_343)",
        "1.0 / max(abs(temp_343), max(abs(temp_342), abs(temp_344)))",
        "-1.0 + fp_c5.data[0].x + (-(temp_592))",
        "fp_t_cb1114128_10110014", "fp_t_cb1114128_10120018",
        "temp_701", "temp_690", "temp_685",
        "temp_708", "temp_709", "temp_710",
        "temp_702", "temp_703", "temp_704",
        "temp_691", "temp_692", "temp_693", "temp_686",
    )

    # Collapse base RGB before entering the clear-coat capture loop.
    i_590 = next(i for i, l in enumerate(lines) if l == "        temp_590 = temp_284 * temp_587;")
    lines[i_590 + 1:i_590 + 1] = [
        "        // Finish each base channel before traversing the clear-coat captures.",
        "        precise float baseR = fma(temp_575 * fma(temp_128, temp_463, temp_589), temp_588, temp_282 * temp_587);",
        "        precise float baseG = fma(temp_576 * fma(temp_127, temp_463, temp_589), temp_588, temp_283 * temp_587);",
        "        precise float baseB = fma(temp_577 * fma(temp_129, temp_463, temp_589), temp_588, temp_590);",
    ]
    for i, l in enumerate(lines):
        if l.startswith("        temp_582 = fma(fma(temp_773, temp_769"):
            lines[i] = "        temp_582 = fma(fma(temp_773, temp_769, temp_686 * temp_766), fp_c4.data[135].y, baseR);"
        elif l.startswith("        temp_583 = fma(fma(temp_773, temp_770"):
            lines[i] = "        temp_583 = fma(fma(temp_773, temp_770, temp_686 * temp_767), fp_c4.data[135].y, baseG);"
        elif l.startswith("        temp_584 = fma(fma(temp_773, temp_771"):
            lines[i] = "        temp_584 = fma(fma(temp_773, temp_771, temp_686 * temp_768), fp_c4.data[135].y, baseB);"

    if lite:
        # Share sky SH coefficients per channel (including model 6 back-face SH).
        m6_a = next(i for i, l in enumerate(lines) if l == "    if (!(temp_24 != 6))")
        m6_e = lines.index("    }", m6_a)
        m6_r = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_144 = "))
        m6_g = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_145 = "))
        m6_b = next(l.strip() for l in lines[m6_a:m6_e] if l.strip().startswith("temp_146 = "))
        lines[m6_a:m6_e + 1] = []

        i_t242 = next(i for i, l in enumerate(lines) if l.startswith("    temp_242 = fma(fma(temp_143, max(0.0,"))
        l_r, l_b, _, l_g = lines[i_t242:i_t242 + 4]
        sh_r = l_r[l_r.index("max(0.0,"):l_r.index(" * fp_c4.data[187].x")]
        sh_b = l_b[l_b.index("max(0.0,"):l_b.index(" * fp_c4.data[187].z")]
        sh_g = l_g[l_g.index("max(0.0,"):l_g.index(" * fp_c4.data[187].y")]

        def remap_m6(stmt):
            for old, new in (
                ("temp_152", "temp_221"), ("temp_153", "temp_222"), ("temp_154", "temp_224"),
                ("temp_155", "temp_225"), ("temp_156", "temp_228"),
                ("temp_144", "temp_157"), ("temp_145", "temp_158"), ("temp_146", "temp_159"),
            ):
                stmt = stmt.replace(old, new)
            return stmt

        lines[i_t242:i_t242 + 4] = [
            "    // Evaluate diffuse and capture sky SH irradiance one channel at a time.",
            "    temp_157 = 0.0;",
            "    temp_158 = 0.0;",
            "    temp_159 = 0.0;",
            f"    precise float captureR = {sh_r};",
            f"    if (temp_24 == 6) {{ {remap_m6(m6_r)} }}",
            "    temp_242 = fma(fma(temp_143, captureR * fp_c4.data[187].x, temp_238 * fp_c3.data[0].x), temp_237, temp_157);",
            "    temp_244 = temp_242 * fp_c4.data[135].y;",
            f"    precise float captureG = {sh_g};",
            f"    if (temp_24 == 6) {{ {remap_m6(m6_g)} }}",
            "    temp_245 = fma(fma(temp_143, captureG * fp_c4.data[187].y, temp_238 * fp_c3.data[0].y), temp_239, temp_158) * fp_c4.data[135].y;",
            f"    precise float captureB = {sh_b};",
            f"    if (temp_24 == 6) {{ {remap_m6(m6_b)} }}",
            "    temp_243 = fma(fma(temp_143, captureB * fp_c4.data[187].z, temp_238 * fp_c3.data[0].z), temp_241, temp_159);",
        ]

        i_289 = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_289))")
        i_289_e = lines.index("    }", i_289)
        tint = (
            "fma(captureB * fp_c4.data[187].z, 0.109999999, "
            "fma(captureR * fp_c4.data[187].x, 0.300000012, captureG * fp_c4.data[187].y * 0.589999974))"
        )
        lines[i_289:i_289_e + 1] = [
            "    if (temp_289)",
            "    {",
            f"        temp_297 = fma(temp_266, fp_c4.data[135].z, sqrt(fma(temp_34, temp_34, fma(temp_32, temp_32, temp_33 * temp_33))) * {tint});",
            "    }",
        ]

        # Early-stop overlapping capture loops when skylight is enabled and tinted.
        i_333 = next(i for i, l in enumerate(lines) if l == "    temp_333 = 0.0 < fp_c5.data[0].y;")
        lines.insert(
            i_333 + 1,
            "    bool allowSkyTail = temp_333 && any(greaterThan(fp_c4.data[187].xyz, vec3(0.0)));",
        )
        for i, l in enumerate(lines):
            if l == "            temp_402 = !(!(temp_376 < 0.00100000005));":
                lines[i] = "            temp_402 = temp_376 < 0.00100000005 || (allowSkyTail && temp_381 < 0.5 && temp_376 < 0.5);"
            elif l == "                temp_629 = !(!(temp_605 < 0.00100000005));":
                lines[i] = "                temp_629 = temp_605 < 0.00100000005 || (allowSkyTail && temp_612 < 0.5 && temp_605 < 0.5);"

    return dead_temp_elim(auto_fuse_predicates(lines))


def capture_fast(source):
    return _capture(source, lite=False)


def capture_lite(source):
    return _capture(source, lite=True)


# --- 39-contact-shadows ------------------------------------------------------

def contact_off(source):
    """Strip both contact-shadow raymarch loops and flatten shading-model dispatch."""
    lines = source.copy()

    # Guard bit-5 precomputed shadow lookup and custom-data G-buffer lookup.
    i_t8 = next(i for i, l in enumerate(lines) if l.startswith("    temp_8 = textureLod("))
    i_t13 = next(i for i, l in enumerate(lines) if l.startswith("    temp_13 = textureLod("))
    t8_line = lines[i_t8]
    t13_line = lines[i_t13]
    lines[i_t8] = None
    for k in range(i_t13, i_t13 + 4):
        lines[k] = None

    i_t34 = next(i for i, l in enumerate(lines) if l and l.startswith("    temp_34 = !temp_27 ? "))
    lines[i_t34:i_t34 + 1] = [
        "    // Bit 5 supplies constant precomputed shadow factors.",
        "    temp_8 = vec4(intBitsToFloat(temp_32));",
        "    if (!temp_27)",
        "    {",
        "    " + t8_line,
        "    }",
        "    temp_34 = temp_8.x;",
    ]

    expanded = []
    for line in lines:
        if line is None:
            continue
        if line.startswith("    temp_35 = !temp_27 ? "):
            expanded.append("    temp_35 = temp_8.y;")
        elif line.startswith("    temp_37 = !temp_27 ? "):
            expanded.append("    temp_37 = temp_8.z;")
        elif line.startswith("    temp_39 = !temp_27 ? "):
            expanded.append("    temp_39 = temp_8.w;")
        elif line.startswith("    temp_42 = temp_28 == 9 ||"):
            expanded.append("    temp_42 = temp_26 >= 2 && temp_26 <= 9;")
        elif line.startswith("    temp_46 = temp_42 ? "):
            expanded.extend([
                "    // Models 2 through 9 consume custom data. Model 12 also reads raw X.",
                "    temp_13 = vec4(0.0);",
                "    if (temp_42 || temp_26 == 12)",
                "    {",
                "    " + t13_line,
                "    }",
                "    temp_14 = temp_13.x;",
                "    temp_15 = temp_13.y;",
                "    temp_16 = temp_13.z;",
                line,
            ])
        else:
            expanded.append(line)
    lines = expanded

    # Direct models 5|9 guards.
    g1_a = next(i for i, l in enumerate(lines) if l == "    if (!(!temp_29))")
    g1_b = next(i for i in range(g1_a, g1_a + 30) if lines[i] == "    if (!temp_71 && !temp_70 || temp_69)")
    lines[g1_a:g1_b + 1] = [
        "    // The nested model dispatch selects exactly 5 and 9.",
        "    if (temp_26 == 5 || temp_26 == 9)",
    ]
    g2_a = next(i for i, l in enumerate(lines) if l == "                if (!(!temp_29))")
    g2_b = next(i for i in range(g2_a, g2_a + 30) if lines[i] == "                if (!temp_1658 && !temp_1657 || temp_1656)")
    lines[g2_a:g2_b + 1] = ["                if (temp_26 == 5 || temp_26 == 9)"]
    g3_a = next(i for i in range(g2_a + 1, len(lines)) if lines[i] == "                if (!(!temp_29))")
    g3_end = lines.index("                }", g3_a + 10)
    g3_in = next(i for i in range(g3_a, g3_end) if "if (!temp_1670 || temp_1668)" in lines[i])
    g3_in_end = lines.index("                    }", g3_in)
    inner_body = dedent_block(lines[g3_in + 2:g3_in_end], -1)
    lines[g3_a:g3_end + 1] = [
        "                if (temp_26 == 5 || temp_26 == 9)",
        "                {",
    ] + inner_body + ["                }"]

    # Merge the two identical projected shadow mask fetches.
    m_if1 = next(i for i, l in enumerate(lines) if l == "        if (!temp_120)")
    m_if2 = next(i for i in range(m_if1, m_if1 + 40) if lines[i] == "        if (temp_122)")
    m_end2 = lines.index("        }", m_if2)
    sh_tex = next(l.strip() for l in lines[m_if1:m_end2] if "textureLod(fp_t_cb1114128_100E0028" in l)
    lines[m_if1:m_end2 + 1] = [
        "        // Both paths use the same projected shadow mask at LOD zero.",
        "        if (!temp_120 || temp_122)",
        "        {",
        "            " + sh_tex,
        "            temp_124 = temp_128.x;",
        "            temp_125 = temp_128.y;",
        "            temp_126 = temp_128.z;",
        "            temp_127 = temp_128.w;",
        "        }",
        "        temp_129 = temp_124;",
        "        temp_130 = temp_125;",
        "        temp_131 = temp_126;",
        "        temp_132 = temp_127;",
        "        temp_138 = temp_124;",
        "        temp_139 = temp_125;",
        "        temp_140 = temp_126;",
        "        temp_141 = temp_127;",
    ]

    # Strip both contact-shadow raymarch loops (zero-length contact ray path).
    cs1 = next(i for i, l in enumerate(lines) if l == "            if (!(!(intBitsToFloat(temp_188) > 0.0)))")
    cs1_end = lines.index("            }", cs1)
    lines[cs1 - 1:cs1_end + 1] = [
        "            // Zero-length contact ray path. Keep projected shadow terms.",
        "            temp_193 = 0.0;",
    ]
    cs2 = next(i for i, l in enumerate(lines) if l == "            if (!(!(intBitsToFloat(temp_483) > 0.0)))")
    cs2_end = lines.index("            }", cs2)
    lines[cs2:cs2_end + 1] = [
        "            // Zero-length contact ray for the alternate shading path as well.",
    ]

    # Flatten the 11-way nested shading-model dispatch.
    disp_start = next(i for i, l in enumerate(lines) if l == "                if (!(!(temp_26 >= 6)))")
    disp_end = next(i for i in range(disp_start, len(lines)) if lines[i] == "                temp_813 = false;")
    skip_flags = {"temp_813 = true;", "temp_711 = false;", "temp_712 = false;"}

    def block_body(open_idx, pad):
        end = lines.index(pad + "}", open_idx + 1)
        return [l for l in lines[open_idx + 2:end] if l.strip() not in skip_flags]

    m9_i = next(i for i in range(disp_start, disp_end) if lines[i] == "                        else")
    m9_body = dedent_block(block_body(m9_i, "                        "), -2)
    m8_i = next(i for i in range(disp_start, disp_end) if lines[i] == "                        if (!(!(temp_26 >= 8)))")
    m8_body = dedent_block(block_body(m8_i, "                        "), -2)
    m7_i = lines.index("                        }", m8_i) + 1
    assert lines[m7_i] == "                        else"
    m7_body = dedent_block(block_body(m7_i, "                        "), -2)
    m6_i = next(i for i in range(m7_i, disp_end) if lines[i] == "                    else")
    m6_body = dedent_block(block_body(m6_i, "                    "), -1)
    m5_i = next(i for i in range(m6_i, disp_end) if lines[i] == "                            if (!(!(temp_26 >= 5)))")
    m5_body = dedent_block(block_body(m5_i, "                            "), -3)
    m4_i = lines.index("                            }", m5_i) + 1
    assert lines[m4_i] == "                            else"
    m4_body = dedent_block(block_body(m4_i, "                            "), -3)
    m3_i = next(i for i in range(m4_i, disp_end) if lines[i] == "                        else")
    m3_body = dedent_block(block_body(m3_i, "                        "), -2)
    m0_i = next(i for i in range(m3_i, disp_end) if lines[i] == "                            if ((!(!temp_1466) || temp_712) && !temp_711)")
    m0_body = dedent_block(block_body(m0_i, "                            "), -3)
    m1_i = lines.index("                            }", m0_i) + 1
    assert lines[m1_i] == "                            else"
    m1_body = dedent_block(block_body(m1_i, "                            "), -3)
    m2_i = next(i for i in range(m1_i, disp_end) if lines[i] == "                        else")
    m2_body = dedent_block(block_body(m2_i, "                        "), -2)

    flat = (
        ["                // Dispatch the four-bit shading model directly. Models 10 and 11 use model 1 lighting.",
         "                if (temp_26 == 1 || temp_26 == 10 || temp_26 == 11)", "                {"] + m1_body
        + ["                }", "                else if (temp_26 == 2)", "                {"] + m2_body
        + ["                }", "                else if (temp_26 == 3)", "                {"] + m3_body
        + ["                }", "                else if (temp_26 == 4)", "                {"] + m4_body
        + ["                }", "                else if (temp_26 == 5)", "                {"] + m5_body
        + ["                }", "                else if (temp_26 == 6)", "                {"] + m6_body
        + ["                }", "                else if (temp_26 == 7)", "                {"] + m7_body
        + ["                }", "                else if (temp_26 == 8)", "                {"] + m8_body
        + ["                }", "                else if (temp_26 == 9)", "                {"] + m9_body
        + ["                }", "                else", "                {"] + m0_body
        + ["                }"]
    )
    lines[disp_start:disp_end + 1] = flat

    return dead_temp_elim(auto_fuse_predicates(lines))


# --- 40-gbuffer --------------------------------------------------------------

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

    # Pre-evaluate emissive scalars as soon as all their single-def top-level inputs exist.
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


def gbuffer_fast(source):
    """Apply decal mask-7 folding, light-volume pair delaying, and dead-temp pruning."""
    return dead_temp_elim(delay_light_volume(fold_decals(source)))


# --- 41-post -----------------------------------------------------------------

def post_radial(source):
    """Build a bounded <=7x7 box-filter radial blur using the shader's static sampler."""
    main_idx = source.index("void main()")
    sampler = next(
        re.search(r"uniform sampler2D (\w+);", line)[1]
        for line in source[:main_idx]
        if "uniform sampler2D " in line
    )
    lines = source[:main_idx + 2]

    def emit(level, line):
        lines.append("    " * level + line)

    def precise(kind, name, value):
        emit(1, f"precise {kind} {name} = {value};")

    def sample(uv):
        return f"texture({sampler}, {uv}).xyz"

    params = "fp_c5.data[0]"
    origin, viewport = "fp_c3.data[0]", "fp_c3.data[1]"
    precise("vec2", "center", "gl_FragCoord.xy * fp_c4.data[132].zw")
    emit(1, f"int radius = max(0, int({params}.x));")
    emit(1, "// Keep small kernels intact. Sample larger boxes at equal-area cell centers.")
    emit(1, "int width = radius * 2 + 1;")
    emit(1, "int side = radius < 2 ? width : min(radius + 1, 7);")
    precise("float", "stepSize", "float(width) / float(side)")
    precise("vec2", "delta", "stepSize * fp_c4.data[130].zw")
    precise("vec2", "start", "fma(vec2(-0.5 * float(side - 1)), delta, center)")
    precise("vec3", "sum", "vec3(0.0)")
    emit(1, "int count = 0;")
    emit(1, "for (int y = 0; y < side; ++y)")
    emit(1, "{")
    emit(2, "precise float v = fma(float(y), delta.y, start.y);")
    emit(2, "if (v < 0.0 || v > 1.0)")
    emit(3, "continue;")
    emit(2, "for (int x = 0; x < side; ++x)")
    emit(2, "{")
    emit(3, "precise float u = fma(float(x), delta.x, start.x);")
    emit(3, "if (u >= 0.0 && u <= 1.0)")
    emit(3, "{")
    emit(4, "sum += " + sample("vec2(u, v)") + ";")
    emit(4, "++count;")
    emit(3, "}")
    emit(2, "}")
    emit(1, "}")
    lines.append("")
    precise("vec2", "pixel", f"gl_FragCoord.xy - vec2(floatBitsToUint({viewport}.xy))")
    precise("vec2", "uv", f"fma(pixel * {viewport}.zw, {origin}.zw, {origin}.xy)")
    precise("vec3", "sharp", sample("uv"))
    precise("vec3", "blur", "count > 0 ? sum / float(count) : sharp")
    precise("vec2", "offset", f"fma(pixel, {viewport}.zw, vec2(-0.5))")
    distance = "sqrt(fma(offset.x, offset.x, offset.y * offset.y))"
    precise("float", "falloff", f"fma(-{distance}, 1.0 / {params}.y, 1.0)")
    precise("float", "scale", f"falloff * {params}.z")
    precise("float", "weight", "falloff > 9.99999975E-06 ? 1.0 - exp2(-scale * scale * 1.44269514) : 0.0")
    emit(1, "out_attr0 = vec4(max(vec3(0.0), fma(vec3(weight), sharp - blur, blur)), 1.0);")
    emit(1, "return;")
    return lines + ["}"]


# --- 42-translucency ---------------------------------------------------------

def trans_fog(source):
    """Compute depth fade and opacity before the optional volumetric fog lookup."""
    lines = source.copy()
    i_outw = next(i for i, l in enumerate(lines) if l.startswith("    out_attr0.w = "))
    outw_rhs = lines[i_outw].split(" = ", 1)[1]
    lines[i_outw] = "    out_attr0.w = opacity;"

    # Delay in_attr2 loads until right before the fog block so they don't span depth fade.
    delayed = []
    for target in ("in_attr2.w;", "in_attr2.x;", "in_attr2.y;", "in_attr2.z;"):
        idx = next(i for i, l in enumerate(lines) if l and l.endswith(target))
        delayed.append(lines[idx])
        lines[idx] = None

    # Insert opacity computation + delayed in_attr2 loads right before the fog block.
    i_t29 = next(i for i, l in enumerate(lines) if l == "    temp_29 = temp_8;")
    lines[i_t29:i_t29] = [
        "    // Finish depth and opacity before the optional volumetric fog lookup.",
        f"    precise float opacity = {outw_rhs}",
    ] + delayed

    lines = [l for l in lines if l is not None]
    return dead_temp_elim(auto_fuse_predicates(lines))


def trans_forward(source):
    """Hoist channel-mask rejection before BRDF evaluation, use bitCount for light flags,
    fuse repeated predicates, and strip phantom loop-carried register cycles."""
    lines = source.copy()

    # Simplify masked bit-0 predicate pack.
    for i, l in enumerate(lines):
        m = re.match(
            r"^( +)(temp_\d+) = \(!\(\(\(\((temp_\d+) \? 1 : 0\) \| .*?\) & 1\) != 0\) \? (temp_\d+) : 1\.0\) \* (temp_\d+);$",
            l,
        )
        if m:
            lines[i] = f"{m[1]}{m[2]} = (!{m[3]} ? {m[4]} : 1.0) * {m[5]};"

    # Replace 8-flag nibble sum with bitCount.
    for i, l in enumerate(lines):
        if "& 128) != 0)" in l and "fma(" in l:
            m_lhs = re.match(r"^( +)(temp_\d+) = fma\((temp_\d+) \+ .*?fma\(\3, (temp_\d+), -1\.0\), 1\.0\)", l)
            m_flg = re.search(r"floatBitsToInt\((temp_\d+)\) & 128", l)
            if m_lhs and m_flg:
                pad, res, fac, wt, flg = m_lhs[1], m_lhs[2], m_lhs[3], m_lhs[4], m_flg[1]
                c15 = f"float(bitCount(floatBitsToUint({flg}) & 15u))"
                c240 = f"float(bitCount(floatBitsToUint({flg}) & 240u))"
                lines[i] = f"{pad}{res} = fma({c15}, fma({fac}, {wt}, -1.0), 1.0) * {c240};"

    # Hoist channel-mask test before BRDF evaluation inside the forward light loop.
    ch_if = next(i for i, l in enumerate(lines) if ">> 8;" in l and "floatBitsToUint(temp_342)" in l)
    brdf_start = next(i for i in range(ch_if - 1, 0, -1) if lines[i].strip() == "if (!(!temp_348))")
    acc_if = next(i for i in range(ch_if, ch_if + 30) if "if ((int(temp_600) &" in lines[i])
    acc_end = lines.index("            }", acc_if)
    brdf_block = ["    " + l for l in lines[brdf_start:ch_if]]
    acc_body = lines[acc_if + 2:acc_end]
    inc_lines = [l for l in lines[ch_if + 1:acc_if] if "temp_601" in l]
    wrapped = (
        [
            lines[ch_if],
            "            // Reject lights outside the material channels before BRDF evaluation.",
            lines[acc_if],
            "            {",
        ]
        + brdf_block
        + acc_body
        + ["            }"]
        + inc_lines
    )
    lines[brdf_start:acc_end + 1] = wrapped

    return dead_temp_elim(auto_fuse_predicates(lines, only_vars={"temp_178", "temp_530", "temp_489"}))


# --- Rule table pinned to upstream v0.1.6 o2n_xlate .glsl.gz digests ---------

RULES = {
    ("df531fba14a47082", "@ao:fast"): ("067f15c2299291a1", ao_fast),
    ("df531fba14a47082", "@ao:off"): ("067f15c2299291a1", ao_off),
    ("da326343f500e654", "@reflect:fast"): ("0520a305805ce17b", environment_fast),
    ("b6e377d0c80a4e27", "@reflect:fast"): ("cae31db26dd02a57", capture_fast),
    ("da326343f500e654", "@reflect:lite"): ("0520a305805ce17b", environment_lite),
    ("b6e377d0c80a4e27", "@reflect:lite"): ("cae31db26dd02a57", capture_lite),
    ("39b62a40972f6449", "@contact:off"): ("40052ef815202b36", contact_off),
    ("6bf33af0477f3794", "@gbuffer:fast"): ("331786697fe9a23f", gbuffer_fast),
    ("afd5f7755056f439", "@gbuffer:fast"): ("39f62955e92139ba", gbuffer_fast),
    ("63a2433aa3299044", "@gbuffer:fast"): ("8d6b40439898cedb", gbuffer_fast),
    ("41eca7f508872a91", "@gbuffer:fast"): ("4bb277b5a62cc553", gbuffer_fast),
    ("1fee3621379f1074", "@gbuffer:fast"): ("5b9b64b2ee11e852", gbuffer_fast),
    ("37de5f8398d4ac8d", "@gbuffer:fast"): ("520b6ba5e09f2074", gbuffer_fast),
    ("3c04dd85381b16e2", "@gbuffer:fast"): ("c4aded857f84a362", gbuffer_fast),
    ("f245be5abd12fc53", "@gbuffer:fast"): ("c8d65c11c09265e8", gbuffer_fast),
    ("4f095a9c1b333a0e", "@gbuffer:fast"): ("4e7fc783fa25facb", gbuffer_fast),
    ("98b0d332a52a8156", "@gbuffer:fast"): ("eb7b62008cfe22db", gbuffer_fast),
    ("da3524bca28f4d39", "@gbuffer:fast"): ("dc22c3fd1e1a9396", gbuffer_fast),
    ("ed8866aee76fc194", "@gbuffer:fast"): ("c5054b36166f28c7", gbuffer_fast),
    ("d2de59fe949baf3b", "@gbuffer:fast"): ("72df853a72ccbfdb", gbuffer_fast),
    ("709da21456d34456", "@gbuffer:fast"): ("fe511edd26020ac9", gbuffer_fast),
    ("2d765114092d72c5", "@gbuffer:fast"): ("ad0c672dd78b2d66", gbuffer_fast),
    ("da8c17ddd43b565e", "@gbuffer:fast"): ("a4a36fefc8ae9f66", gbuffer_fast),
    ("33ee9bcf486c6486", "@post:fast"): ("d7c2cc307062cc44", post_radial),
    ("dacb8f20ed83dced", "@trans:fast"): ("e231ebf1f9e4d5a8", trans_fog),
    ("15a98045e53ece7a", "@trans:fast"): ("0f8f8c417e10403b", trans_forward),
    ("58d85cfb7568f846", "@trans:fast"): ("e3e161ae2763eaa8", trans_forward),
}


def swaps():
    """Use the profile patch files as the sole authority for destination hashes."""
    for path in sorted((PROFILE / "patches").glob("*.ini")):
        if "37" <= path.name[:2] <= "42":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("shader_swap"):
                    option, key, destination = line.split("=", 1)[1].split()[:3]
                    expected, transform = RULES[key, option]
                    yield key, expected, transform, destination


def prepare(folder, out):
    pending = {}
    for key, expected, transform, destination in swaps():
        path = folder / (key + ".glsl.gz")
        try:
            data = gzip.decompress(path.read_bytes())
        except FileNotFoundError:
            print(f"Skipping missing translation {path.name}")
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
    print(f"Prepared {len(pending)} shaders in {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glsl_dir", type=Path)
    parser.add_argument("--out", type=Path, default=PROFILE / "custom_shaders")
    args = parser.parse_args()
    prepare(args.glsl_dir, args.out)


if __name__ == "__main__":
    main()
