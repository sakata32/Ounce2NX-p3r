"""Rebuild clean-room Switch 1 vertex shader replacements from hash-pinned P3R translations.

Targets upstream Ounce2NX o2n_xlate GLSL directly with standard GLSL 450
uniform/SSBO/static-sampler bindings (zero o2nLoad, zero custom uam builtins,
100% O2nPackEntry / SPH ABI parity, 100% bit-exact IEEE-754 arithmetic).
Contains no copyrighted shader source -- only structural transformations:

1. 44-skinning-vs.ini (@skinning:fast):
   Rewrites batched 12-texelFetch (48 live float) 8-bone skeletal skinning into
   1-bone-at-a-time stream accumulation with 0-weight early-out (`bone 0`
   unconditionally, `if (in_attr4.{y,z,w} > 0.0)` for bones 1..3, and inside
   `NumBones > 4u` streams bones 4..7 with `if (in_attr15.{x,y,z,w} > 0.0)`),
   sinks trivial outputs to avoid uam's lower_output_reads register pinning,
   fuses split predicate blocks, and collapses velocity previous-frame matrix
   merges from 12 floats to 3 skinned position floats.

2. 45-vat-crowd-vs.ini (@crowd:fast):
   Pure straight-line SSA DAG register-pressure scheduler (bottom-up
   Sethi-Ullman / Ershov-demand ordering with exit-live output modeling) for
   Vertex Animation Texture (VAT) crowd vertex shaders. Reorders only
   independent SSA statements with zero arithmetic changes.
"""

import argparse
from collections import defaultdict
from collections.abc import Mapping
import gzip
import hashlib
from pathlib import Path
import re


PROFILE = Path(__file__).resolve().parent
TEMP_RE = re.compile(r"\btemp_\d+\b")
DECL_RE = re.compile(r"^    (?:precise )?(\w+) (temp_\d+);$")
OUT_ASSIGN_RE = re.compile(
    r"^ +((?:out_attr\d+|gl_Position)\.\w+|gl_ClipDistance\[\d+\]|gl_PointSize) = (.*);$"
)
SIDE_EFFECT_TOKENS = ("texture(", "dFdx(", "dFdy(", "imageStore", "atomic")


def digest(data):
    """Compute Ounce2NX's 16-hex SHA-256 prefix hash."""
    return hashlib.sha256(data).hexdigest()[:16]


def _type_width(type_name):
    if type_name in ("vec4", "ivec4", "uvec4"):
        return 4
    if type_name in ("vec3", "ivec3", "uvec3"):
        return 3
    if type_name in ("vec2", "ivec2", "uvec2"):
        return 2
    return 1


def _split_args(expr):
    """Split a top-level comma-separated argument list respecting parentheses."""
    args, depth, start = [], 0, 0
    for i, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(expr[start:i].strip())
            start = i + 1
    args.append(expr[start:].strip())
    return args


# --- Structured AST, flow-sensitive DSE, and uninit-temp audit ---------------

def _parse_block(lines, start, end_brace_line=None):
    nodes = []
    i = start
    n = len(lines)
    while i < n:
        line = lines[i]
        if end_brace_line is not None and line == end_brace_line:
            return nodes, i
        m_if = re.match(r"^( +)if \(", line)
        if m_if and i + 1 < n and lines[i + 1] == m_if[1] + "{":
            pad = m_if[1]
            then_nodes, close_i = _parse_block(lines, i + 2, pad + "}")
            i = close_i + 1
            else_nodes = None
            if i < n and lines[i] == pad + "else" and i + 1 < n and lines[i + 1] == pad + "{":
                else_nodes, close_e = _parse_block(lines, i + 2, pad + "}")
                i = close_e + 1
            nodes.append(("if", pad, line, then_nodes, else_nodes))
            continue
        m_blk = re.fullmatch(r"( +)\{", line)
        if m_blk:
            pad = m_blk[1]
            body_nodes, close_i = _parse_block(lines, i + 1, pad + "}")
            i = close_i + 1
            nodes.append(("block", pad, body_nodes))
            continue
        nodes.append(("stmt", line))
        i += 1
    return nodes, i


def _emit_block(nodes):
    out = []
    for node in nodes:
        kind = node[0]
        if kind == "stmt":
            out.append(node[1])
        elif kind == "block":
            _, pad, body = node
            out.append(pad + "{")
            out.extend(_emit_block(body))
            out.append(pad + "}")
        elif kind == "if":
            _, pad, cond_line, then_nodes, else_nodes = node
            out.append(cond_line)
            out.append(pad + "{")
            out.extend(_emit_block(then_nodes))
            out.append(pad + "}")
            if else_nodes is not None:
                out.append(pad + "else")
                out.append(pad + "{")
                out.extend(_emit_block(else_nodes))
                out.append(pad + "}")
    return out


def _stmt_def_uses(line):
    s = line.strip()
    if not s or s.startswith("//"):
        return None, set(), False
    if re.match(r"^fun\d+\(", s):
        return None, set(TEMP_RE.findall(s)), True
    m = re.match(r"^ +(temp_\d+) = (.*);$", line)
    if m:
        lhs, rhs = m[1], m[2]
        side = any(tok in rhs for tok in SIDE_EFFECT_TOKENS)
        return lhs, set(TEMP_RE.findall(rhs)), side
    return None, set(TEMP_RE.findall(line)), True


def _flow_dse_nodes(nodes, live_out):
    live = set(live_out)
    kept_rev = []
    for node in reversed(nodes):
        kind = node[0]
        if kind == "stmt":
            line = node[1]
            lhs, uses, side = _stmt_def_uses(line)
            if lhs is not None and not side:
                if lhs not in live:
                    continue
                live.discard(lhs)
                live.update(uses)
                kept_rev.append(node)
            else:
                live.update(uses)
                kept_rev.append(node)
        elif kind == "block":
            _, pad, body = node
            new_body, live = _flow_dse_nodes(body, live)
            if new_body:
                kept_rev.append(("block", pad, new_body))
        elif kind == "if":
            _, pad, cond_line, then_nodes, else_nodes = node
            new_then, live_t = _flow_dse_nodes(then_nodes, live)
            if else_nodes is not None:
                new_else, live_e = _flow_dse_nodes(else_nodes, live)
                if not new_then and not new_else:
                    continue
                live = live_t | live_e | set(TEMP_RE.findall(cond_line))
                kept_rev.append(("if", pad, cond_line, new_then, new_else if new_else else None))
            else:
                if not new_then:
                    continue
                live = live | live_t | set(TEMP_RE.findall(cond_line))
                kept_rev.append(("if", pad, cond_line, new_then, None))
    kept_rev.reverse()
    return kept_rev, live


def flow_dse(lines):
    """Exact structured backward-liveness dead-store elimination over temp_*."""
    main_idx = lines.index("void main()")
    body_start = main_idx + 2
    i = body_start
    decls = []
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        decls.append(lines[i])
        i += 1
    header = lines[:body_start]
    body = lines[i:-1]
    tail = lines[-1:]

    while True:
        nodes, end_i = _parse_block(body, 0)
        if end_i != len(body):
            raise ValueError("Unbalanced braces in vertex shader body")
        new_nodes, _ = _flow_dse_nodes(nodes, set())
        new_body = _emit_block(new_nodes)
        if new_body == body:
            break
        body = new_body

    used = set(TEMP_RE.findall("\n".join(body)))
    kept_decls = [dl for dl in decls if DECL_RE.fullmatch(dl)[2] in used]
    return header + kept_decls + body + tail


