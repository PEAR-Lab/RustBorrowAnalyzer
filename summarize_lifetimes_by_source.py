#!/usr/bin/env python3
import argparse
import os, re, glob, csv, json
from collections import defaultdict, deque

FACTS_ROOT_DEFAULT = "nll-facts"
MIR_DIR_DEFAULT    = "mir_dump"

# -------- MIR parsing: build (1) point->(file,line) and (2) fn->_N->varname --------

# ---- MIR parsing: build (1) point->file:line and (2) fn->_N->srcvar ----
MIR_HEADER = re.compile(r'^\s*//\s*MIR for\s+`([^`]+)`')  # e.g. // MIR for `main::promoted[0]` ...
FN_HEADER  = re.compile(r'^\s*fn\s+([A-Za-z0-9_]+)')      # keep this too (some dumps still use it)
RE_BB      = re.compile(r'^\s*bb(?P<bb>\d+):\s*{')
RE_SPAN    = re.compile(r'at\s+(.+?):\s*(\d+):\s*(\d+)')
RE_DEBUG   = re.compile(r'^\s*debug\s+([A-Za-z_][A-Za-z0-9_]*)\s*=>\s*_([0-9]+)')
RE_CALL    = re.compile(r'=\s*([^\s(]+)\s*\((.*?)\)\s*->')
RE_ASSIGN  = re.compile(r'^\s*_([0-9]+)\s*=\s*(.*?);')
RE_POINT   = re.compile(r'^(?:Start|Mid)\(')
RE_LOAN_ID = re.compile(r'^bw\d+$')
RE_PATH_ID = re.compile(r'^mp\d+$')
RE_LOCAL_ID = re.compile(r'^_[0-9]+$')

def mir_file_list(mir_dir):
    # Prefer NLL (BorrowCheck) dumps — these align with facts
    nll = glob.glob(os.path.join(mir_dir, "**", "*.nll.*.mir"), recursive=True)
    if nll:
        return nll
    # Fallback: explicit BorrowCheck files in some nightlies
    bc = [p for p in glob.glob(os.path.join(mir_dir, "**", "*.mir"), recursive=True)
          if re.search(r'\bBorrowCheck\b', p)]
    if bc:
        return bc
    # Last resort: everything (noisy; may renumber bbs)
    return glob.glob(os.path.join(mir_dir, "**", "*.mir"), recursive=True)

def _fn_from_symbol(sym: str) -> str:
    # sym examples: 'main', 'foo', 'crate::mod::bar::promoted[1]'
    tail = sym.split("::")[-1]
    tail = re.sub(r'::?promoted$begin:math:display$\\d+$end:math:display$$', '', tail)
    return tail or sym


