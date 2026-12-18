#!/usr/bin/env python3
"""
baselines.py  --  two direct-class baselines, written as extra runs next to the alpha runs.

Run from the folder that holds data/ (the same place as select_canonical.py):
    python3 baselines.py -p P166 -p P749                       # quick check, writes ./variants/
    python3 baselines.py --out Experiments/Intrinsic_Eval/variants   # all properties
    python3 baselines.py --workers 4

Both baselines use DIRECT classes only (the P31 classes of the entities, no P279 propagation),
count TRIPLES (not distinct entities), and have NO coverage threshold.

  baseline_direct_indep   domain = the direct class held by the subject of most triples,
                          range  = the direct class held by the object of most triples.
                          The two sides are chosen independently.
  baseline_direct_pair    the single (subject direct class, object direct class) pair that
                          co-occurs on the most triples (counts from dc_pairs_<P>.json).

Ties: higher count, then deeper class (hierarchy depth; for the pair, the sum of both depths),
then the numerically smaller QID. Deterministic.

Output (same layout and columns as the alpha runs, so the editor-agreement script can read it):
    <out>/baseline_direct_indep/summary.csv , run_config.json
    <out>/baseline_direct_pair/summary.csv  , run_config.json
direct_cov_l / direct_cov_r / direct_pair_cov: share of the property's triples whose subject has the chosen
direct class, whose object has it, and (pair run only) whose subject AND object have the chosen pair.
'coverage' and 'depth' in summary.csv are the propagated jcov / depth_norm of the chosen pair
when that pair is among the property's candidates (jcov >= tau), and empty otherwise.
status = 'ok' when a pair exists, 'no_signature' when the property has no typed triple.

Self-check: for every property the direct-pair count in dc_pairs_<P>.json is recomputed from
triples + entity_dcs; run_config.json reports how many properties disagree (should be 0).
"""
import argparse, csv, json, os, re, sys
from datetime import datetime, timezone
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RES = os.path.join(HERE, "variants")
FIELDS = ["pid", "property_label", "status", "domain_qid", "domain_label", "range_qid",
          "range_label", "coverage", "depth", "n_candidates", "n_skyline", "skyline_pairs",
          "direct_cov_l", "direct_cov_r", "direct_pair_cov"]
RUNS = ("baseline_direct_indep", "baseline_direct_pair")


def jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def qn(q):
    """numeric part of a QID (Q5 -> 5); unknown shapes sort last."""
    try:
        return int(q[1:])
    except (ValueError, TypeError):
        return 10**18


def pick(counts, depth):
    """argmax of counts; ties -> deeper, then smaller QID."""
    return max(counts, key=lambda q: (counts[q], depth.get(q, 0), -qn(q)))