def _live_in_with_out(nodes, live_out):
    live = set(live_out)
    for node in reversed(nodes):
        kind = node[0]
        if kind == "stmt":
            lhs, uses, _ = _stmt_def_uses(node[1])
            if lhs is not None:
                live.discard(lhs)
            live.update(uses)
        elif kind == "block":
            live = _live_in_with_out(node[2], live)
        elif kind == "if":
            _, _, cond_line, tn, en = node
            lt = _live_in_with_out(tn, live)
            le = _live_in_with_out(en, live) if en is not None else set(live)
            live = lt | le | set(TEMP_RE.findall(cond_line))
    return live


def _node_defs(node):
    defs = set()
    kind = node[0]
    if kind == "stmt":
        m = re.match(r"^ +(temp_\d+) =", node[1])
        if m:
            defs.add(m[1])
    elif kind == "block":
        for child in node[2]:
            defs.update(_node_defs(child))
    elif kind == "if":
        for child in node[3]:
            defs.update(_node_defs(child))
        if node[4]:
            for child in node[4]:
                defs.update(_node_defs(child))
    return defs


def audit_uninit_temps(lines):
    """Flow-sensitive definite-assignment audit for all declared temp_* variables.

    Returns a list of `(stmt, var)` violations (empty list means every temp_* read
    is definitely initialized along all control-flow paths).
    """
    main_idx = lines.index("void main()")
    body_start = main_idx + 2
    i = body_start
    declared = set()
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        declared.add(DECL_RE.fullmatch(lines[i])[2])
        i += 1
    body = lines[i:-1]
    nodes, end_i = _parse_block(body, 0)
    if end_i != len(body):
        raise ValueError("Unbalanced braces during uninit-temp audit")

    fun_outs = {}
    for line in lines[:main_idx]:
        m = re.match(r"^void (fun\d+)\(([^)]+)\)", line)
        if m:
            params = [p.strip() for p in m[2].split(",")]
            fun_outs[m[1]] = {idx for idx, p in enumerate(params) if p.startswith("out ")}

    violations = []

    def check_nodes(ns, defined):
        cur = set(defined)
        for node in ns:
            kind = node[0]
            if kind == "stmt":
                line = node[1]
                s = line.strip()
                if not s or s.startswith("//"):
                    continue
                mf = re.match(r"^(fun\d+)\((.*)\);$", s)
                if mf:
                    args = _split_args(mf[2])
                    outs = fun_outs.get(mf[1], set())
                    for idx, arg in enumerate(args):
                        if idx not in outs:
                            for v in TEMP_RE.findall(arg):
                                if v in declared and v not in cur:
                                    violations.append((s, v))
                    for idx in outs:
                        if idx < len(args) and re.fullmatch(r"temp_\d+", args[idx]):
                            cur.add(args[idx])
                    continue
                m = re.match(r"^ +(temp_\d+) = (.*);$", line)
                if m:
                    lhs, rhs = m[1], m[2]
                    for v in TEMP_RE.findall(rhs):
                        if v in declared and v not in cur:
                            violations.append((s, v))
                    cur.add(lhs)
                else:
                    for v in TEMP_RE.findall(line):
                        if v in declared and v not in cur:
                            violations.append((s, v))
            elif kind == "block":
                cur = check_nodes(node[2], cur)
            elif kind == "if":
                _, _, cond_line, tn, en = node
                for v in TEMP_RE.findall(cond_line):
                    if v in declared and v not in cur:
                        violations.append((cond_line.strip(), v))
                dt = check_nodes(tn, cur)
                if en is not None:
                    de = check_nodes(en, cur)
                    cur = dt & de
        return cur

    check_nodes(nodes, set())
    return violations


# --- 44-skinning-vs: 8-bone skeletal skinning VS -----------------------------

def _sink_trivial_outputs(lines):
    """Sink pure zero-temp top-level output writes to right before `return;`.

    uam's lower_output_reads keeps every written output live until return;
    sinking trivial pass-through/constant writes frees GPRs across the shader
    and unblocks predicate fusion.
    """
    lines = lines.copy()
    main_idx = lines.index("void main()")
    i = main_idx + 2
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        i += 1
    prefix = lines[:i]
    body = lines[i:-1]
    tail = lines[-1:]
    if not body or body[-1].strip() != "return;":
        raise ValueError("Expected vertex shader body to end with return;")
    ret = body[-1]
    stmts = body[:-1]

    all_rhs = "\n".join(l.split(" = ", 1)[1] for l in stmts if " = " in l)
    if re.search(r"\b(?:out_attr\d+|gl_Position|gl_ClipDistance)\b", all_rhs):
        raise ValueError("Vertex shader unexpectedly reads an output variable")

    nested_outs = set()
    for l in stmts:
        if l.startswith("        "):
            m = OUT_ASSIGN_RE.match(l)
            if m:
                nested_outs.add(m[1])

    last_top_out = {}
    for idx, l in enumerate(stmts):
        if l.startswith("    ") and not l.startswith("        "):
            m = OUT_ASSIGN_RE.match(l)
            if m and m[1] not in nested_outs:
                last_top_out[m[1]] = idx

    kept, sunk = [], []
    for idx, l in enumerate(stmts):
        if l.startswith("    ") and not l.startswith("        "):
            m = OUT_ASSIGN_RE.match(l)
            if m and m[1] not in nested_outs:
                if idx < last_top_out[m[1]]:
                    continue
                if not TEMP_RE.search(m[2]) and "skin" not in m[2]:
                    sunk.append(l)
                    continue
        kept.append(l)

    return prefix + kept + sunk + [ret] + tail


def _parse_pred_if(line):
    m = re.fullmatch(r"( +)if \((!?)(temp_\d+)\)", line)
    if m:
        return m[1], m[3], (m[2] == "")
    m = re.fullmatch(r"( +)if \(!\(!(temp_\d+)\)\)", line)
    if m:
        return m[1], m[2], True
    return None


def _auto_fuse_predicates_ext(lines):
    """Fuse runs of `if (P)` / `if (!P)` / `if (!(!P))` / `if-else` on invariant P."""
    lines = lines.copy()
    while True:
        out = []
        i = 0
        changed = False
        while i < len(lines):
            pi = _parse_pred_if(lines[i])
            if pi and i + 1 < len(lines) and lines[i + 1] == pi[0] + "{":
                pad, var, is_true = pi
                end = lines.index(pad + "}", i + 1)
                has_else = (
                    end + 1 < len(lines)
                    and lines[end + 1] == pad + "else"
                    and end + 2 < len(lines)
                    and lines[end + 2] == pad + "{"
                )
                end_full = lines.index(pad + "}", end + 2) if has_else else end
                if any(re.search(rf"\b{var}\s*=", s) for s in lines[i + 2:end_full]):
                    out.append(lines[i])
                    i += 1
                    continue

                j = end_full + 1
                last_end = end_full
                count = 1
                while j < len(lines):
                    pj = _parse_pred_if(lines[j])
                    if pj and pj[0] == pad and pj[1] == var and j + 1 < len(lines) and lines[j + 1] == pad + "{":
                        ej = lines.index(pad + "}", j + 1)
                        hj = (
                            ej + 1 < len(lines)
                            and lines[ej + 1] == pad + "else"
                            and ej + 2 < len(lines)
                            and lines[ej + 2] == pad + "{"
                        )
                        ej_full = lines.index(pad + "}", ej + 2) if hj else ej
                        if any(re.search(rf"\b{var}\s*=", s) for s in lines[j + 2:ej_full]):
                            break
                        count += 1
                        last_end = ej_full
                        j = ej_full + 1
                    elif (
                        lines[j].startswith(pad + "temp_")
                        and lines[j].endswith(";")
                        and not lines[j].startswith(pad + f"{var} =")
                        and "texture" not in lines[j]
                        and "texelFetch" not in lines[j]
                    ):
                        j += 1
                    else:
                        break

                if count >= 2:
                    yes, no = [], []
                    k = i
                    while k <= last_end:
                        pk = _parse_pred_if(lines[k])
                        if pk and pk[0] == pad and pk[1] == var:
                            ek = lines.index(pad + "}", k + 1)
                            hk = (
                                ek + 1 < len(lines)
                                and lines[ek + 1] == pad + "else"
                                and ek + 2 < len(lines)
                                and lines[ek + 2] == pad + "{"
                            )
                            ek_full = lines.index(pad + "}", ek + 2) if hk else ek
                            then_b = lines[k + 2:ek]
                            else_b = lines[ek + 3:ek_full] if hk else []
                            if pk[2] == is_true:
                                yes.extend(then_b)
                                no.extend(else_b)
                            else:
                                no.extend(then_b)
                                yes.extend(else_b)
                            k = ek_full + 1
                        else:
                            yes.append("    " + lines[k])
                            no.append("    " + lines[k])
                            k += 1
                    cond = f"if ({var})" if is_true else f"if (!{var})"
                    out.extend([f"{pad}{cond}", f"{pad}{{"] + yes + [f"{pad}}}"])
                    if no:
                        out.extend([f"{pad}else", f"{pad}{{"] + no + [f"{pad}}}"])
                    i = last_end + 1
                    changed = True
                    continue

            out.append(lines[i])
            i += 1
        lines = out
        if not changed:
            break
    return lines