def parse_mir_dir(mir_dir, target_functions=None):
    """
    Returns:
      point_map   : { 'Mid(bb0[2])': {'file':'src/main.rs','line':7,'col':9}, ... }
      debug_names : { 'foo': {'_1':'x', ...}, 'main': {'_1':'a', ...} }
    """
    point_map = defaultdict(dict)
    debug_names = defaultdict(dict)
    debug_spans = defaultdict(dict)
    call_sites = defaultdict(list)
    alias_parent = defaultdict(dict)

    mir_files = mir_file_list(mir_dir)
    if not mir_files:
        print(f"[warn] no .mir files under {mir_dir}")
        return {}, {}, {}, {}, {}

    # Quick filter: if we have target functions, only process files that contain them
    # Also build a mapping from extracted names to original names
    fn_name_map = {}
    if target_functions:
        filtered_files = []
        for mf in mir_files:
            try:
                with open(mf, "r", encoding="utf-8", errors="ignore") as f:
                    # Read first ~100 lines looking for function headers
                    for i, line in enumerate(f):
                        if i > 100:
                            break
                        mhdr = MIR_HEADER.match(line)
                        if mhdr:
                            fn = _fn_from_symbol(mhdr.group(1))
                            # Check both the extracted name and target names
                            match_found = False
                            for target_fn in target_functions:
                                if fn == target_fn or fn == target_fn.split('-')[-1]:
                                    filtered_files.append(mf)
                                    # Map extracted name to target name for later
                                    fn_name_map[fn] = target_fn
                                    match_found = True
                                    break
                            if match_found:
                                break
                        mfn = FN_HEADER.match(line)
                        if mfn and mfn.group(1) in target_functions:
                            filtered_files.append(mf)
                            break
            except OSError:
                continue
        mir_files = filtered_files
        if not mir_files:
            print(f"[warn] no .mir files found for functions: {target_functions}")
            return {}, {}, {}, {}, {}

    for mf in mir_files:
        with open(mf, "r", encoding="utf-8", errors="ignore") as f:
            cur_fn = None
            bb = None
            idx = 0
            skip_fn = False
            for line in f:
                code = line.split("//", 1)[0].rstrip()

                # New-style header
                mhdr = MIR_HEADER.match(line)
                if mhdr:
                    extracted_fn = _fn_from_symbol(mhdr.group(1))
                    # Use the mapped name if available, otherwise use extracted
                    cur_fn = fn_name_map.get(extracted_fn, extracted_fn)
                    skip_fn = target_functions is not None and cur_fn not in target_functions and extracted_fn not in target_functions
                    bb = None
                    idx = 0
                    if skip_fn:
                        continue
                    continue

                # Old-style header (keep as fallback)
                mfn = FN_HEADER.match(line)
                if mfn:
                    cur_fn = mfn.group(1)
                    skip_fn = target_functions is not None and cur_fn not in target_functions
                    bb = None
                    idx = 0
                    if skip_fn:
                        continue
                    continue

                if cur_fn is None:
                    # not inside a fn yet
                    continue
                if skip_fn:
                    continue

                # collect debug name mappings eagerly
                mdbg = RE_DEBUG.match(line)
                if mdbg:
                    srcname, n = mdbg.group(1), mdbg.group(2)
                    local_id = f"_{n}"
                    debug_names[cur_fn][local_id] = srcname
                    mdbg_span = RE_SPAN.search(line)
                    if mdbg_span:
                        debug_spans[cur_fn][local_id] = {
                            "file": mdbg_span.group(1),
                            "line": int(mdbg_span.group(2)),
                            "col": int(mdbg_span.group(3)),
                        }
                    # fall through; debug lines can also have spans

                if code and cur_fn:
                    assign = RE_ASSIGN.match(code)
                    if assign:
                        dest = f"_{assign.group(1)}"
                        rhs = assign.group(2)
                        if '&' in rhs:
                            locals_rhs = re.findall(r'_(\d+)', rhs)
                            if locals_rhs:
                                alias_parent[cur_fn][dest] = f"_{locals_rhs[-1]}"

                # basic block enter/exit
                mbb = RE_BB.match(line)
                if mbb:
                    bb = int(mbb.group("bb"))
                    idx = 0
                    continue
                if bb is not None and line.strip().startswith('}'):
                    bb = None
                    continue

                # Any line with a span advances the statement index.
                mspan = RE_SPAN.search(line)
                if bb is not None and mspan:
                    file_ = mspan.group(1)
                    line_no = int(mspan.group(2))
                    col = int(mspan.group(3))
                    stmt = code.strip()

                    key_mid   = f"Mid(bb{bb}[{idx}])"
                    key_start = f"Start(bb{bb}[{idx}])"
                    point_map[cur_fn][key_mid]   = {"file": file_, "line": line_no, "col": col, "stmt": stmt}
                    point_map[cur_fn][key_start] = {"file": file_, "line": line_no, "col": col, "stmt": stmt}

                    if code:
                        call_match = RE_CALL.search(code)
                        if call_match:
                            callee_token = call_match.group(1)
                            args_raw = call_match.group(2)
                            args_locals = [f"_{n}" for n in re.findall(r'_(\d+)', args_raw)]

                            callee_norm = callee_token.split("::<", 1)[0]
                            callee_norm = _fn_from_symbol(callee_norm)

                            loc_str = f"{file_}:{line_no}:{col}"

                            call_sites[cur_fn].append(
                                {
                                    "point": key_mid,
                                    "callee": callee_norm,
                                    "raw_callee": callee_token,
                                    "args": args_locals,
                                    "location": loc_str,
                                }
                            )

                    idx += 1

    def compress_aliases(mapping):
        out = {}
        for local in mapping:
            seen = set()
            cur = local
            chain = []
            while cur in mapping and cur not in seen:
                seen.add(cur)
                chain.append(cur)
                cur = mapping[cur]
            root = cur
            for item in chain:
                out[item] = root
        return out

    alias_map = {fn: compress_aliases(parents) for fn, parents in alias_parent.items()}

    flat_point_map = {fn: dict(points) for fn, points in point_map.items()}

    total_points = sum(len(v) for v in flat_point_map.values())
    print(f"[info] MIR points mapped: {total_points} ; functions with debug names: {len(debug_names)}")
    return flat_point_map, dict(debug_names), dict(debug_spans), dict(call_sites), alias_map

