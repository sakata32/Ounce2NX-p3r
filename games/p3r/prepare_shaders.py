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
import importlib.util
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
        "    temp_362 = clamp(temp_14 + (temp_346 + -1.0), 0.0, 1.0);",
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

def _split_rectlight_m4(m4_lines):
    """De-interleave the two LTC specular lobes in ClearCoat RectLight (m4) so the
    clear-coat lobe finishes before the base lobe begins, cutting peak GPRs with
    100% bit-exact arithmetic."""
    pad = m4_lines[0][:len(m4_lines[0]) - len(m4_lines[0].lstrip())]
    texs = [i for i, l in enumerate(m4_lines) if "textureLod(" in l]
    if len(texs) != 4:
        return m4_lines
    _i_t1, i_t2, i_t3, i_t4 = texs

    base_mat_lines = m4_lines[i_t2:i_t2 + 5]
    base_amp_lines = m4_lines[i_t4:i_t4 + 2]
    v_amp1 = m4_lines[i_t3].strip().split(" = ")[0]
    v_amp2 = base_amp_lines[0].strip().split(" = ")[0]
    i_amp2_diff = next(i for i, l in enumerate(m4_lines) if f"= {v_amp2}.x +" in l)
    amp2_diff_line = m4_lines[i_amp2_diff]

    i_1590 = next(i for i, l in enumerate(m4_lines) if "clamp(inversesqrt(" in l and "-0.745000005" in l)
    i_1647 = next(i for i in range(i_1590, len(m4_lines)) if m4_lines[i].count("fma(") >= 7)
    i_1668 = next(i for i in range(i_1647 + 1, len(m4_lines)) if m4_lines[i].count("fma(") >= 7)
    v_1647 = m4_lines[i_1647].strip().split(" = ")[0]
    v_1645 = re.match(rf"^{pad}temp_\d+ = fma\((temp_\d+), \1,", m4_lines[i_1647])[1]
    v_1668 = m4_lines[i_1668].strip().split(" = ")[0]
    v_1667 = re.match(rf"^{pad}temp_\d+ = fma\((temp_\d+), \1,", m4_lines[i_1668])[1]

    # Parse top-level statements/ifs in the interleaved region [i_1590+1 .. i_1647]
    # and pull Lobe 1's backward slice ahead of Lobe 2.
    mid_stmts = []
    idx = i_1590 + 1
    while idx <= i_1647:
        if m4_lines[idx].startswith(pad + "if ("):
            end = m4_lines.index(pad + "}", idx + 1)
            mid_stmts.append(m4_lines[idx:end + 1])
            idx = end + 1
        else:
            mid_stmts.append([m4_lines[idx]])
            idx += 1

    need = {v_1647, v_1645}
    lobe1_mid_idx = set()
    for si in range(len(mid_stmts) - 1, -1, -1):
        blk = mid_stmts[si]
        lhs_vars = {m[1] for l in blk for m in [re.match(r"^ +(temp_\d+) = ", l)] if m}
        if lhs_vars & need:
            lobe1_mid_idx.add(si)
            for l in blk:
                m = re.match(r"^ +(temp_\d+) = (.*);$", l)
                need.update(TEMP_RE.findall(m[2] if m else l))

    lobe1_mid = [l for si, blk in enumerate(mid_stmts) if si in lobe1_mid_idx for l in blk]
    lobe2_mid = [l for si, blk in enumerate(mid_stmts) if si not in lobe1_mid_idx for l in blk]

    # Safety assertions: Lobe 1 does not depend on any variable assigned in deferred Lobe 2 statements.
    deferred_lhs = {
        m[1]
        for l in base_mat_lines + base_amp_lines + [amp2_diff_line] + lobe2_mid
        for m in [re.match(r"^ +(temp_\d+) = ", l)]
        if m
    }
    lobe1_refs = {v for l in lobe1_mid for v in TEMP_RE.findall(l)}
    assert lobe1_refs.isdisjoint(deferred_lhs), f"Lobe 1/2 hazard: {lobe1_refs & deferred_lhs}"

    tail = m4_lines[i_1668 + 1:]
    v_len1, v_z1, v_len2, v_z2 = [tail[x].strip().split(" = ")[0] for x in range(4)]
    i_coat = next(i for i, l in enumerate(tail) if f"fma({v_amp1}.x +" in l and "0.0399999991" in l)
    coat_line = tail[i_coat]
    v_1702 = re.search(r"= (temp_\d+) \*", coat_line)[1]

    i_abs = next(i for i, l in enumerate(tail) if re.fullmatch(rf"{pad}temp_\d+ = temp_\d+ > 0\.0;", l))
    abs_pred_line = tail[i_abs]
    v_abs = abs_pred_line.strip().split(" = ")[0]
    i_abs_blk = next(i for i, l in enumerate(tail) if l == f"{pad}if (!(!{v_abs}))")
    i_abs_end = tail.index(pad + "}", i_abs_blk + 1)
    abs_body = tail[i_abs_blk + 2:i_abs_end]
    v_a0_src, v_a1_src, v_a2_src = [tail[i_abs_end + k].strip().split(" = ")[1][:-1] for k in (1, 2, 3)]
    i_base = next(i for i in range(i_abs_end, len(tail)) if f"min(0.0, (-({v_len2} *" in tail[i])
    v_fac2 = re.search(rf"\* (temp_\d+)\)\)\);", tail[i_base])[1]

    lobe1_finish = [
        f"{pad}// Finish clear-coat LTC specular lobe before evaluating base LTC lobe.",
        f"{pad}{v_len1} = {v_1647} * inversesqrt({v_1647});",
        f"{pad}{v_z1} = {v_1645} * inversesqrt({v_1647});",
        f"{pad}precise float coatSin = sqrt({v_len1});",
        f"{pad}precise float coatFac = {v_z1};",
        f"{pad}if ({v_z1} < coatSin)",
        f"{pad}{{",
        f"{pad}    precise float s = coatSin + max({v_z1}, -coatSin);",
        f"{pad}    coatFac = (s * s) * (1.0 / (coatSin * 4.0));",
        f"{pad}}}",
        f"{pad}{v_1702} = min(0.0, (-({v_len1} * coatFac)));",
        coat_line,
    ]
    lobe2_finish = [
        f"{pad}{v_len2} = {v_1668} * inversesqrt({v_1668});",
        f"{pad}{v_z2} = {v_1667} * inversesqrt({v_1668});",
        f"{pad}precise float baseSin = sqrt({v_len2});",
        f"{pad}{v_fac2} = {v_z2};",
        f"{pad}if ({v_z2} < baseSin)",
        f"{pad}{{",
        f"{pad}    precise float s = baseSin + max({v_z2}, -baseSin);",
        f"{pad}    {v_fac2} = (s * s) * (1.0 / (baseSin * 4.0));",
        f"{pad}}}",
        abs_pred_line,
        f"{pad}{v_a0_src} = 1.0;",
        f"{pad}{v_a1_src} = 1.0;",
        f"{pad}{v_a2_src} = 1.0;",
        f"{pad}if ({v_abs})",
        f"{pad}{{",
    ] + abs_body + [
        f"{pad}}}",
    ] + tail[i_abs_end + 1:]

    skip_idx = set(range(i_t2, i_t2 + 5)) | set(range(i_t4, i_t4 + 2)) | {i_amp2_diff}
    prefix = [l for i, l in enumerate(m4_lines[:i_1590 + 1]) if i not in skip_idx]
    return (
        prefix
        + lobe1_mid
        + lobe1_finish
        + base_mat_lines
        + base_amp_lines
        + [amp2_diff_line]
        + lobe2_mid
        + m4_lines[i_1647 + 1:i_1668 + 1]
        + lobe2_finish
    )