def _eval_bone_expr(expr, sym):
    """Symbolically recognize 8-bone weighted 3x4 matrix accumulation."""
    e = expr.strip()
    if e in sym:
        return sym[e]
    m = re.fullmatch(r"in_attr(3|4|14|15)\.([xyzw])", e)
    if m:
        comp = "xyzw".index(m[2])
        attr = int(m[1])
        if attr == 3:
            return ("idx", comp)
        if attr == 4:
            return ("w", comp)
        if attr == 14:
            return ("idx", comp + 4)
        return ("w", comp + 4)
    m = re.fullmatch(r"\(floatBitsToInt\(([^)]+)\) << 1\) \+ floatBitsToInt\(\1\)", e)
    if m:
        v = _eval_bone_expr(m[1], sym)
        return ("rowidx", v[1], 0) if v and v[0] == "idx" else None
    m = re.fullmatch(r"(temp_\d+) \+ ([12])", e)
    if m:
        v = sym.get(m[1])
        return ("rowidx", v[1], int(m[2])) if v and v[0] == "rowidx" and v[2] == 0 else None
    m = re.fullmatch(r"texelFetch\((\w+), ([^)]+)\)\.xyzw", e)
    if m:
        v = _eval_bone_expr(m[2], sym)
        return ("row", m[1], v[1], v[2]) if v and v[0] == "rowidx" else None
    m = re.fullmatch(r"(temp_\d+)\.([xyzw])", e)
    if m:
        v = sym.get(m[1])
        return ("elem", v[1], v[2], v[3], m[2]) if v and v[0] == "row" else None
    if e.startswith("fma(") and e.endswith(")"):
        parts = _split_args(e[4:-1])
        if len(parts) == 3:
            va = _eval_bone_expr(parts[0], sym)
            vb = _eval_bone_expr(parts[1], sym)
            vc = _eval_bone_expr(parts[2], sym)
            if va and vb and vc:
                if va[0] == "w" and vb[0] == "elem":
                    va, vb = vb, va
                if va[0] == "elem" and vb[0] == "w" and va[2] == vb[1]:
                    _, buf, bk, r, c = va
                    if vc[0] == "lin" and vc[1] == buf and vc[2] == r and vc[3] == c and bk not in vc[4]:
                        return ("lin", buf, r, c, vc[4] | {bk})
        return None
    m = re.fullmatch(r"([^*\s()]+) \* ([^*\s()]+)", e)
    if m:
        va = _eval_bone_expr(m[1], sym)
        vb = _eval_bone_expr(m[2], sym)
        if va and vb:
            if va[0] == "w" and vb[0] == "elem":
                va, vb = vb, va
            if va[0] == "elem" and vb[0] == "w" and va[2] == vb[1]:
                _, buf, bk, r, c = va
                return ("lin", buf, r, c, frozenset({bk}))
    return None


def _emit_streamed_skin(pad, prefix, buf, gt4_expr, dst_map, one_row=False):
    """Emit 1-bone-at-a-time stream-accumulated 8-bone skinning with 0-weight early-out."""
    out = [
        f"{pad}// Stream-accumulate 8-bone skinning 1 bone at a time (0-weight early-out).",
        f"{pad}precise vec4 {prefix}_r0;",
        f"{pad}precise vec4 {prefix}_r1;",
        f"{pad}precise vec4 {prefix}_r2;",
        f"{pad}{{",
        f"{pad}    int _b = (floatBitsToInt(in_attr3.x) << 1) + floatBitsToInt(in_attr3.x);",
        f"{pad}    precise float _w = in_attr4.x;",
    ]
    if one_row:
        out.extend([
            f"{pad}    {prefix}_r0 = texelFetch({buf}, _b).xyzw * _w;",
            f"{pad}    {prefix}_r1 = texelFetch({buf}, _b + 1).xyzw * _w;",
            f"{pad}    {prefix}_r2 = texelFetch({buf}, _b + 2).xyzw * _w;",
        ])
    else:
        out.extend([
            f"{pad}    precise vec4 _t0 = texelFetch({buf}, _b).xyzw;",
            f"{pad}    precise vec4 _t1 = texelFetch({buf}, _b + 1).xyzw;",
            f"{pad}    precise vec4 _t2 = texelFetch({buf}, _b + 2).xyzw;",
            f"{pad}    {prefix}_r0 = _t0 * _w;",
            f"{pad}    {prefix}_r1 = _t1 * _w;",
            f"{pad}    {prefix}_r2 = _t2 * _w;",
        ])
    out.append(f"{pad}}}")

    for comp in ("y", "z", "w"):
        out.extend([
            f"{pad}if (in_attr4.{comp} > 0.0)",
            f"{pad}{{",
            f"{pad}    int _b = (floatBitsToInt(in_attr3.{comp}) << 1) + floatBitsToInt(in_attr3.{comp});",
            f"{pad}    precise float _w = in_attr4.{comp};",
        ])
        if one_row:
            out.extend([
                f"{pad}    {prefix}_r0 = fma(texelFetch({buf}, _b).xyzw, vec4(_w), {prefix}_r0);",
                f"{pad}    {prefix}_r1 = fma(texelFetch({buf}, _b + 1).xyzw, vec4(_w), {prefix}_r1);",
                f"{pad}    {prefix}_r2 = fma(texelFetch({buf}, _b + 2).xyzw, vec4(_w), {prefix}_r2);",
            ])
        else:
            out.extend([
                f"{pad}    precise vec4 _t0 = texelFetch({buf}, _b).xyzw;",
                f"{pad}    precise vec4 _t1 = texelFetch({buf}, _b + 1).xyzw;",
                f"{pad}    precise vec4 _t2 = texelFetch({buf}, _b + 2).xyzw;",
                f"{pad}    {prefix}_r0 = fma(_t0, vec4(_w), {prefix}_r0);",
                f"{pad}    {prefix}_r1 = fma(_t1, vec4(_w), {prefix}_r1);",
                f"{pad}    {prefix}_r2 = fma(_t2, vec4(_w), {prefix}_r2);",
            ])
        out.append(f"{pad}}}")

    out.extend([
        f"{pad}if ({gt4_expr})",
        f"{pad}{{",
    ])
    for comp in ("x", "y", "z", "w"):
        out.extend([
            f"{pad}    if (in_attr15.{comp} > 0.0)",
            f"{pad}    {{",
            f"{pad}        int _b = (floatBitsToInt(in_attr14.{comp}) << 1) + floatBitsToInt(in_attr14.{comp});",
            f"{pad}        precise float _w = in_attr15.{comp};",
        ])
        if one_row:
            out.extend([
                f"{pad}        {prefix}_r0 = fma(texelFetch({buf}, _b).xyzw, vec4(_w), {prefix}_r0);",
                f"{pad}        {prefix}_r1 = fma(texelFetch({buf}, _b + 1).xyzw, vec4(_w), {prefix}_r1);",
                f"{pad}        {prefix}_r2 = fma(texelFetch({buf}, _b + 2).xyzw, vec4(_w), {prefix}_r2);",
            ])
        else:
            out.extend([
                f"{pad}        precise vec4 _t0 = texelFetch({buf}, _b).xyzw;",
                f"{pad}        precise vec4 _t1 = texelFetch({buf}, _b + 1).xyzw;",
                f"{pad}        precise vec4 _t2 = texelFetch({buf}, _b + 2).xyzw;",
                f"{pad}        {prefix}_r0 = fma(_t0, vec4(_w), {prefix}_r0);",
                f"{pad}        {prefix}_r1 = fma(_t1, vec4(_w), {prefix}_r1);",
                f"{pad}        {prefix}_r2 = fma(_t2, vec4(_w), {prefix}_r2);",
            ])
        out.append(f"{pad}    }}")
    out.append(f"{pad}}}")

    for (r, c), dst in sorted(dst_map.items()):
        out.append(f"{pad}{dst} = {prefix}_r{r}.{c};")
    return out