# -------- Facts helpers --------

def _dequote(cell: str) -> str:
    if len(cell) >= 2 and cell[0] == cell[-1] and cell[0] in ('"', "'"):
        return cell[1:-1]
    return cell

def read_tab(path):
    if not os.path.exists(path): return []
    out=[]
    with open(path) as f:
        for ln in f:
            ln=ln.strip()
            if ln:
                parts = [_dequote(part) for part in ln.split('\t')]
                out.append(tuple(parts))
    return out

def topo_points(func_dir):
    # Order points using CFG topological order (fall back to lexicographic)
    edges = read_tab(os.path.join(func_dir, "cfg_edge.facts"))
    g=defaultdict(set); indeg=defaultdict(int); nodes=set()
    for e in edges:
        if len(e)>=2:
            a,b=e[0],e[1]
            if b not in g[a]:
                g[a].add(b); indeg[b]+=1
            nodes.update([a,b])

    # Also include points we see in event files
    for fname in ["var_defined_at.facts","var_used_at.facts","var_dropped_at.facts",
                  "path_moved_at_base.facts","path_accessed_at_base.facts",
                  "loan_issued_at.facts","loan_killed_at.facts","loan_invalidated_at.facts"]:
        for r in read_tab(os.path.join(func_dir, fname)):
            if r: nodes.add(r[-1])

    q = deque(sorted([n for n in nodes if indeg[n]==0]))
    order=[]
    while q:
        u=q.popleft(); order.append(u)
        for v in sorted(g[u]):
            indeg[v]-=1
            if indeg[v]==0: q.append(v)
    leftover=[n for n in nodes if n not in order]
    order += sorted(leftover)
    return {p:i for i,p in enumerate(order)}

def build_path_maps(func_dir):
    # path -> var  (MIR local id like _1, _2, etc.)
    piv = read_tab(os.path.join(func_dir, "path_is_var.facts"))
    path_to_var = {p:v for p,v in piv}
    # child_path: allow attributing subpaths (*x, x.f) to the base var
    parent_of = {ch:par for ch,par in read_tab(os.path.join(func_dir,"child_path.facts"))}
    def root_of(p):
        while p in parent_of: p = parent_of[p]
        return p
    return path_to_var, root_of

def parse_loan_rows(rows):
    out=[]
    for r in rows:
        loan=None
        path=None
        point=None
        for item in r:
            if loan is None and RE_LOAN_ID.match(item):
                loan=item
                continue
            if point is None and RE_POINT.match(item):
                point=item
                continue
            if path is None and (RE_PATH_ID.match(item) or RE_LOCAL_ID.match(item)):
                path=item
                continue
        if loan is None and r:
            # fall back to any entry that looks like a loan, else the first column
            for item in r:
                if RE_LOAN_ID.match(item):
                    loan=item
                    break
            else:
                loan=r[0]
        if point is None and r:
            for item in reversed(r):
                if RE_POINT.match(item):
                    point=item
                    break
            else:
                point=r[-1]
        out.append((loan, path, point))
    return out