def contact_off(source):
    """Strip both contact-shadow raymarch loops, guard optional G-buffer fetches,
    merge duplicate projected shadow mask fetches, and flatten shading-model dispatch."""
    lines = source.copy()

    sm_line = next(l for l in lines if "& 15;" in l and "int(" in l)
    sm_var = re.search(r"(temp_\d+) = int", sm_line)[1]
    ge9_line = next(l for l in lines if f"= {sm_var} >= 9;" in l)
    ge9_var = re.search(r"(temp_\d+) =", ge9_line)[1]

    # Guard bit-5 precomputed shadow lookup (1008xxxx) and custom-data G-buffer lookup (1007xxxx).
    i_s = next(i for i, l in enumerate(lines) if "1008" in l and "textureLod(" in l)
    i_c = next(i for i, l in enumerate(lines) if "1007" in l and "textureLod(" in l)
    s_line = lines[i_s]
    c_line = lines[i_c]
    s_var = re.match(r"^    (temp_\d+) = ", s_line)[1]
    c_var = re.match(r"^    (temp_\d+) = ", c_line)[1]
    lines[i_s] = None
    lines[i_c] = None
    c_unpack = []
    k = i_c + 1
    while k < len(lines) and re.match(rf"^    temp_\d+ = {c_var}\.[xyzw];$", lines[k]):
        c_unpack.append(lines[k])
        lines[k] = None
        k += 1

    sh_re = re.compile(rf"^    (temp_\d+) = !(\w+) \? {s_var}\.([xyzw]) : intBitsToFloat\((\w+)\);$")
    first_sh = next(i for i, l in enumerate(lines) if l and sh_re.fullmatch(l))
    m_sh = sh_re.fullmatch(lines[first_sh])
    bit5_var, bit6_var = m_sh[2], m_sh[4]
    lines[first_sh:first_sh + 1] = [
        "    // Bit 5 supplies constant precomputed shadow factors.",
        f"    {s_var} = vec4(intBitsToFloat({bit6_var}));",
        f"    if (!{bit5_var})",
        "    {",
        "    " + s_line,
        "    }",
        f"    {m_sh[1]} = {s_var}.{m_sh[3]};",
    ]

    cm_re = re.compile(r"^    (temp_\d+) = temp_\d+ == 9 \|\| temp_\d+ == 7 \|\| temp_\d+ == 5 \|\| !temp_\d+;$")
    cm_var = None
    inserted_c = False
    expanded = []
    for line in lines:
        if line is None:
            continue
        ms = sh_re.fullmatch(line)
        if ms:
            expanded.append(f"    {ms[1]} = {s_var}.{ms[3]};")
            continue
        mc = cm_re.fullmatch(line)
        if mc:
            cm_var = mc[1]
            expanded.append(f"    {cm_var} = {sm_var} >= 2 && {sm_var} <= 9;")
            continue
        if cm_var and not inserted_c and re.match(rf"^    temp_\d+ = {cm_var} \? ", line):
            inserted_c = True
            expanded.extend([
                "    // Models 2 through 9 consume custom data. Model 12 also reads raw X.",
                f"    {c_var} = vec4(0.0);",
                f"    if ({cm_var} || {sm_var} == 12)",
                "    {",
                "    " + c_line,
                "    }",
            ] + c_unpack + [line])
            continue
        expanded.append(line)
    if not inserted_c:
        raise ValueError("Failed to insert guarded custom-data fetch")
    lines = expanded

    # Direct models 5|9 guards (g1, g2, g3).
    while True:
        found = False
        for i, l in enumerate(lines):
            m = re.fullmatch(rf"( +)if \(!\(!{ge9_var}\)\)", l)
            if not m:
                continue
            pad = m[1]
            for j in range(i + 5, min(len(lines), i + 25)):
                if re.fullmatch(rf"{pad}if \(!temp_\d+ && !temp_\d+ \|\| temp_\d+\)", lines[j]):
                    if any(f"{sm_var} != 5;" in lines[x] for x in range(i, j)):
                        lines[i:j + 1] = [f"{pad}if ({sm_var} == 5 || {sm_var} == 9)"]
                        found = True
                        break
            if found:
                break
            if i + 20 < len(lines) and any(f"{sm_var} != 5;" in lines[x] for x in range(i, min(len(lines), i + 20))):
                outer_end = lines.index(pad + "}", i + 1)
                if outer_end + 1 < len(lines) and re.fullmatch(rf"{pad}if \(!temp_\d+ \|\| temp_\d+\)", lines[outer_end + 1]):
                    g3_end = lines.index(pad + "}", outer_end + 2)
                    g3_in = next(
                        x for x in range(outer_end + 2, g3_end)
                        if re.fullmatch(rf"{pad}    if \(!temp_\d+ \|\| temp_\d+\)", lines[x])
                    )
                    g3_in_end = lines.index(pad + "    }", g3_in)
                    inner_body = dedent_block(lines[g3_in + 2:g3_in_end], -1)
                    lines[i:g3_end + 1] = [
                        f"{pad}if ({sm_var} == 5 || {sm_var} == 9)",
                        f"{pad}{{",
                    ] + inner_body + [f"{pad}}}"]
                    found = True
                    break
        if not found:
            break

    # Merge duplicate projected shadow mask fetches (0028 sampler).
    sh_samp = next(
        re.search(r"uniform sampler2D (fp_t_cb1114128_\w+0028);", l)[1]
        for l in lines if "0028;" in l and "uniform sampler2D" in l
    )
    sh_idxs = [i for i, l in enumerate(lines) if sh_samp in l and "uniform" not in l]
    if len(sh_idxs) != 2:
        raise ValueError(f"Expected 2 projected shadow mask fetches, found {len(sh_idxs)}")
    if lines[sh_idxs[0]].endswith(".xyzw;") and lines[sh_idxs[1]].endswith(".xyzw;"):
        m_if1 = sh_idxs[0] - 2
        m_if2 = sh_idxs[1] - 2
        pad = lines[m_if1][:len(lines[m_if1]) - len(lines[m_if1].lstrip())]
        m_end1 = lines.index(pad + "}", m_if1)
        m_end2 = lines.index(pad + "}", m_if2)
        c1 = re.fullmatch(rf"{pad}if \((.+)\)", lines[m_if1])[1]
        c2 = re.fullmatch(rf"{pad}if \((.+)\)", lines[m_if2])[1]
        sh_tex = lines[sh_idxs[0]].strip()
        tv = sh_tex.split(" = ")[0]
        b1_targets = [lines[sh_idxs[0] + n].strip().split(" = ")[0] for n in range(1, 5)]
        p1_targets = [lines[m_end1 + n].strip().split(" = ")[0] for n in range(1, 5)]
        p2_targets = [lines[m_end2 + n].strip().split(" = ")[0] for n in range(1, 5)]
        lines[m_if1:m_end2 + 5] = (
            [
                f"{pad}// Both paths use the same projected shadow mask at LOD zero.",
                f"{pad}if ({c1} || {c2})",
                f"{pad}{{",
                f"{pad}    {sh_tex}",
            ]
            + [f"{pad}    {t} = {tv}.{ch};" for t, ch in zip(b1_targets, "xyzw")]
            + [f"{pad}}}"]
            + [f"{pad}{p} = {t};" for p, t in zip(p1_targets, b1_targets)]
            + [f"{pad}{p} = {t};" for p, t in zip(p2_targets, b1_targets)]
        )
    elif lines[sh_idxs[0]].endswith(".xzw;") and lines[sh_idxs[1]].endswith(".zw;"):
        pad = lines[sh_idxs[1]][:len(lines[sh_idxs[1]]) - len(lines[sh_idxs[1]].lstrip())]
        v1 = lines[sh_idxs[0]].strip().split(" = ")[0]
        v2 = lines[sh_idxs[1]].strip().split(" = ")[0]
        lines[sh_idxs[1]] = f"{pad}{v2} = {v1}.yz;"
    else:
        raise ValueError(f"Unexpected shadow mask fetch pair: {lines[sh_idxs[0]]} / {lines[sh_idxs[1]]}")

    # Strip both 8-tap contact-shadow raymarch loops (zero-length contact ray path).
    depth_s = next(
        re.search(r"uniform sampler2D (fp_t_cb1114128_1003\w+);", l)[1]
        for l in lines if "1003" in l and "uniform sampler2D" in l
    )
    depth_uses = [i for i, l in enumerate(lines) if depth_s in l and "uniform" not in l]
    groups = []
    for ln in depth_uses:
        if not groups or ln - groups[-1][-1] > 80:
            groups.append([ln])
        else:
            groups[-1].append(ln)
    if len(groups) != 3 or len(groups[1]) != 8 or len(groups[2]) != 8:
        raise ValueError(f"Unexpected depth tap groups: {[len(g) for g in groups]}")

    def enclosing_raymarch(grp):
        first = grp[0]
        inner_ind = len(lines[first]) - len(lines[first].lstrip())
        best = None
        for j in range(first - 1, max(0, first - 40), -1):
            if lines[j].lstrip().startswith("if ("):
                ind = len(lines[j]) - len(lines[j].lstrip())
                if ind < inner_ind:
                    pad = " " * ind
                    end = lines.index(pad + "}", j + 1)
                    if end > grp[-1]:
                        best = (j, end, pad)
        return best

    cs2, cs2_end, cs2_pad = enclosing_raymarch(groups[2])
    lines[cs2:cs2_end + 1] = [
        f"{cs2_pad}// Zero-length contact ray for the alternate shading path as well.",
    ]
    cs1, cs1_end, cs1_pad = enclosing_raymarch(groups[1])
    prev_m = re.fullmatch(rf"{cs1_pad}(temp_\d+) = intBitsToFloat\(temp_\d+\);", lines[cs1 - 1])
    if not prev_m:
        raise ValueError(f"Unexpected line before first contact raymarch: {lines[cs1 - 1]}")
    out1_var = prev_m[1]
    lines[cs1 - 1:cs1_end + 1] = [
        f"{cs1_pad}// Zero-length contact ray path. Keep projected shadow terms.",
        f"{cs1_pad}{out1_var} = 0.0;",
    ]

    # Flatten the 11-way nested shading-model dispatch.
    d7 = next(i for i, l in enumerate(lines) if f"else if (!(!({sm_var} >= 7)))" in l)
    i_ge9_disp = next(i for i in range(d7 - 1, d7 - 400, -1) if lines[i].strip() == f"if (!(!{ge9_var}))")
    disp_start = i_ge9_disp - 2
    assert lines[disp_start].lstrip().startswith("if (")
    dp = lines[disp_start][:len(lines[disp_start]) - len(lines[disp_start].lstrip())]
    i_ge12 = next(i for i in range(i_ge9_disp, i_ge9_disp + 15) if f"{sm_var} >= 12;" in lines[i])
    flag_a = lines[i_ge12 + 1].strip().split(" = ")[0]
    flag_b = lines[i_ge12 + 4].strip().split(" = ")[0]
    ge6_end = lines.index(dp + "}", disp_start + 1)
    m_after = re.fullmatch(rf"{dp}if \(!(temp_\d+) \|\| {flag_b} \|\| {flag_a}\)", lines[ge6_end + 1])
    if not m_after:
        raise ValueError(f"Unexpected dispatch continuation: {lines[ge6_end + 1]}")
    done_flag = m_after[1]
    after_end = lines.index(dp + "}", ge6_end + 2)
    disp_end = after_end + 1 if (after_end + 1 < len(lines) and lines[after_end + 1] == f"{dp}{done_flag} = false;") else after_end
    skip_flags = {f"{done_flag} = true;", f"{flag_a} = false;", f"{flag_b} = false;"}

    def block_body(open_idx, pad):
        end = lines.index(pad + "}", open_idx + 1)
        return [l for l in lines[open_idx + 2:end] if l.strip() not in skip_flags]

    p1, p2, p3 = dp + "    ", dp + "        ", dp + "            "
    m9_i = next(i for i in range(i_ge9_disp, d7) if lines[i] == p2 + "else")
    m9_body = dedent_block(block_body(m9_i, p2), -2)
    m8_i = next(i for i in range(d7, ge6_end) if lines[i] == f"{p2}if (!(!({sm_var} >= 8)))")
    m8_body = dedent_block(block_body(m8_i, p2), -2)
    m7_i = lines.index(p2 + "}", m8_i) + 1
    assert lines[m7_i] == p2 + "else"
    m7_body = dedent_block(block_body(m7_i, p2), -2)
    m6_i = next(i for i in range(m7_i, ge6_end) if lines[i] == p1 + "else")
    m6_body = dedent_block(block_body(m6_i, p1), -1)
    m5_i = next(i for i in range(ge6_end, after_end) if lines[i] == f"{p3}if (!(!({sm_var} >= 5)))")
    m5_body = dedent_block(block_body(m5_i, p3), -3)
    m4_i = lines.index(p3 + "}", m5_i) + 1
    assert lines[m4_i] == p3 + "else"
    m4_body = _split_rectlight_m4(dedent_block(block_body(m4_i, p3), -3))
    m3_i = next(i for i in range(m4_i, after_end) if lines[i] == p2 + "else")
    m3_body = dedent_block(block_body(m3_i, p2), -2)
    m0_i = next(
        i for i in range(m3_i, after_end)
        if re.fullmatch(rf"{p3}if \(\(!\(!temp_\d+\) \|\| {flag_b}\) && !{flag_a}\)", lines[i])
    )
    m0_body = dedent_block(block_body(m0_i, p3), -3)
    m1_i = lines.index(p3 + "}", m0_i) + 1
    assert lines[m1_i] == p3 + "else"
    m1_body = dedent_block(block_body(m1_i, p3), -3)
    m2_i = next(i for i in range(m1_i, after_end) if lines[i] == p2 + "else")
    m2_body = dedent_block(block_body(m2_i, p2), -2)

    flat = (
        [f"{dp}// Dispatch the four-bit shading model directly. Models 10 and 11 use model 1 lighting.",
         f"{dp}if ({sm_var} == 1 || {sm_var} == 10 || {sm_var} == 11)", f"{dp}{{"] + m1_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 2)", f"{dp}{{"] + m2_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 3)", f"{dp}{{"] + m3_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 4)", f"{dp}{{"] + m4_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 5)", f"{dp}{{"] + m5_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 6)", f"{dp}{{"] + m6_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 7)", f"{dp}{{"] + m7_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 8)", f"{dp}{{"] + m8_body
        + [f"{dp}}}", f"{dp}else if ({sm_var} == 9)", f"{dp}{{"] + m9_body
        + [f"{dp}}}", f"{dp}else", f"{dp}{{"] + m0_body
        + [f"{dp}}}"]
    )
    lines[disp_start:disp_end + 1] = flat
    lines = [l for l in lines if l.strip() != f"{done_flag} = false;"]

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


def gbuffer_fast_emissive(source):
    """Optimize 4bfb6e7c1f3af79d: collapse the nested mask-7 DBuffer diamond into one
    guarded branch, hoist pre-decal fma emissive inputs, rematerialize tail screen coords,
    and delay volumetric lightmap SH3 pairs (64->55 GPR, 32->36 warps, 0 spill)."""
    lines = source.copy()

    # Move the decal-presence texelFetch into the decal branch so it does not span material math.
    i_t17 = next(i for i, l in enumerate(lines) if l == "    temp_17 = temp_8;")
    i_t18 = next(i for i, l in enumerate(lines) if l == "    temp_18 = temp_17;")
    lines[i_t17:i_t18 + 1] = []

    # Remove the dead `temp_125` branch: all non-decal paths assign 0x3F800000 to temp_344.
    i_125 = next(
        i for i, l in enumerate(lines)
        if l == "    if (!temp_7)" and lines[i + 2].strip() == "temp_125 = 0x3F800000;"
    )
    lines[i_125:i_125 + 4] = []

    # Collapse the nested (!temp_7) / (!temp_223) / mask-7 DBuffer block into one branch.
    i_a = next(i for i, l in enumerate(lines) if l == "    temp_199 = temp_190;")
    i_b = next(i for i, l in enumerate(lines) if l == "    temp_344 = temp_204;")
    lines[i_a:i_b + 1] = [
        "    // Fold the guaranteed mask-7 DBuffer decal block into a single guarded branch.",
        "    temp_336 = temp_144;",
        "    temp_337 = temp_135;",
        "    temp_338 = temp_143;",
        "    temp_339 = 0.0;",
        "    temp_340 = temp_195;",
        "    temp_341 = temp_173;",
        "    temp_342 = temp_196;",
        "    temp_343 = temp_197;",
        "    temp_344 = 0x3F800000;",
        "    if (0.0 < fp_c4.data[20].x && 0.0 < fp_c3.data[195].w && floatBitsToInt(texelFetch(fp_t_cb16_38, ivec2(int(trunc(gl_FragCoord.x)), int(trunc(gl_FragCoord.y))), 0).x) != 0)",
        "    {",
        "        precise float du = fma(fma(gl_FragCoord.x + (-(fp_c3.data[129].x)), fp_c3.data[130].z, -0.5) * 2.0, fp_c3.data[66].x, fp_c3.data[66].w);",
        "        precise float dv = fma(fma(gl_FragCoord.y + (-(fp_c3.data[129].y)), fp_c3.data[130].w, -0.5) * -2.0, fp_c3.data[66].y, fp_c3.data[66].z);",
        "        temp_271 = textureLod(fp_t_cb1114128_10140030, vec2(du, dv), 0.0).xyzw;",
        "        temp_323 = fma(temp_135, temp_271.w, fma(temp_271.y, 2.0, -1.00392163));",
        "        temp_324 = fma(temp_143, temp_271.w, fma(temp_271.x, 2.0, -1.00392163));",
        "        temp_325 = fma(temp_144, temp_271.w, fma(temp_271.z, 2.0, -1.00392163));",
        "        temp_326 = inversesqrt(fma(temp_325, temp_325, fma(temp_324, temp_324, temp_323 * temp_323)));",
        "        temp_336 = temp_325 * temp_326;",
        "        temp_337 = temp_323 * temp_326;",
        "        temp_338 = temp_324 * temp_326;",
        "        temp_288 = textureLod(fp_t_cb1114128_1014002C, vec2(du, dv), 0.0).xyzw;",
        "        temp_340 = fma(temp_195, temp_288.w, temp_288.x);",
        "        temp_342 = fma(temp_196, temp_288.w, temp_288.y);",
        "        temp_343 = fma(temp_197, temp_288.w, temp_288.z);",
        "        temp_297 = textureLod(fp_t_cb1114128_10140034, vec2(du, dv), 0.0).xyzw;",
        "        temp_339 = temp_297.y;",
        "        temp_341 = fma(temp_173, temp_297.w, temp_297.x);",
        "        temp_344 = floatBitsToInt(temp_297.z + temp_297.w);",
        "    }",
    ]

    # Hoist pre-decal emissive intermediates so delay_light_volume collapses em_x/y/z before decals.
    hoist_vars = {"temp_349", "temp_373", "temp_374", "temp_375", "temp_377", "temp_378"}
    hoisted, kept = [], []
    for line in lines:
        m = re.match(r"^    (temp_\d+) = ", line)
        if m and m[1] in hoist_vars:
            hoisted.append(line)
        else:
            kept.append(line)
    anchor = next(i for i, l in enumerate(kept) if l.startswith("    temp_198 = "))
    kept[anchor + 1:anchor + 1] = hoisted

    # Rematerialize tail dither screen coords directly from gl_FragCoord.
    for idx, line in enumerate(kept):
        if line.startswith("    temp_376 = temp_1 *"):
            kept[idx] = re.sub(r"\btemp_1\b", "gl_FragCoord.y", line)
        elif line.startswith("    temp_379 = temp_0 *"):
            kept[idx] = re.sub(r"\btemp_0\b", "gl_FragCoord.x", line)

    return dead_temp_elim(delay_light_volume(kept))


# --- 41-post -----------------------------------------------------------------

def post_radial(source):
    """Build a bounded <=7x7 box-filter radial blur using the shader's static sampler,
    anchored to the post-TAAU viewport (fp_c3.data[0..1]) so DynamicRes < 100% never clips."""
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
    emit(1, "// Use the post-TAAU viewport transform (fp_c3.data[0..1]) rather than pre-upscale")
    emit(1, "// fp_c4 ViewSize/BufferSize so DynamicRes < 100% does not clip the Town Map.")
    precise("vec2", "pixel", f"gl_FragCoord.xy - vec2(floatBitsToUint({viewport}.xy))")
    precise("vec2", "uv", f"fma(pixel * {viewport}.zw, {origin}.zw, {origin}.xy)")
    precise("vec2", "center", "uv")
    emit(1, f"int radius = max(0, int({params}.x));")
    emit(1, "// Keep small kernels intact. Sample larger boxes at equal-area cell centers.")
    emit(1, "int width = radius * 2 + 1;")
    emit(1, "int side = radius < 2 ? width : min(radius + 1, 7);")
    precise("float", "stepSize", "float(width) / float(side)")
    precise("vec2", "delta", f"stepSize * ({viewport}.zw * {origin}.zw)")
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


# --- 43-outline-opt ----------------------------------------------------------

def outline_fast(source):
    """Guard character-only GBuffer fetches (1008000C, 10080010 + sqrt/rcp) and
    shading-model attenuation under `temp_10 != 0.0` (100% bit-exact; skips 2 full-720p
    fetches + sqrt/rcp on ~85% non-character pixels)."""
    lines = source.copy()
    i_t7 = next(i for i, l in enumerate(lines) if l.startswith("    temp_7 = textureLod(fp_t_cb1114128_1008000C,"))
    t7_line = lines.pop(i_t7)
    i_t21 = next(i for i, l in enumerate(lines) if l.startswith("    temp_21 = 1.0 / max(sqrt(textureLod(fp_t_cb1114128_10080010,"))
    t21_line = lines.pop(i_t21)
    i_t32 = next(i for i, l in enumerate(lines) if l.startswith("    temp_32 = "))
    atten_expr = (
        "fma((-(temp_10)), clamp(0.0 + ((int(uint(max(roundEven(temp_7.y * 255.0), 0.0))) & 15) != 9"
        " ? temp_7.x * 100.0 : 0.0), 0.0, 1.0), 1.0)"
    )
    if atten_expr not in lines[i_t32]:
        raise ValueError("Expected outline attenuation expression not found in temp_32")
    lines[i_t32] = lines[i_t32].replace(atten_expr, "outlineAtten")

    i_t10 = next(i for i, l in enumerate(lines) if l.startswith("    temp_10 = "))
    lines[i_t10 + 1:i_t10 + 1] = [
        "    // temp_7 and temp_21 only affect character/outline pixels where temp_10 != 0.0 (~10-15% of screen).",
        "    precise float outlineAtten = 1.0;",
        "    temp_21 = 1.0;",
        "    if (temp_10 != 0.0)",
        "    {",
        "    " + t7_line,
        f"        outlineAtten = {atten_expr};",
        "    " + t21_line,
        "    }",
    ]
    return dead_temp_elim(lines)


# --- Rule table pinned to upstream v0.1.6 o2n_xlate .glsl.gz digests ---------

RULES = {
    ("df531fba14a47082", "@ao:fast"): ("067f15c2299291a1", ao_fast),
    ("df531fba14a47082", "@ao:off"): ("067f15c2299291a1", ao_off),
    ("da326343f500e654", "@reflect:fast"): ("0520a305805ce17b", environment_fast),
    ("b6e377d0c80a4e27", "@reflect:fast"): ("cae31db26dd02a57", capture_fast),
    ("da326343f500e654", "@reflect:lite"): ("0520a305805ce17b", environment_lite),
    ("b6e377d0c80a4e27", "@reflect:lite"): ("cae31db26dd02a57", capture_lite),
    ("39b62a40972f6449", "@contact:off"): ("40052ef815202b36", contact_off),
    ("4ebcf1b0b0518298", "@contact:off"): ("38e2195b4b22d26f", contact_off),
    ("1d0189ca6055f8c3", "@contact:off"): ("b72010dee96d0b15", contact_off),
    ("48a869d61415829c", "@contact:off"): ("a052e05ca37a316d", contact_off),
    ("782c0dcc3f28ac22", "@contact:off"): ("5335f474ea8f6a5d", contact_off),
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
    ("2084f5be39893a33", "@gbuffer:fast"): ("10da7a56c80a0c50", gbuffer_fast),
    ("ff38f585d7516289", "@gbuffer:fast"): ("7186b25c5be6709a", gbuffer_fast),
    ("a7e9cc40a810fae8", "@gbuffer:fast"): ("10ea1ab22d776642", gbuffer_fast),
    ("263ec44c9405a6fa", "@gbuffer:fast"): ("0c26e05b7fe3ccff", gbuffer_fast),
    ("e18717a7fe48ec07", "@gbuffer:fast"): ("99babe1271167c04", gbuffer_fast),
    ("2bd5ae6ff3838830", "@gbuffer:fast"): ("d801e2fd9b9b3fed", gbuffer_fast),
    ("946c44dea9201328", "@gbuffer:fast"): ("4f26db5beca7b327", gbuffer_fast),
    ("37ae39a92967a8d3", "@gbuffer:fast"): ("d5c22f405a1a6064", gbuffer_fast),
    ("e521a741103eea49", "@gbuffer:fast"): ("79ab7cad6aa03575", gbuffer_fast),
    ("55ef5c4ef74af2a4", "@gbuffer:fast"): ("7de96512f908cb84", gbuffer_fast),
    ("9f7995f7c531383e", "@gbuffer:fast"): ("4fbd65007e5b1611", gbuffer_fast),
    ("35ca84ba425b9dfe", "@gbuffer:fast"): ("568fbc5f5b37310d", gbuffer_fast),
    ("4bfb6e7c1f3af79d", "@gbuffer:fast"): ("1c55bb776c5e9651", gbuffer_fast_emissive),
    ("33ee9bcf486c6486", "@post:fast"): ("d7c2cc307062cc44", post_radial),
    ("dacb8f20ed83dced", "@trans:fast"): ("e231ebf1f9e4d5a8", trans_fog),
    ("15a98045e53ece7a", "@trans:fast"): ("0f8f8c417e10403b", trans_forward),
    ("58d85cfb7568f846", "@trans:fast"): ("e3e161ae2763eaa8", trans_forward),
    ("0b0dcd934d3ee178", "@outline:fast"): ("7d84874709ecdd7c", outline_fast),
}


def swaps():
    """Use the profile patch files as the sole authority for destination hashes."""
    for path in sorted((PROFILE / "patches").glob("*.ini")):
        if "37" <= path.name[:2] <= "43":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("shader_swap"):
                    option, key, destination = line.split("=", 1)[1].split()[:3]
                    expected, transform = RULES[key, option]
                    yield key, expected, transform, destination


def _run_sibling(name, folder, out):
    mod_path = PROFILE / name
    if not mod_path.is_file():
        return
    spec = importlib.util.spec_from_file_location(mod_path.stem, mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.prepare(folder, out)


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
    _run_sibling("prepare_shaders_vs.py", folder, out)
    _run_sibling("prepare_shaders_ps_extra.py", folder, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glsl_dir", type=Path)
    parser.add_argument("--out", type=Path, default=PROFILE / "custom_shaders")
    args = parser.parse_args()
    prepare(args.glsl_dir, args.out)


if __name__ == "__main__":
    main()