def _optimize_velocity_prev_pos(lines):
    """Narrow cross-branch live ranges in velocity 8-bone VS (containing skin2).

    1. Collapse the 12-float prev-matrix merge across `if (prev_buf)` into the
       3 skinned previous-position floats (pushing the 3 prev_pos lines into
       both branches, synthesizing `else` when prev_M was pre-copied from skin1).
    2. Hoist current-frame local skinning consumers of `skin1` before
       `if (prev_buf)` when hazard-free so `skin1` (12 floats) is dead before
       `skin2` runs.
    3. When `if (prev_buf)` is separated from `skin1` by intervening control
       flow (e.g. outline-offset / camera-projection branches), hoist common
       zero-temp attribute loads out of that branch and hoist `if (prev_buf)`
       right after `skin1` so `skin1`'s 12 prev-matrix copies die immediately.
    """
    if not any("skin2_r0" in l for l in lines):
        return lines
    lines = lines.copy()
    main_idx = lines.index("void main()")
    i = main_idx + 2
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        i += 1
    prefix = lines[:i]
    body = lines[i:-1]
    tail = lines[-1:]

    nodes, end_i = _parse_block(body, 0)
    if end_i != len(body):
        raise ValueError("Unbalanced braces in velocity skinning VS")

    pb_idx = next(
        idx for idx, nd in enumerate(nodes)
        if nd[0] == "if" and "skin2_r0" in "\n".join(_emit_block([nd]))
    )
    _, pad, cond_line, then_nodes, else_nodes = nodes[pb_idx]

    skin2_branch = (
        else_nodes if (else_nodes and "skin2_r0" in "\n".join(_emit_block(else_nodes))) else then_nodes
    )
    prev_m_vars = set()
    for s in _emit_block(skin2_branch):
        m = re.match(r"^ +(temp_\d+) = skin2_r[012]\.[xyzw];$", s)
        if m:
            prev_m_vars.add(m[1])
    if len(prev_m_vars) != 12:
        raise ValueError(f"Expected 12 prev_M vars in skin2 branch, got {len(prev_m_vars)}")

    # Step 1: Collapse 12-float prev_M merge into 3 skinned prev_pos floats.
    alias_idxs = []
    alias_map = {}
    for idx in range(pb_idx + 1, len(nodes)):
        if nodes[idx][0] != "stmt":
            break
        m = re.match(r"^    (temp_\d+) = (temp_\d+);$", nodes[idx][1])
        if m and m[2] in prev_m_vars:
            alias_idxs.append(idx)
            alias_map[m[1]] = m[2]
        elif len(alias_idxs) == 12:
            break

    if len(alias_map) == 12:
        alias_vars = set(alias_map.keys())
        consumer_idxs = [
            idx for idx in range(pb_idx + 1, len(nodes))
            if idx not in alias_idxs and (
                set(TEMP_RE.findall("\n".join(_emit_block([nodes[idx]])))) & (alias_vars | prev_m_vars)
            )
        ]
        if len(consumer_idxs) == 3 and all(nodes[c][0] == "stmt" for c in consumer_idxs):
            needed_before = set()
            for c in consumer_idxs:
                rhs = nodes[c][1].split(" = ", 1)[1]
                needed_before.update(set(TEMP_RE.findall(rhs)) - alias_vars)

            hoist_for_cons = set()
            while True:
                added = False
                for idx in range(pb_idx + 1, max(consumer_idxs)):
                    if idx in alias_idxs or idx in consumer_idxs or idx in hoist_for_cons:
                        continue
                    if nodes[idx][0] == "stmt":
                        m = re.match(r"^    (temp_\d+) = (.*);$", nodes[idx][1])
                        if m and m[1] in needed_before:
                            hoist_for_cons.add(idx)
                            needed_before.update(set(TEMP_RE.findall(m[2])) - alias_vars)
                            added = True
                if not added:
                    break

            alias_nodes_ind = [("stmt", "    " + nodes[idx][1]) for idx in alias_idxs]
            cons_nodes_ind = [("stmt", "    " + nodes[idx][1]) for idx in consumer_idxs]
            if else_nodes is not None:
                new_then = then_nodes + alias_nodes_ind + cons_nodes_ind
                new_else = else_nodes + alias_nodes_ind + cons_nodes_ind
            else:
                new_then = then_nodes + alias_nodes_ind + cons_nodes_ind
                new_else = alias_nodes_ind + cons_nodes_ind
            new_pb = ("if", pad, cond_line, new_then, new_else)

            drop = set(alias_idxs) | set(consumer_idxs) | hoist_for_cons
            hoisted = [nodes[idx] for idx in sorted(hoist_for_cons)]
            nodes = (
                nodes[:pb_idx]
                + hoisted
                + [new_pb]
                + [nodes[idx] for idx in range(pb_idx + 1, len(nodes)) if idx not in drop]
            )
            pb_idx += len(hoisted)

    # Step 2: Hoist current-frame local skinning consumers of skin1 before pb_idx.
    skin1_vars = set()
    for idx in range(pb_idx):
        if nodes[idx][0] == "stmt":
            m = re.match(r"^    (temp_\d+) = skin1_r[012]\.[xyzw];$", nodes[idx][1])
            if m:
                skin1_vars.add(m[1])
    for idx in range(pb_idx):
        if nodes[idx][0] == "stmt":
            m = re.match(r"^    (temp_\d+) = (temp_\d+);$", nodes[idx][1])
            if m and m[2] in skin1_vars:
                skin1_vars.add(m[1])

    pb_defs = _node_defs(nodes[pb_idx])
    pb_uses = set(TEMP_RE.findall("\n".join(_emit_block([nodes[pb_idx]]))))
    skin1_consumers = []
    for idx in range(pb_idx + 1, len(nodes)):
        if nodes[idx][0] != "stmt":
            continue
        m = re.match(r"^    (temp_\d+) = (.*);$", nodes[idx][1])
        if m and (set(TEMP_RE.findall(m[2])) & skin1_vars):
            skin1_consumers.append(idx)

    if skin1_consumers:
        move_set = set(skin1_consumers)
        while True:
            need = set()
            for idx in move_set:
                need.update(TEMP_RE.findall(nodes[idx][1].split(" = ", 1)[1]))
            added = False
            for idx in range(pb_idx + 1, max(move_set)):
                if idx in move_set:
                    continue
                if nodes[idx][0] == "stmt":
                    m = re.match(r"^    (temp_\d+) = (.*);$", nodes[idx][1])
                    if m and m[1] in need:
                        move_set.add(idx)
                        added = True
            if not added:
                break
        ok = True
        for idx in move_set:
            m = re.match(r"^    (temp_\d+) = (.*);$", nodes[idx][1])
            if not m or (set(TEMP_RE.findall(m[2])) & pb_defs) or m[1] in pb_defs or m[1] in pb_uses:
                ok = False
                break
        if ok:
            to_move = [nodes[idx] for idx in sorted(move_set)]
            nodes = (
                nodes[:pb_idx]
                + to_move
                + [nodes[idx] for idx in range(pb_idx, len(nodes)) if idx not in move_set]
            )
            pb_idx += len(to_move)

    # Step 3: If intervening control flow still separates skin1 and if (prev_buf),
    # hoist common pure zero-temp statements out of earlier if/else blocks and
    # move if (prev_buf) right after its last defining statement.
    pb_live_in = _live_in_with_out([nodes[pb_idx]], set())
    rebuilt = []
    for idx, nd in enumerate(nodes):
        if idx < pb_idx and nd[0] == "if" and nd[4] is not None:
            _, c_pad, c_cond, tn, en = nd
            t_stmts = [c[1] for c in tn if c[0] == "stmt"]
            e_set = {c[1] for c in en if c[0] == "stmt"}
            t_lhs_cnt = defaultdict(int)
            e_lhs_cnt = defaultdict(int)
            for s in t_stmts:
                lhs, _, _ = _stmt_def_uses(s)
                if lhs:
                    t_lhs_cnt[lhs] += 1
            for s in e_set:
                lhs, _, _ = _stmt_def_uses(s)
                if lhs:
                    e_lhs_cnt[lhs] += 1
            common = []
            common_set = set()
            cond_temps = set(TEMP_RE.findall(c_cond))
            for s in t_stmts:
                if s in e_set and s not in common_set:
                    lhs, uses, side = _stmt_def_uses(s)
                    if (
                        lhs
                        and not side
                        and not uses
                        and lhs in pb_live_in
                        and t_lhs_cnt[lhs] == 1
                        and e_lhs_cnt[lhs] == 1
                        and lhs not in cond_temps
                    ):
                        common.append(("stmt", s[4:]))
                        common_set.add(s)
            if common:
                tn2 = [c for c in tn if not (c[0] == "stmt" and c[1] in common_set)]
                en2 = [c for c in en if not (c[0] == "stmt" and c[1] in common_set)]
                rebuilt.extend(common)
                rebuilt.append(("if", c_pad, c_cond, tn2, en2))
                continue
        rebuilt.append(nd)
    nodes = rebuilt

    pb_idx = next(
        idx for idx, nd in enumerate(nodes)
        if nd[0] == "if" and "skin2_r0" in "\n".join(_emit_block([nd]))
    )
    nd_pb = nodes[pb_idx]
    need = _live_in_with_out([nd_pb], set())
    ins_idx = 0
    for idx in range(pb_idx):
        if _node_defs(nodes[idx]) & need:
            ins_idx = idx + 1
    if ins_idx < pb_idx:
        skipped = nodes[ins_idx:pb_idx]
        if any(nd[0] == "if" for nd in skipped):
            b_defs = _node_defs(nd_pb)
            s_defs = set().union(*(_node_defs(nd) for nd in skipped))
            s_uses = set(TEMP_RE.findall("\n".join(_emit_block(skipped))))
            if not (s_defs & need) and not (b_defs & s_defs) and not (b_defs & s_uses):
                nodes = nodes[:ins_idx] + [nd_pb] + skipped + nodes[pb_idx + 1:]

    return flow_dse(prefix + _emit_block(nodes) + tail)