def one(args):
    pid, data = args
    d = os.path.join(data, f"output_{pid}")
    try:
        pairs = jload(os.path.join(d, f"pairs_{pid}.json"))
        lh = jload(os.path.join(d, f"hierarchy_left_{pid}.json"))["nodes"]
        rh = jload(os.path.join(d, f"hierarchy_right_{pid}.json"))["nodes"]
        dcp = jload(os.path.join(d, f"dc_pairs_{pid}.json"))["pairs"]
        ent = jload(os.path.join(d, f"entity_dcs_{pid}.json"))
        L, R = ent["left"], ent["right"]
    except Exception as e:                       # missing or old-schema files
        return pid, None, None, False, f"{type(e).__name__}: {e}"
    label = pairs.get("property_label", "")
    ldep = {q: n.get("depth", 0) for q, n in lh.items()}
    rdep = {q: n.get("depth", 0) for q, n in rh.items()}
    cand = {}
    for c in pairs.get("candidates") or []:
        k = (c["l_qid"], c["r_qid"])
        if k not in cand or c["jcov"] > cand[k]["jcov"]:
            cand[k] = c

    def row(l, r, cl="", cr="", cp=""):
        if l is None:
            return {"pid": pid, "property_label": label, "status": "no_signature",
                    "domain_qid": "", "domain_label": "", "range_qid": "", "range_label": "",
                    "coverage": "", "depth": "", "n_candidates": len(cand),
                    "n_skyline": "", "skyline_pairs": "",
                    "direct_cov_l": "", "direct_cov_r": "", "direct_pair_cov": ""}
        c = cand.get((l, r))
        return {"pid": pid, "property_label": label, "status": "ok",
                "domain_qid": l, "domain_label": lh.get(l, {}).get("label", ""),
                "range_qid": r, "range_label": rh.get(r, {}).get("label", ""),
                "coverage": round(c["jcov"], 6) if c else "",
                "depth": round(c["depth_norm"], 6) if c else "",
                "n_candidates": len(cand), "n_skyline": "", "skyline_pairs": "",
                "direct_cov_l": cl, "direct_cov_r": cr, "direct_pair_cov": cp}

    # -- direct pair: most frequent (l, r) cell in dc_pairs
    cells = {(l, r): n for l, rs in dcp.items() for r, n in rs.items()}
    best = None
    if cells:
        best = max(cells, key=lambda k: (cells[k], ldep.get(k[0], 0) + rdep.get(k[1], 0),
                                         -qn(k[0]), -qn(k[1])))

    # -- one pass over the triples: per-side direct-class triple counts + self-check
    lc, rc, chk, n = {}, {}, 0, 0
    with open(os.path.join(d, f"triples_{pid}.jsonl"), encoding="utf-8") as f:
        for line in f:
            t = json.loads(line)
            if t.get("_header"):
                continue
            n += 1
            a, b = L.get(t["s_qid"], ()), R.get(t["o_qid"], ())
            for q in a:
                lc[q] = lc.get(q, 0) + 1
            for q in b:
                rc[q] = rc.get(q, 0) + 1
            if best and best[0] in a and best[1] in b:
                chk += 1
    mismatch = bool(best) and chk != cells[best]

    fr = lambda x: round(x / n, 6) if n else ""
    r_pair = (row(best[0], best[1], fr(lc.get(best[0], 0)), fr(rc.get(best[1], 0)), fr(cells[best]))
              if best else row(None, None))
    if lc and rc:
        bl, br = pick(lc, ldep), pick(rc, rdep)
        r_ind = row(bl, br, fr(lc[bl]), fr(rc[br]))
    else:
        r_ind = row(None, None)
    return pid, r_ind, r_pair, mismatch, None


def discover(data):
    out = []
    for n in os.listdir(data):
        m = re.match(r"^output_(P\d+)$", n)
        if m and os.path.exists(os.path.join(data, n, f"pairs_{m.group(1)}.json")):
            out.append(m.group(1))
    return sorted(out, key=lambda p: int(p[1:]))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--property", action="append", default=[])
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--data", default=DATA, help="folder holding output_P*/ (default ./data)")
    ap.add_argument("--out", default=RES,
                    help="where the baseline run folders go (default ./variants, kept apart "
                         "from type_system_result/)")
    a = ap.parse_args(argv)
    data, out_root = os.path.abspath(a.data), os.path.abspath(a.out)
    pids = [p.upper() for p in a.property] or discover(data)
    print(f"{len(pids)} properties, {a.workers} workers -> {out_root}")
    rows = {r: [] for r in RUNS}
    errs, mism = [], []
    with Pool(a.workers) as pool:
        for i, (pid, ri, rp, mm, err) in enumerate(
                pool.imap_unordered(one, [(p, data) for p in pids], chunksize=2), 1):
            if err:
                errs.append((pid, err)); print(f"{pid}: ERROR {err}", file=sys.stderr)
                continue
            rows["baseline_direct_indep"].append(ri)
            rows["baseline_direct_pair"].append(rp)
            if mm:
                mism.append(pid)
            if i % 100 == 0:
                print(f"  {i}/{len(pids)}", flush=True)
    for run, rs in rows.items():
        rs.sort(key=lambda r: int(r["pid"][1:]))
        out = os.path.join(out_root, run)
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "summary.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS); w.writeheader(); w.writerows(rs)
        with open(os.path.join(out, "run_config.json"), "w") as f:
            json.dump({"run": run, "direct_classes_only": True, "counting": "triples",
                       "coverage_threshold": None,
                       "ties": "count, then depth, then numeric QID",
                       "n_properties": len(rs),
                       "n_no_signature": sum(r["status"] != "ok" for r in rs),
                       "n_pair_not_in_candidates": sum(r["status"] == "ok" and r["coverage"] == "" for r in rs),
                       "n_errors": len(errs), "errors": errs[:20],
                       "dc_pairs_selfcheck_mismatches": mism[:50], "n_selfcheck_mismatches": len(mism),
                       "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, f, indent=2)
        print(f"wrote {out}/summary.csv ({len(rs)} rows)")
    print(f"errors: {len(errs)}   dc_pairs self-check mismatches: {len(mism)}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