def discover_functions_for_vars(mir_dir, var_names):
    if not var_names:
        return set()
    pattern = re.compile(
        r'^\s*debug\s+(%s)\s*=>\s*_' % "|".join(re.escape(v) for v in sorted(var_names))
    )
    matches = set()
    mir_files = mir_file_list(mir_dir)
    for mf in mir_files:
        try:
            with open(mf, "r", encoding="utf-8", errors="ignore") as f:
                cur_fn = None
                for line in f:
                    if cur_fn is None:
                        mhdr = MIR_HEADER.match(line)
                        if mhdr:
                            cur_fn = _fn_from_symbol(mhdr.group(1))
                            continue
                        mfn = FN_HEADER.match(line)
                        if mfn:
                            cur_fn = mfn.group(1)
                            continue
                    if cur_fn is None:
                        continue
                    if pattern.match(line):
                        matches.add(cur_fn)
                        break
        except OSError:
            continue
    return matches

# -------- Core summarization --------

def summarize(
    facts_root=FACTS_ROOT_DEFAULT,
    mir_dir=MIR_DIR_DEFAULT,
    csv_out=True,
    only_functions=None,
    only_vars=None,
):
    only_functions_set = set(only_functions) if only_functions else None
    only_vars_set = set(only_vars) if only_vars else None

    # detect layout (flat vs per-function)
    have_flat = os.path.exists(os.path.join(facts_root, "cfg_edge.facts"))
    func_dirs = []
    if have_flat:
        func_dirs = [(facts_root, "(function)")]
    else:
        for d in sorted(glob.glob(os.path.join(facts_root, "*/"))):
            if os.path.exists(os.path.join(d, "cfg_edge.facts")):
                fn = os.path.basename(os.path.dirname(d))
                func_dirs.append((d, fn))

    if only_functions_set:
        func_dirs = [pair for pair in func_dirs if pair[1] in only_functions_set]
        if not func_dirs:
            print(f"[warn] No function directories found for: {', '.join(sorted(only_functions_set))}")
            print(f"[info] Available functions: {', '.join(sorted([fn for _, fn in [(d, os.path.basename(os.path.dirname(d))) for d in glob.glob(os.path.join(facts_root, '*/')) if os.path.exists(os.path.join(d, 'cfg_edge.facts'))]]))}")

    # If no explicit function filter but vars provided, try to narrow functions via MIR debug names.
    # OPTIMIZATION: Skip this expensive scan if we already filtered by function
    if only_vars_set and not only_functions_set:
        candidate_fns = discover_functions_for_vars(mir_dir, only_vars_set)
        if candidate_fns:
            func_dirs = [pair for pair in func_dirs if pair[1] in candidate_fns]
        else:
            print(f"No functions in {mir_dir} mention variables: {', '.join(sorted(only_vars_set))}")
            return

    if not func_dirs:
        print(f"No facts found under {facts_root}")
        return

    target_functions = {fn for _, fn in func_dirs}
    point_map, debug_names, debug_spans, call_sites, alias_map = parse_mir_dir(
        mir_dir, target_functions=target_functions if target_functions else None
    )

    def alias_root(fn, local):
        mapping = alias_map.get(fn, {})
        seen = set()
        cur = local
        while cur in mapping and cur not in seen:
            seen.add(cur)
            cur = mapping[cur]
        return cur

    outgoing_calls = defaultdict(list)  # (fn, local) -> [events]
    incoming_calls = defaultdict(list)  # (callee, param_idx) -> [events]

    for caller_fn, sites in call_sites.items():
        for site in sites:
            callee = site["callee"]
            if not callee:
                continue
            args = site["args"]
            point = site["point"]
            loc_str = site.get("location")
            for idx, arg in enumerate(args):
                base = alias_root(caller_fn, arg)
                outgoing_calls[(caller_fn, base)].append(
                    {
                        "callee": callee,
                        "param_index": idx,
                        "call_point": point,
                        "arg_local": arg,
                        "location": loc_str,
                    }
                )
                incoming_calls[(callee, idx)].append(
                    {
                        "caller_fn": caller_fn,
                        "caller_var": base,
                        "call_point": point,
                        "location": loc_str,
                    }
                )

    for func_dir, fn in func_dirs:
        order = topo_points(func_dir)
        path_to_var, root_of = build_path_maps(func_dir)
        fn_points = point_map.get(fn, {})

        def v_from_path(path):
            if path is None:
                return None
            base = root_of(path)
            return path_to_var.get(base, base or path)

        # Collect events
        dropped = defaultdict(list)
        defined = defaultdict(list)
        for p, pt in read_tab(os.path.join(func_dir, "var_defined_at.facts")):
            v = v_from_path(p)
            if not v:
                continue
            stmt = fn_points.get(pt, {}).get("stmt", "")
            if stmt and "StorageDead" in stmt:
                dropped[v].append(pt)
            else:
                defined[v].append(pt)

        used = defaultdict(list)
        for p, pt in read_tab(os.path.join(func_dir, "var_used_at.facts")):
            used[v_from_path(p)].append(pt)

        for p, pt in read_tab(os.path.join(func_dir, "var_dropped_at.facts")):
            dropped[v_from_path(p)].append(pt)

        moved = defaultdict(list)
        for p, pt in read_tab(os.path.join(func_dir, "path_moved_at_base.facts")):
            moved[v_from_path(p)].append(pt)

        access_paths = defaultdict(list)
        for p, pt in read_tab(os.path.join(func_dir, "path_accessed_at_base.facts")):
            access_paths[pt].append(p)

        issued_rows = parse_loan_rows(read_tab(os.path.join(func_dir, "loan_issued_at.facts")))
        killed_rows = parse_loan_rows(read_tab(os.path.join(func_dir, "loan_killed_at.facts")))
        invalid_rows = parse_loan_rows(read_tab(os.path.join(func_dir, "loan_invalidated_at.facts")))

        loan_info = defaultdict(lambda: {"paths": set(), "start": None, "events": []})
        for loan, path, pt in issued_rows:
            if not loan:
                continue
            info = loan_info[loan]
            if pt and info["start"] is None:
                info["start"] = pt
            if path:
                info["paths"].add(path)
        for loan, path, pt in killed_rows:
            if not loan:
                continue
            info = loan_info[loan]
            if path:
                info["paths"].add(path)
            if pt:
                info["events"].append(("killed", pt))
        for loan, path, pt in invalid_rows:
            if not loan:
                continue
            info = loan_info[loan]
            if path:
                info["paths"].add(path)
            if pt:
                info["events"].append(("invalidated", pt))

        # Attribute loans to vars when possible
        loans_for_var = defaultdict(list)
        for loan, info in loan_info.items():
            start_pt = info["start"]
            start_ord = order.get(start_pt, -1) if start_pt else -1
            usable_events = []
            for kind, pt in info["events"]:
                if not pt:
                    continue
                ord_val = order.get(pt, 10**9)
                if start_ord != -1 and ord_val < start_ord:
                    continue
                usable_events.append((kind, pt))
            if not usable_events and info["events"]:
                usable_events = [e for e in info["events"] if e[1]]
            ordered_ends = sorted(usable_events, key=lambda e: order.get(e[1], 10**9))
            end_pt = ordered_ends[0][1] if ordered_ends else None
            end_kind = ordered_ends[0][0] if ordered_ends else None

            candidate_paths = set(info["paths"])
            if not candidate_paths and start_pt in access_paths:
                candidate_paths.update(access_paths[start_pt])

            var_candidate = None
            for cand in candidate_paths:
                v_candidate = v_from_path(cand)
                if v_candidate:
                    var_candidate = v_candidate
                    break

            loans_for_var[var_candidate].append(
                {
                    "loan": loan,
                    "start": start_pt,
                    "end": end_pt,
                    "end_kind": end_kind,
                    "events": ordered_ends,
                }
            )

        # ---- Source-name and point pretty-printers (per-function) ----
        localname = debug_names.get(fn, {})  # {'_1': 'x', ...} for this function
        debug_span_map = debug_spans.get(fn, {})

        def pretty_var(v):
            if not v:
                return None
            # Map compiler local like "_1" to source var if possible
            return localname.get(v, v)

        def pretty_point(pt):
            m = fn_points.get(pt)
            if not m:
                return pt
            return f"{m['file']}:{m['line']}:{m['col']}"

        # Gather all variables we can talk about (ignore Nones)
        all_vars = (
            set(k for k in defined if k)
            | set(k for k in used if k)
            | set(k for k in dropped if k)
            | set(k for k in moved if k)
            | set(k for k in loans_for_var if k)
        )

        # Sort with source-named vars first, temps later
        def sort_key(varname):
            pv = pretty_var(varname)
            is_temp = (pv == varname and isinstance(pv, str) and pv.startswith("_"))
            return (is_temp, str(pv))

        all_vars = sorted(all_vars, key=sort_key)

        # Emit table
        print(f"\n=== Function: {fn} ===")
        headers = ["var", "created_at", "moved_at", "borrowed_spans", "dead_at"]
        print(" | ".join(headers))
        print("-|-|-|-|-")

        rows = []
        for v in all_vars:
            # Hide compiler temps that were NOT mapped to a source name
            pv = pretty_var(v)
            if pv == v and isinstance(pv, str) and pv.startswith("_"):
                continue
            if only_vars_set and pv not in only_vars_set:
                continue

            param_info = debug_span_map.get(v)
            param_loc = None
            if param_info:
                param_loc = f"{param_info['file']}:{param_info['line']}:{param_info['col']}"

            created = sorted(defined[v], key=lambda p: order.get(p, 10**9))
            moves   = sorted(moved[v],   key=lambda p: order.get(p, 10**9))
            drops   = sorted(dropped[v], key=lambda p: order.get(p, 10**9))
            loans   = sorted(loans_for_var.get(v, []), key=lambda d: order.get(d["start"], 10**9))

            created_s = pretty_point(created[0]) if created else ""
            if not created_s and param_loc:
                created_s = param_loc
            moved_s   = ",".join(pretty_point(p) for p in moves) if moves else ""
            dead_s    = pretty_point(drops[0]) if drops else ""

            loan_entries = []
            if loans:
                for idx, loan in enumerate(loans, 1):
                    label = f"borrow#{idx}"
                    loan["_label"] = label
                    start = pretty_point(loan["start"])
                    end = pretty_point(loan["end"]) if loan["end"] else "?"
                    loan_entries.append(f"{label}:{start}..{end}({loan['end_kind'] or 'open'})")
            loan_s = ";".join(loan_entries)

            print(f"{pv} | {created_s} | {moved_s} | {loan_s} | {dead_s}")

            rows.append(
                {
                    "function": fn,
                    "var": pv,
                    "created_at": created_s,
                    "moved_at": moved_s,
                    "borrowed_spans": loan_s,
                    "dead_at": dead_s,
                }
            )

            # Detailed history (creation, moves, borrows, drops) in CFG order
            history = []
            seen = set()
            seq_counter = 0

            def add_event(pt, desc, *, loc_override=None, order_override=None):
                nonlocal seq_counter
                if pt is None and loc_override is None:
                    return
                loc = loc_override or pretty_point(pt)
                if not loc:
                    return
                key = (loc, desc)
                if key in seen:
                    return
                seen.add(key)
                history.append(
                    (
                        order_override if order_override is not None else order.get(pt, 10**9),
                        seq_counter,
                        loc,
                        desc,
                    )
                )
                seq_counter += 1

            for pt in created:
                add_event(pt, "created")
            if not created and param_loc:
                add_event(None, "parameter", loc_override=param_loc, order_override=-1)
            for pt in moves:
                add_event(pt, "moved")
            for pt in sorted(used[v], key=lambda p: order.get(p, 10**9)):
                add_event(pt, "used")
            for loan in loans:
                label = loan.get("_label") or f"borrow {loan['loan']}"
                desc = f"{label} start"
                if not loan["end"]:
                    desc += " (open)"
                add_event(loan["start"], desc)
                for kind, pt in loan.get("events", []):
                    add_event(pt, f"{label} {kind}")
            for call in outgoing_calls.get((fn, v), []):
                callee = call["callee"]
                param_idx = call["param_index"]
                param_label = debug_names.get(callee, {}).get(f"_{param_idx+1}", f"_{param_idx+1}")
                add_event(
                    call["call_point"],
                    f"passed to {callee}::{param_label}",
                    loc_override=call.get("location"),
                )
            for pt in drops:
                add_event(pt, "dropped")

            if v.startswith("_") and v[1:].isdigit():
                param_idx = int(v[1:]) - 1
                for call in incoming_calls.get((fn, param_idx), []):
                    caller_fn = call["caller_fn"]
                    caller_var = call["caller_var"]
                    caller_name = debug_names.get(caller_fn, {}).get(caller_var, caller_var)
                    loc = call.get("location") or pretty_point(call["call_point"])
                    add_event(
                        None,
                        f"argument from {caller_fn}::{caller_name}",
                        loc_override=loc,
                        order_override=-1.5,
                    )

            history.sort(key=lambda tpl: (tpl[0], tpl[1]))
            if history:
                print(f"  history for {pv}:")
                for _, _, loc, desc in history:
                    print(f"    {loc}: {desc}")

        # Warn about loans we could not attribute (bw*)
        unattributed = [d for d in loans_for_var.get(None, [])]
        if unattributed:
            print(f"Note: {len(unattributed)} loan(s) couldn't be mapped to a source var (rustc facts lacked path column).")

        # CSV
        if csv_out and rows:
            out_csv = os.path.join(func_dir, f"{fn}_lifetime_by_source.csv")
            with open(out_csv, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            print(f"Wrote {out_csv}")

def _parse_args():
    parser = argparse.ArgumentParser(description="Summarize lifetimes by source location from rustc NLL facts.")
    parser.add_argument("--facts-root", default=FACTS_ROOT_DEFAULT, help="Directory containing NLL facts (default: %(default)s)")
    parser.add_argument("--mir-dir", default=MIR_DIR_DEFAULT, help="Directory containing MIR dumps (default: %(default)s)")
    parser.add_argument("--csv", dest="csv_out", action="store_true", help="Emit per-function CSV files (default)")
    parser.add_argument("--no-csv", dest="csv_out", action="store_false", help="Do not emit CSV output")
    parser.add_argument("--function", action="append", dest="functions", help="Limit output to the given function (can pass multiple)")
    parser.add_argument("--var", action="append", dest="vars", help="Limit output to the given source variable name (can pass multiple)")
    parser.set_defaults(csv_out=True)
    return parser.parse_args()


def main():
    args = _parse_args()
    only_vars = set(args.vars) if args.vars else None
    only_functions = set(args.functions) if args.functions else None
    summarize(
        facts_root=args.facts_root,
        mir_dir=args.mir_dir,
        csv_out=args.csv_out,
        only_functions=only_functions,
        only_vars=only_vars,
    )


if __name__ == "__main__":
    main()