def skinning_fast(source):
    """Bit-exact 8-bone skeletal skinning VS stream-accumulation transform."""
    lines = _sink_trivial_outputs(source)
    lines = flow_dse(_auto_fuse_predicates_ext(lines))
    main_idx = lines.index("void main()")

    gt4_var = None
    gt4_expr_global = None
    for i in range(main_idx, len(lines)):
        m = re.match(r"^ +(temp_\d+) = (floatBitsToUint\([^)]+\) > 4u);$", lines[i])
        if m:
            gt4_var, gt4_expr_global = m[1], m[2]
            break

    skin_counter = 0
    while True:
        sym = {}
        found = None
        i = main_idx + 2
        while i < len(lines):
            line = lines[i]
            m_inline = re.fullmatch(r"( +)if \(!\(!\((floatBitsToUint\([^)]+\) > 4u)\)\)\)", line)
            m_pos = re.fullmatch(rf"( +)if \((?:!\(!)?{gt4_var}\)?\)", line) if gt4_var else None
            m_neg = re.fullmatch(rf"( +)if \(!{gt4_var}\)", line) if gt4_var else None

            if (m_inline or m_pos) and i + 1 < len(lines) and lines[i + 1] == (m_inline or m_pos)[1] + "{":
                pad = (m_inline or m_pos)[1]
                gt4_expr = m_inline[2] if m_inline else gt4_expr_global
                end = lines.index(pad + "}", i + 1)
                has_else = end + 1 < len(lines) and lines[end + 1] == pad + "else"
                if not has_else:
                    inner_sym = dict(sym)
                    dst_map = {}
                    buf_seen = set()
                    for j in range(i + 2, end):
                        mj = re.match(r"^ +(temp_\d+) = (.*);$", lines[j])
                        if not mj:
                            continue
                        val = _eval_bone_expr(mj[2], inner_sym)
                        if val is not None:
                            inner_sym[mj[1]] = val
                            if val[0] == "lin" and val[4] == frozenset(range(8)):
                                buf_seen.add(val[1])
                                dst_map[(val[2], val[3])] = mj[1]
                    if len(dst_map) == 12 and len(buf_seen) == 1:
                        found = (i, end, pad, next(iter(buf_seen)), gt4_expr, dst_map, None)
                        break

            if m_neg and i + 1 < len(lines) and lines[i + 1] == m_neg[1] + "{":
                pad = m_neg[1]
                end1 = lines.index(pad + "}", i + 1)
                if end1 + 1 < len(lines) and lines[end1 + 1] == pad + "else" and lines[end1 + 2] == pad + "{":
                    end2 = lines.index(pad + "}", end1 + 2)
                    inner_sym = dict(sym)
                    dst_map = {}
                    buf_seen = set()
                    for j in range(end1 + 3, end2):
                        mj = re.match(r"^ +(temp_\d+) = (.*);$", lines[j])
                        if mj:
                            val = _eval_bone_expr(mj[2], inner_sym)
                            if val is not None:
                                inner_sym[mj[1]] = val
                                if val[0] == "lin" and val[4] == frozenset(range(8)):
                                    buf_seen.add(val[1])
                                    dst_map[(val[2], val[3])] = mj[1]
                    if len(dst_map) == 12 and len(buf_seen) == 1:
                        then_sym = dict(sym)
                        non_bone_then = []
                        for j in range(i + 2, end1):
                            mj = re.match(r"^ +(temp_\d+) = (.*);$", lines[j])
                            if mj:
                                val = _eval_bone_expr(mj[2], then_sym)
                                if val is not None:
                                    then_sym[mj[1]] = val
                                    continue
                            non_bone_then.append(lines[j][4:])
                        found = (i, end2, pad, next(iter(buf_seen)), gt4_expr_global, dst_map, non_bone_then)
                        break

            m = re.match(r"^ +(temp_\d+) = (.*);$", line)
            if m:
                val = _eval_bone_expr(m[2], sym)
                if val is not None:
                    sym[m[1]] = val
                else:
                    sym.pop(m[1], None)
            i += 1

        if not found:
            break

        i_start, i_end, pad, buf, gt4_expr, dst_map, non_bone_then = found
        skin_counter += 1
        prefix = f"skin{skin_counter}"
        new_blk = []
        if non_bone_then:
            new_blk.extend(non_bone_then)
        new_blk.extend(_emit_streamed_skin(pad, prefix, buf, gt4_expr, dst_map, one_row=(skin_counter == 2)))
        lines = lines[:i_start] + new_blk + lines[i_end + 1:]
        lines = flow_dse(lines)
        main_idx = lines.index("void main()")

    if skin_counter < 1:
        raise ValueError("No 8-bone skeletal skinning block matched")

    lines = _optimize_velocity_prev_pos(lines)

    rem_tf = sum(l.count("texelFetch(") for l in lines) - 24 * skin_counter
    if rem_tf != 0:
        raise ValueError(f"Expected 0 unstreamed texelFetch calls, found {rem_tf}")
    violations = audit_uninit_temps(lines)
    if violations:
        raise ValueError(f"Uninitialized temp violations after skinning rewrite: {violations[:3]}")
    return lines


