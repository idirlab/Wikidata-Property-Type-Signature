#!/usr/bin/env python3
"""
select_canonical.py

Picks one canonical (subject class, object class) pair per Wikidata property.

Reads, for each property P:
    data/output_P<N>/pairs_P<N>.json            candidates with jcov, depth_norm
    data/output_P<N>/hierarchy_left_P<N>.json   ancestors_map, subject side
    data/output_P<N>/hierarchy_right_P<N>.json  ancestors_map, object side

Rule:
  1. Dedupe candidates on (subject QID, object QID), keeping the highest jcov.
  2. Keep candidates with jcov >= tau (tau from the pairs file, default 0.5).
  3. alpha-skyline: q dominates p when
        jcov(q) >= alpha * jcov(p),
        q is at or below p on BOTH sides (ancestors_map, never depth),
        and q is strictly below p on one side, or jcov(q) > alpha * jcov(p).
     With --no-skyline this step is skipped and all candidates are scored.
  4. score = 0.5 * jcov/max_jcov + 0.5 * depth_norm/max_depth_norm
     (maxima over all of the property's candidates; higher depth = more
     specific). The top-scoring pair is the canonical signature.

Each run gets its own folder:
    type_system_result/alpha_0.85/   summary.csv, run_config.json, P<N>.json
    type_system_result/no_skyline/   same
After every run, two files comparing all existing runs are rebuilt:
    type_system_result/compare_runs.csv   one row per property, one column per run
    type_system_result/alpha_sweep.csv    one row per property per run

Usage (from the folder holding this script and data/):
    python3 select_canonical.py --alpha 0.85          # our method
    python3 select_canonical.py --alpha 1.0           # one more run
    python3 select_canonical.py --no-skyline
    python3 select_canonical.py --alpha 0.85 -p P19   # quick test
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

# skyline_pairs cells can exceed the default csv field limit (alpha 0 / 1.0): lift it
_lim = sys.maxsize
while True:
    try:
        csv.field_size_limit(_lim)
        break
    except OverflowError:
        _lim //= 10

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
RESULT_DIR = os.path.join(SCRIPT_DIR, "type_system_result")
DEFAULT_TAU = 0.5
W_JCOV, W_DEPTH = 0.5, 0.5
REFERENCE_RUN = "alpha_0.85"

SUMMARY_FIELDS = [
    "pid", "property_label", "status",
    "domain_qid", "domain_label", "range_qid", "range_label",
    "coverage", "depth", "n_candidates", "n_skyline", "skyline_pairs",
]


# ── Loading ──────────────────────────────────────────────────────────────────

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def pid_key(pid):
    return int(pid[1:])


def discover_properties():
    if not os.path.isdir(DATA_DIR):
        return []
    pids = []
    for name in os.listdir(DATA_DIR):
        m = re.match(r"^output_(P\d+)$", name)
        if m and os.path.exists(os.path.join(DATA_DIR, name, f"pairs_{m.group(1)}.json")):
            pids.append(m.group(1))
    return sorted(pids, key=pid_key)


def ancestor_sets(hierarchy):
    return {n: set(a) for n, a in hierarchy.get("ancestors_map", {}).items()}


def dedupe(candidates):
    best = {}
    for c in candidates:
        k = (c["l_qid"], c["r_qid"])
        if k not in best or c["jcov"] > best[k]["jcov"]:
            best[k] = c
    return list(best.values())


# ── Dominance and skyline ────────────────────────────────────────────────────

def sub_or_eq(child, parent, anc):
    return child == parent or parent in anc.get(child, ())


def strict_sub(child, parent, anc):
    return child != parent and parent in anc.get(child, ())


def dominates(q, p, alpha, anc_l, anc_r):
    if q["jcov"] < alpha * p["jcov"]:
        return False
    if not sub_or_eq(q["l_qid"], p["l_qid"], anc_l):
        return False
    if not sub_or_eq(q["r_qid"], p["r_qid"], anc_r):
        return False
    return (strict_sub(q["l_qid"], p["l_qid"], anc_l)
            or strict_sub(q["r_qid"], p["r_qid"], anc_r)
            or q["jcov"] > alpha * p["jcov"])


def skyline(candidates, alpha, anc_l, anc_r):
    """Pairs dominated by no other pair. A pair never dominates itself; if two
    pairs dominate each other (P279 cycle), the one whose QIDs sort first
    survives."""
    by_jcov = sorted(candidates, key=lambda c: -c["jcov"])
    key = lambda c: (c["l_qid"], c["r_qid"])
    sky = []
    for p in candidates:
        pk, threshold, dominated = key(p), alpha * p["jcov"], False
        for q in by_jcov:
            if q["jcov"] < threshold:
                break
            qk = key(q)
            if qk == pk or not dominates(q, p, alpha, anc_l, anc_r):
                continue
            if dominates(p, q, alpha, anc_l, anc_r) and qk > pk:
                continue
            dominated = True
            break
        if not dominated:
            sky.append(p)
    return sky


# ── Scoring ──────────────────────────────────────────────────────────────────

def add_scores(candidates):
    mj = max((c["jcov"] for c in candidates), default=0.0)
    md = max((c["depth_norm"] for c in candidates), default=0.0)
    for c in candidates:
        sj = c["jcov"] / mj if mj > 0 else 0.0
        sd = c["depth_norm"] / md if md > 0 else 0.0
        c["score"] = W_JCOV * sj + W_DEPTH * sd


def rank(pairs):
    return sorted(pairs, key=lambda c: (-c["score"], -c["jcov"], c["l_qid"], c["r_qid"]))


def compact(c):
    return {"domain": f"{c.get('l_label', '')} ({c['l_qid']})",
            "range": f"{c.get('r_label', '')} ({c['r_qid']})",
            "coverage": round(c["jcov"], 4),
            "depth": round(c["depth_norm"], 4)}


# ── One property ─────────────────────────────────────────────────────────────

def run_property(pid, alpha, use_skyline):
    odir = os.path.join(DATA_DIR, f"output_{pid}")
    pairs = load_json(os.path.join(odir, f"pairs_{pid}.json"))
    raw = pairs.get("candidates")
    if raw is None:
        raise ValueError("pairs file has no candidates[] (old schema)")
    label = pairs.get("property_label", "")
    tau = pairs.get("tau") or DEFAULT_TAU

    every = dedupe(raw)
    add_scores(every)
    cands = [c for c in every if c["jcov"] >= tau]
    n_below_tau = len(every) - len(cands)

    if use_skyline:
        anc_l = ancestor_sets(load_json(os.path.join(odir, f"hierarchy_left_{pid}.json")))
        anc_r = ancestor_sets(load_json(os.path.join(odir, f"hierarchy_right_{pid}.json")))
        sky = rank(skyline(cands, alpha, anc_l, anc_r))
        ranked = sky
    else:
        sky, ranked = None, rank(cands)

    w = ranked[0] if ranked else None
    row = {
        "pid": pid, "property_label": label,
        "status": "ok" if w else "no_signature",
        "domain_qid": w["l_qid"] if w else "",
        "domain_label": w.get("l_label", "") if w else "",
        "range_qid": w["r_qid"] if w else "",
        "range_label": w.get("r_label", "") if w else "",
        "coverage": round(w["jcov"], 6) if w else "",
        "depth": round(w["depth_norm"], 6) if w else "",
        "n_candidates": len(cands),
        "n_skyline": len(sky) if sky is not None else "",
        "skyline_pairs": json.dumps([compact(c) for c in sky], ensure_ascii=False)
                         if sky is not None else "",
    }
    detail = {
        "pid": pid, "property_label": label, "tau": tau,
        "n_candidates": len(cands), "n_below_tau_removed": n_below_tau,
        "winner": compact(w) if w else None,
        "skyline": [compact(c) for c in sky] if sky is not None else None,
    }
    return row, detail, n_below_tau


# ── Writing ──────────────────────────────────────────────────────────────────

def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def script_hash():
    with open(os.path.abspath(__file__), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def run_order(name):
    """alpha_0.85 first, other alphas ascending, no_skyline last."""
    if name == REFERENCE_RUN:
        return (0, 0.0)
    if name.startswith("alpha_"):
        return (1, float(name.split("_")[1]))
    return (2, 0.0)


def rebuild_comparisons():
    """Rebuild compare_runs.csv and alpha_sweep.csv from every run folder."""
    runs = sorted((d for d in os.listdir(RESULT_DIR)
                   if os.path.exists(os.path.join(RESULT_DIR, d, "summary.csv"))),
                  key=run_order)
    if not runs:
        return []
    data = {r: {x["pid"]: x for x in read_csv(os.path.join(RESULT_DIR, r, "summary.csv"))}
            for r in runs}
    pids = sorted(set().union(*[d.keys() for d in data.values()]), key=pid_key)

    ok = lambda x: x is not None and x["status"] == "ok"
    comp, sweep = [], []
    for pid in pids:
        rowset = {r: data[r].get(pid) for r in runs}
        label = next((x["property_label"] for x in rowset.values() if x), "")
        out = {"pid": pid, "property_label": label}
        qids = {}
        for r, x in rowset.items():
            out[r] = f"{x['domain_label']} → {x['range_label']}" if ok(x) else "—"
            qids[r] = (x["domain_qid"], x["range_qid"]) if ok(x) else None
        if REFERENCE_RUN in runs:   # compare by QID; labels can repeat
            out["n_runs_differ"] = sum(1 for r in runs
                                       if r != REFERENCE_RUN and qids[r] != qids[REFERENCE_RUN])
        comp.append(out)
    for r in runs:
        for pid in pids:
            x = data[r].get(pid)
            if x:
                sweep.append({"run": r, **{k: x[k] for k in SUMMARY_FIELDS if k != "skyline_pairs"}})

    fields = ["pid", "property_label"] + runs + (["n_runs_differ"] if REFERENCE_RUN in runs else [])
    write_csv(os.path.join(RESULT_DIR, "compare_runs.csv"), comp, fields)
    write_csv(os.path.join(RESULT_DIR, "alpha_sweep.csv"), sweep,
              ["run"] + [k for k in SUMMARY_FIELDS if k != "skyline_pairs"])
    return runs


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Select the canonical type pair per property.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--alpha", type=float, help="dominance tolerance in [0, 1], e.g. 0.85")
    g.add_argument("--no-skyline", action="store_true", help="score all candidates, no skyline")
    ap.add_argument("-p", "--property", action="append", default=[],
                    help="only these properties (repeatable); default: all in data/")
    a = ap.parse_args()
    if a.alpha is not None and not 0.0 <= a.alpha <= 1.0:
        ap.error("--alpha must be in [0, 1]")

    use_skyline = not a.no_skyline
    run = f"alpha_{a.alpha:.2f}" if use_skyline else "no_skyline"
    out_dir = os.path.join(RESULT_DIR, run)
    os.makedirs(out_dir, exist_ok=True)

    pids = [p.upper() for p in a.property] or discover_properties()
    if not pids:
        print(f"No pairs_P*.json under {DATA_DIR}")
        return 1
    print(f"run {run}: {len(pids)} properties -> {out_dir}")

    rows, errors, below = [], [], []
    for i, pid in enumerate(pids, 1):
        try:
            row, detail, n_below = run_property(pid, a.alpha or 0.0, use_skyline)
        except Exception as e:
            errors.append(pid)
            print(f"{pid}: ERROR {e}", file=sys.stderr)
            continue
        rows.append(row)
        if n_below:
            below.append(pid)
        with open(os.path.join(out_dir, f"{pid}.json"), "w", encoding="utf-8") as f:
            json.dump(detail, f, indent=2, ensure_ascii=False)
        if i % 100 == 0:
            print(f"  {i}/{len(pids)}")

    write_csv(os.path.join(out_dir, "summary.csv"), rows, SUMMARY_FIELDS)
    n_ok = sum(r["status"] == "ok" for r in rows)
    with open(os.path.join(out_dir, "run_config.json"), "w") as f:
        json.dump({"run": run, "alpha": a.alpha if use_skyline else None,
                   "skyline": use_skyline,
                   "tau": "from each pairs file (default 0.5)",
                   "score": "0.5 * jcov/max_jcov + 0.5 * depth_norm/max_depth_norm",
                   "n_properties": len(rows), "n_ok": n_ok, "n_errors": len(errors),
                   "script": os.path.basename(__file__), "script_sha256_12": script_hash(),
                   "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                  f, indent=2)
    runs = rebuild_comparisons()

    print("-" * 60)
    print(f"{run}: {n_ok} with a signature, {len(rows) - n_ok} without, {len(errors)} errors")
    print(f"properties with candidates below tau (removed): {len(below)}"
          + (f"  e.g. {', '.join(below[:10])}" if below else ""))
    print(f"comparisons rebuilt over: {', '.join(runs)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())