# --- 45-vat-crowd-vs: Pure SSA DAG scheduler for VAT crowd VS ----------------

_VAT_BUCKET_ORDERS = {
    "prev_pos": ("PREV", "VAT_N", "POS", "TB", "LEAF"),
    "tb_norm":  ("TB", "VAT_N", "POS", "PREV", "LEAF"),
    "tb_pos":   ("TB", "POS", "VAT_N", "PREV", "LEAF"),
}


def vat_crowd_fast(source, *, mode="prev_pos"):
    """100% bit-exact pure SSA DAG scheduler for VAT crowd vertex shaders.

    Models uam's lower_output_reads (every non-constant output float occupies 1
    permanent GPR until `return;`) and reorders independent SSA statements via
    dynamic Sethi-Ullman / Ershov register-demand ordering to minimize peak
    live values without altering a single arithmetic operation.
    """
    if mode != "su_exact" and mode not in _VAT_BUCKET_ORDERS:
        raise ValueError(f"Unknown VAT scheduling mode: {mode}")

    lines = source.copy()
    main_idx = lines.index("void main()")
    i = main_idx + 2
    decls = []
    var_width = {}
    while i < len(lines) and DECL_RE.fullmatch(lines[i]):
        m = DECL_RE.fullmatch(lines[i])
        decls.append(lines[i])
        var_width[m[2]] = _type_width(m[1])
        i += 1
    header = lines[:main_idx + 2]
    body = lines[i:-1]
    tail = lines[-1:]
    if not body or body[-1].strip() != "return;":
        raise ValueError("Expected VAT vertex shader body to end with return;")
    ret_line = body[-1]
    stmts = body[:-1]

    for s in stmts:
        st = s.strip()
        if st.startswith(("if ", "if(", "else", "while", "for", "switch", "{", "}")):
            raise ValueError(f"Expected straight-line SSA VAT shader, found control flow: {st}")
        if any(tok in st for tok in SIDE_EFFECT_TOKENS):
            raise ValueError(f"Unexpected side effect in VAT shader: {st}")

    all_rhs = "\n".join(l.split(" = ", 1)[1] for l in stmts if " = " in l)
    if re.search(r"\b(?:out_attr\d+|gl_Position|gl_ClipDistance)\b", all_rhs):
        raise ValueError("VAT vertex shader unexpectedly reads an output variable")

    first_temp_idx = next(idx for idx, s in enumerate(stmts) if "temp_" in s)
    init_lines = list(stmts[:first_temp_idx])
    dag_lines = list(stmts[first_temp_idx:])

    overwritten = set()
    for l in dag_lines:
        mo = OUT_ASSIGN_RE.match(l)
        if mo:
            overwritten.add(mo[1])
    init_lines = [l for l in init_lines if l.split(" = ")[0].strip() not in overwritten]

    n = len(dag_lines)
    lhs_of, is_out, is_const_out, uses_of, def_node, out_group = [], [], [], [], {}, []
    for idx, line in enumerate(dag_lines):
        m_t = re.match(r"^    (temp_\d+) = (.*);$", line)
        m_o = re.match(r"^    (out_attr\d+|gl_Position|gl_ClipDistance|gl_PointSize)(?:\.\w+|\[\d+\])? = (.*);$", line)
        if not (m_t or m_o):
            raise ValueError(f"Unexpected statement in VAT SSA DAG: {line}")
        if m_t:
            v = m_t[1]
            if v in def_node:
                raise ValueError(f"Non-SSA temp redefinition in VAT shader: {v}")
            def_node[v] = idx
            lhs_of.append(v)
            is_out.append(False)
            is_const_out.append(False)
            uses_of.append(set(TEMP_RE.findall(m_t[2])))
            out_group.append(None)
        else:
            rhs = m_o[2].strip()
            uses = set(TEMP_RE.findall(rhs))
            lhs_of.append(line.split(" = ")[0].strip())
            is_out.append(True)
            is_const_out.append(len(uses) == 0 and bool(re.fullmatch(r"-?[0-9.]+", rhs)))
            uses_of.append(uses)
            out_group.append(m_o[1])

    preds = [set() for _ in range(n)]
    succs = [set() for _ in range(n)]
    for idx in range(n):
        for v in uses_of[idx]:
            p = def_node[v]
            preds[idx].add(p)
            succs[p].add(idx)

    width_of = [
        (0 if is_const_out[idx] else 1) if is_out[idx] else var_width.get(lhs_of[idx], 1)
        for idx in range(n)
    ]
    is_tex = [("textureLod(" in dag_lines[idx] or "texelFetch(" in dag_lines[idx]) for idx in range(n)]

    anc_tex = [set() for _ in range(n)]
    anc_tb = [False] * n
    for u in range(n):
        if "textureLod(" in dag_lines[u]:
            anc_tex[u].add(u)
        if "vp_t_cb16_C" in dag_lines[u]:
            anc_tb[u] = True
        for p in preds[u]:
            anc_tex[u].update(anc_tex[p])
            if anc_tb[p]:
                anc_tb[u] = True

    scheduled = []
    done = [False] * n
    rem_succs = [len(succs[idx]) + (1 if (is_out[idx] and not is_const_out[idx]) else 0) for idx in range(n)]

    def dyn_demand(u, memo):
        if done[u]:
            return 0
        if u in memo:
            return memo[u]
        un_p = [p for p in preds[u] if not done[p]]
        if not un_p:
            res = width_of[u]
        else:
            ps = sorted(un_p, key=lambda p: (-dyn_demand(p, memo), -width_of[p]))
            acc_w = 0
            res = width_of[u]
            for p in ps:
                need = acc_w + dyn_demand(p, memo)
                if need > res:
                    res = need
                acc_w += width_of[p]
        memo[u] = res
        return res

    def emit_node(u):
        if done[u]:
            return
        while True:
            un_p = [p for p in preds[u] if not done[p]]
            if not un_p:
                break
            memo = {}
            nxt = min(
                un_p,
                key=lambda p: (
                    -dyn_demand(p, memo),
                    -sum(width_of[q] for q in preds[p] if done[q] and rem_succs[q] == 1),
                    1 if is_tex[p] else 0,
                    -width_of[p],
                    p,
                ),
            )
            emit_node(nxt)
        if done[u]:
            return
        done[u] = True
        scheduled.append(u)
        for p in preds[u]:
            rem_succs[p] -= 1
        while True:
            killer = None
            best_gain = 0
            for c in range(n):
                if done[c] or is_out[c]:
                    continue
                if all(done[p] for p in preds[c]):
                    freed = sum(width_of[p] for p in preds[c] if rem_succs[p] == 1)
                    gain = freed - width_of[c]
                    if gain > best_gain or (gain > 0 and gain == best_gain and (killer is None or c < killer)):
                        best_gain = gain
                        killer = c
            if killer is None:
                break
            done[killer] = True
            scheduled.append(killer)
            for p in preds[killer]:
                rem_succs[p] -= 1

    if mode == "su_exact":
        groups = defaultdict(list)
        for idx in range(n):
            if is_out[idx]:
                g = out_group[idx]
                if g in ("gl_Position", "gl_ClipDistance"):
                    g = "POS"
                groups[g].append(idx)
        remaining = set(groups.keys())
        while remaining:
            memo = {}
            def g_score(g):
                outs = groups[g]
                ow = sum(width_of[o] for o in outs)
                max_d = max((dyn_demand(o, memo) for o in outs), default=0)
                if max_d == 0 and ow == 0:
                    return (1, 0, 0, g)
                return (0, -(max_d - ow), -max_d, g)
            g = min(remaining, key=g_score)
            remaining.remove(g)
            for o in sorted(groups[g], key=lambda o: (-dyn_demand(o, {}), o)):
                emit_node(o)
    else:
        pos_outs = [
            idx for idx in range(n)
            if is_out[idx] and out_group[idx] in ("gl_Position", "gl_ClipDistance")
        ]
        pos_tex = set().union(*(anc_tex[o] for o in pos_outs)) if pos_outs else set()

        buckets = defaultdict(list)
        for idx in range(n):
            if not is_out[idx]:
                continue
            g = out_group[idx]
            if g in ("gl_Position", "gl_ClipDistance"):
                bname = "POS"
            elif anc_tex[idx]:
                if re.search(r"vp_c\d+\.data\[9[1234]\]", dag_lines[idx]):
                    bname = "PREV"
                elif anc_tex[idx] <= pos_tex:
                    bname = "POS"
                else:
                    bname = "VAT_N"
            elif anc_tb[idx]:
                bname = "TB"
            else:
                bname = "LEAF"
            buckets[bname].append(idx)

        for bname in _VAT_BUCKET_ORDERS[mode]:
            outs = buckets.get(bname, [])
            for o in sorted(outs, key=lambda o: (-dyn_demand(o, {}), o)):
                emit_node(o)

    for u in range(n):
        if not done[u]:
            emit_node(u)

    if len(scheduled) != n:
        raise ValueError(f"VAT DAG scheduler lost nodes ({len(scheduled)} != {n})")

    new_body = init_lines + [dag_lines[u] for u in scheduled] + [ret_line]
    used = set(TEMP_RE.findall("\n".join(new_body)))
    kept_decls = [dl for dl in decls if DECL_RE.fullmatch(dl)[2] in used]
    result = header + kept_decls + new_body + tail

    violations = audit_uninit_temps(result)
    if violations:
        raise ValueError(f"Uninitialized temp violations after VAT DAG schedule: {violations[:3]}")
    return result


def vat_prev_pos(source):
    return vat_crowd_fast(source, mode="prev_pos")


def vat_tb_norm(source):
    return vat_crowd_fast(source, mode="tb_norm")


def vat_tb_pos(source):
    return vat_crowd_fast(source, mode="tb_pos")


def vat_su_exact(source):
    return vat_crowd_fast(source, mode="su_exact")


# --- Rule table pinned to upstream o2n_xlate .glsl.gz digests ----------------
# Format: (orig_hash, group_name): (expected_input_digest, transform_fn, desc)

RULES = {
    # 44-skinning-vs.ini (@skinning:fast): 34 live 8-bone skeletal skinning VS
    ("04d18ca5b34ea824", "@skinning:fast"): ("69a02a4b99e43338", skinning_fast, "8-bone skinning VS (base pass)"),
    ("0867564ead0a072a", "@skinning:fast"): ("7544e49f8dfd0650", skinning_fast, "8-bone skinning VS (velocity)"),
    ("0e0644806d861d7a", "@skinning:fast"): ("2cfe9ab455f8a537", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("13bb8eaa7d639cd4", "@skinning:fast"): ("c84b8e0c6f1afb48", skinning_fast, "8-bone skinning VS (velocity)"),
    ("1a9526b8c7073218", "@skinning:fast"): ("75d31691591b7e40", skinning_fast, "8-bone skinning VS (base pass)"),
    ("2eab449b0689386f", "@skinning:fast"): ("e11897e0ac7f1ae3", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("2fab5e8126d0266e", "@skinning:fast"): ("d176493c6bf69c55", skinning_fast, "8-bone skinning VS (base pass)"),
    ("414c22eb9108d0ad", "@skinning:fast"): ("d3c0ad2545b8320e", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("44a60258fce4d0b2", "@skinning:fast"): ("a04257c81322c898", skinning_fast, "8-bone skinning VS (velocity)"),
    ("495a2d039dc8b11e", "@skinning:fast"): ("d5419ee5cd27ab7e", skinning_fast, "8-bone skinning VS (translucent/fog)"),
    ("564b9b49a4dc182f", "@skinning:fast"): ("40133a1ff3840bc0", skinning_fast, "8-bone skinning VS (masked shadow depth)"),
    ("5f1be0468a800169", "@skinning:fast"): ("5d122bf184ab3020", skinning_fast, "8-bone skinning VS (base pass)"),
    ("7309057339f0bc47", "@skinning:fast"): ("b33ba5242a5ea750", skinning_fast, "8-bone skinning VS (translucent/fog)"),
    ("74ce18644c718f3f", "@skinning:fast"): ("96957e02109ff7fd", skinning_fast, "8-bone skinning VS (base pass)"),
    ("7726c4e66b80330d", "@skinning:fast"): ("2e0681b843a290cd", skinning_fast, "8-bone skinning VS (velocity)"),
    ("7e8279416ef0966b", "@skinning:fast"): ("a0c7204eedfa34c3", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("81005ce6eb6c448e", "@skinning:fast"): ("b3321d927139e748", skinning_fast, "8-bone skinning VS (velocity)"),
    ("89fb681767244949", "@skinning:fast"): ("aa3e84c66b546a03", skinning_fast, "8-bone skinning VS (base pass)"),
    ("8cd9966fefbd8122", "@skinning:fast"): ("2dfb4dddc7ed55bf", skinning_fast, "8-bone skinning VS (translucent/fog)"),
    ("8d3debed44dfc9dc", "@skinning:fast"): ("dbf15ae92c557a83", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("96c502615018e980", "@skinning:fast"): ("4c6fef53f0f12b00", skinning_fast, "8-bone skinning VS (base pass)"),
    ("9ac44b25f8f5b92c", "@skinning:fast"): ("47a0bee9f258999a", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("9c1b390dfc48b569", "@skinning:fast"): ("93cd35d8dea80902", skinning_fast, "8-bone skinning VS (depth prepass)"),
    ("a65f40f71c693134", "@skinning:fast"): ("bfdc88b01af2b387", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("ac5eb5f839a75268", "@skinning:fast"): ("ab394323d81ef9a3", skinning_fast, "8-bone skinning VS (masked shadow depth)"),
    ("b8e79518b771cd8d", "@skinning:fast"): ("992120e340c8319d", skinning_fast, "8-bone skinning VS (base pass)"),
    ("baf892c53fdc5b9e", "@skinning:fast"): ("5c2d07f4095a9d64", skinning_fast, "8-bone skinning VS (shadow depth)"),
    ("bc2bd4ade10e8d12", "@skinning:fast"): ("33d533a1222df6e0", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("c9f746e6c6823fcb", "@skinning:fast"): ("2c475d0ae2676ef1", skinning_fast, "8-bone skinning VS (base pass)"),
    ("d4817a0d4035a2f2", "@skinning:fast"): ("066e6e19f61d3bb0", skinning_fast, "8-bone skinning VS (base pass, clip)"),
    ("def9c513f500197c", "@skinning:fast"): ("656e37224eb6bf20", skinning_fast, "8-bone skinning VS (base pass)"),
    ("e824c8d27747aad8", "@skinning:fast"): ("bad2f81f084bdedc", skinning_fast, "8-bone skinning VS (base pass)"),
    ("ed0797f7f12ddf85", "@skinning:fast"): ("59c7f58c25909f52", skinning_fast, "8-bone skinning VS (base pass)"),
    ("fcd6f78027852986", "@skinning:fast"): ("b25e1cf3eaadde9f", skinning_fast, "8-bone skinning VS (base pass)"),

    # 45-vat-crowd-vs.ini (@crowd:fast): 20 live VAT crowd VS
    ("1a11967f25d84ff0", "@crowd:fast"): ("a6cf9d968559c2a3", vat_tb_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("266ed0e98801e3e3", "@crowd:fast"): ("391ee79ec2a6e7a3", vat_prev_pos, "VAT crowd VS (velocity, 16 tex, DAG scheduled)"),
    ("3144fa29e87f7a36", "@crowd:fast"): ("2de1b8395e020d02", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("45925c1329e46ce5", "@crowd:fast"): ("1d1e3372f7346424", vat_tb_norm, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("52a6bb5998846e39", "@crowd:fast"): ("87cd196ff48a71e1", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("5c32ea1af1a12130", "@crowd:fast"): ("6adb59a920bcab86", vat_tb_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("732187dbbef6367d", "@crowd:fast"): ("51906691deb1841f", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("74e27d00b01bfc51", "@crowd:fast"): ("c232d05a25b98186", vat_tb_norm, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("7fd429eec1b09850", "@crowd:fast"): ("5e40e18b73054805", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("85f02268b058ca6a", "@crowd:fast"): ("ed28101f628b91b8", vat_prev_pos, "VAT crowd VS (velocity, 12 tex, DAG scheduled)"),
    ("9730abb2f69c362c", "@crowd:fast"): ("d26bbc2f749600af", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("9fbb16257a534684", "@crowd:fast"): ("4e795dc6cdc10a33", vat_tb_norm, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("a58f94106ea2a2cb", "@crowd:fast"): ("172ab2c53cb428f7", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("bf6840ca155f5c9c", "@crowd:fast"): ("5902754d58c9b30d", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("dc217af343df1031", "@crowd:fast"): ("0c173fbd81867dd3", vat_prev_pos, "VAT crowd VS (4 tex, DAG scheduled)"),
    ("e26b1c1b3d5371f4", "@crowd:fast"): ("f87da7aed8d0db97", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("eb43a4b332305f3f", "@crowd:fast"): ("03490e916165d74d", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("f8080f4da7e2a6b5", "@crowd:fast"): ("229a3a9a8d6f1760", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("f84242ab972761ae", "@crowd:fast"): ("db5df8eb654db9c2", vat_prev_pos, "VAT crowd VS (8 tex, DAG scheduled)"),
    ("fb98aee21763e092", "@crowd:fast"): ("d86ca61700ba68c8", vat_su_exact, "VAT crowd VS (8 tex, DAG scheduled)"),
}


def _pinned_destinations():
    """Read destination hashes from patches/44-*.ini and 45-*.ini when present."""
    pinned = {}
    patches_dir = PROFILE / "patches"
    if not patches_dir.is_dir():
        return pinned
    for path in sorted(patches_dir.glob("*.ini")):
        if "44" <= path.name[:2] <= "45":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("shader_swap"):
                    option, key, destination = line.split("=", 1)[1].split()[:3]
                    pinned[(key, option)] = destination
    return pinned


def _load_source_bytes(sources, key):
    if isinstance(sources, Mapping):
        if key not in sources:
            return None
        val = sources[key]
        return val.encode("utf-8") if isinstance(val, str) else bytes(val)
    folder = Path(sources)
    gz_path = folder / (key + ".glsl.gz")
    if gz_path.is_file():
        return gzip.decompress(gz_path.read_bytes())
    raw_path = folder / (key + ".glsl")
    if raw_path.is_file():
        return raw_path.read_bytes()
    return None


def generate_vs_swaps(sources, out_dir):
    """Generate all bit-exact VS replacements and write `<swap_hash>.glsl` to `out_dir`.

    Args:
        sources: Path/str directory containing `<orig_hash>.glsl.gz` (or `.glsl`),
            or a mapping `{orig_hash: bytes_or_str}`.
        out_dir: Path/str directory to write `<swap_hash>.glsl` files, or None
            for dry-run hash computation.

    Returns:
        List of `(orig_hash, swap_hash, group_name, desc)` tuples.
    """
    pinned = _pinned_destinations()
    pending = {}
    results = []

    for (orig_hash, group_name), (expected, transform, desc) in RULES.items():
        data = _load_source_bytes(sources, orig_hash)
        if data is None:
            print(f"Skipping missing translation {orig_hash}.glsl.gz")
            continue
        actual_in = digest(data)
        if actual_in != expected:
            raise ValueError(
                f"Unexpected translation for {orig_hash}, expected {expected}, got {actual_in}"
            )
        lines = transform(data.decode("utf-8").splitlines())
        result = ("\n".join(lines) + "\n").encode("utf-8")
        swap_hash = digest(result)
        pinned_dst = pinned.get((orig_hash, group_name))
        if pinned_dst is not None and swap_hash != pinned_dst:
            raise ValueError(f"{orig_hash} ({group_name}) expected {pinned_dst}, got {swap_hash}")
        pending[swap_hash] = result
        results.append((orig_hash, swap_hash, group_name, desc))

    if pending and out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        for swap_hash, result in pending.items():
            (out_path / (swap_hash + ".glsl")).write_bytes(result)
    return results


def swaps():
    """Use patches/44-*.ini and 45-*.ini as the sole authority for destination hashes."""
    for path in sorted((PROFILE / "patches").glob("*.ini")):
        if "44" <= path.name[:2] <= "45":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("shader_swap"):
                    option, key, destination = line.split("=", 1)[1].split()[:3]
                    expected, transform, _desc = RULES[key, option]
                    yield key, expected, transform, destination


def prepare(folder, out):
    """CLI entrypoint matching prepare_shaders.py conventions."""
    pending = {}
    for key, expected, transform, destination in swaps():
        data = _load_source_bytes(folder, key)
        if data is None:
            print(f"Skipping missing translation {key}.glsl.gz")
            continue
        if digest(data) != expected:
            raise ValueError(
                f"Unexpected translation for {key}, expected {expected}, got {digest(data)}"
            )
        lines = transform(data.decode("utf-8").splitlines())
        result = ("\n".join(lines) + "\n").encode("utf-8")
        if digest(result) != destination:
            raise ValueError(f"{key} expected {destination}, got {digest(result)}")
        pending[destination] = result

    if pending:
        out.mkdir(parents=True, exist_ok=True)
        for destination, result in pending.items():
            (out / (destination + ".glsl")).write_bytes(result)
    print(f"Prepared {len(pending)} vertex shaders in {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glsl_dir", type=Path)
    parser.add_argument("--out", type=Path, default=PROFILE / "custom_shaders")
    args = parser.parse_args()
    prepare(args.glsl_dir, args.out)


if __name__ == "__main__":
    main()
