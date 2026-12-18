#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
score_variants.py -- score baseline variants with the SAME E1 metric as exp_section5.py
=======================================================================================

WHAT IT DOES
    Takes run folders that contain a summary.csv (domain_qid, range_qid per property) and
    reports, for each run, the share of properties whose chosen (subject, object) pair is
    exact / within 1 / 2 / 3 P279 hops of the editor-declared classes (E1 of exp_section5.py).

    It imports Hops, load_constraints, flags, BINS, read_summary and pct from
    exp_section5.py, so the metric is the same code, not a copy. Keep this file in the same
    folder as exp_section5.py and editor_constraints_labels.csv.

WHY ONLY E1
    E1 scores ONE chosen pair per property. The baselines (direct class, direct class pair,
    alpha = 0) also output one pair per property, so E1 applies.
    E2 (pool quality) and E3 (cartesian recall) judge the candidate pool that the skyline
    leaves behind. A baseline has no pool, so they do not apply.

POPULATION
    Identical to E1 in exp_section5.py: WikibaseItem properties with a signature at the
    reference alpha (default 0.85) AND editor-declared classes on BOTH sides (835 in the
    paper). Every run is scored on exactly these properties. A property that a run did not
    answer (status != ok) is counted in `missing` and is NOT counted as a hit; the
    percentages use the number of answered properties n, as in exp_section5.py.

DEFAULT RUNS
    reference rows (to check that the port reproduces the paper's numbers):
        no_skyline, alpha=0.85          from type_system_result/
    variants:
        alpha=0.00 (Ell-style)          from type_system_result/alpha_0.00
        direct class (independent)      from variants/baseline_direct_indep
        direct class (pair)             from variants/baseline_direct_pair

HOW TO RUN  (from Experiments/Intrinsic_Eval)
    python3 score_variants.py
    python3 score_variants.py --run mine=/path/to/folder_with_summary_csv    # add or replace runs

OUTPUTS  (in --out, default <root>/Experiments/Intrinsic_Eval/variants)
    e1_variants.csv                 run, n, missing, exact, le1, le2, le3   (percent)
    e1_variants_per_property.csv    run, pid, domain, range, hop_subject, hop_object
                                    (empty hop = not related within 3 P279 steps)
"""
import argparse, csv, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import exp_section5 as E  # noqa: E402  (also lifts the csv field-size limit)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/idir-sda/wikidata_skyline")
    ap.add_argument("--runs-dir", default="type_system_result")
    ap.add_argument("--variants-dir", default="Experiments/Intrinsic_Eval/variants")
    ap.add_argument("--constraints", default=os.path.join(HERE, "editor_constraints_labels.csv"))
    ap.add_argument("--wb-list", default="paper_numbers/wikibaseitem_properties.csv")
    ap.add_argument("--db", default="/idir-sda/wikidata_database/wikidata.duckdb")
    ap.add_argument("--db-memory", default="8GB")
    ap.add_argument("--ref", type=float, default=0.85, help="reference alpha that defines the population")
    ap.add_argument("--run", action="append", default=[], metavar="NAME=FOLDER",
                    help="extra or replacement run: a folder containing summary.csv (repeatable)")
    ap.add_argument("--out", default=None, help="output folder (default: --variants-dir)")
    args = ap.parse_args()

    R = lambda p: p if os.path.isabs(p) else os.path.join(args.root, p)
    out = R(args.out or args.variants_dir)
    os.makedirs(out, exist_ok=True)

    # ---- which runs to score (ordered)
    specs = [
        ("no_skyline", os.path.join(R(args.runs_dir), "no_skyline")),
        (f"alpha={args.ref:.2f}", os.path.join(R(args.runs_dir), f"alpha_{args.ref:.2f}")),
        ("alpha=0.00 (Ell-style)", os.path.join(R(args.runs_dir), "alpha_0.00")),
        ("direct class (independent)", os.path.join(R(args.variants_dir), "baseline_direct_indep")),
        ("direct class (pair)", os.path.join(R(args.variants_dir), "baseline_direct_pair")),
    ]
    for item in args.run:
        name, _, folder = item.partition("=")
        if not folder:
            sys.exit(f"--run needs NAME=FOLDER, got: {item}")
        specs = [(n, f) for n, f in specs if n != name] + [(name, R(folder))]

    runs = {}
    for name, folder in specs:
        path = os.path.join(folder, "summary.csv")
        if os.path.isfile(path):
            runs[name] = E.read_summary(path)
        else:
            print(f"[skip] {name}: no summary.csv in {folder}")
    ref_name = f"alpha={args.ref:.2f}"
    if ref_name not in runs:
        sys.exit(f"reference run {ref_name} not found; it defines the population")

    # ---- population: identical to exp_section5.py
    with open(R(args.wb_list), encoding="utf-8", newline="") as f:
        wb = {r["property"].split("/")[-1] for r in csv.DictReader(f)}
    ref = runs[ref_name]
    ok = {p for p, r in ref.items()
          if p in wb and r["status"] == "ok" and int(r["n_candidates"] or 0) > 0}
    subj, obj = E.load_constraints(args.constraints, wb)
    pop = sorted(p for p in ok if subj.get(p) and obj.get(p))
    print(f"population: {len(pop)} properties (WikibaseItem, signature at {ref_name}, "
          f"editor classes on both sides)")

    print("loading P279 edges ...")
    hops = E.Hops(args.db, args.db_memory)
    print(f"P279 edges loaded for {len(hops.parents):,} classes\n")

    def win(run, p):
        r = run.get(p)
        return (r["domain_qid"], r["range_qid"]) if r and r["status"] == "ok" and r["domain_qid"] and r["range_qid"] else None

    print(f"{'run':>28}{'n':>6}{'missing':>9}{'exact%':>9}{'<=1%':>8}{'<=2%':>8}{'<=3%':>8}")
    rows, per_prop = [], []
    for name, run in runs.items():
        cnt, n, missing = {lab: 0 for lab, _ in E.BINS}, 0, 0
        for p in pop:
            w = win(run, p)
            if w is None:
                missing += 1
                continue
            n += 1
            dl, dr = hops.side_hop(w[0], subj[p]), hops.side_hop(w[1], obj[p])
            for lab, v in E.flags(dl, dr).items():
                cnt[lab] += v
            per_prop.append([name, p, w[0], w[1], "" if dl is None else dl, "" if dr is None else dr])
        vals = [E.pct(cnt[lab], n) for lab, _ in E.BINS]
        print(f"{name:>28}{n:>6}{missing:>9}{vals[0]:>8.1f}%{vals[1]:>7.1f}%{vals[2]:>7.1f}%{vals[3]:>7.1f}%")
        rows.append([name, n, missing] + vals)

    with open(os.path.join(out, "e1_variants.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["run", "n", "missing", "exact", "le1", "le2", "le3"])
        w.writerows(rows)
    with open(os.path.join(out, "e1_variants_per_property.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["run", "pid", "domain_qid", "range_qid", "hop_subject", "hop_object"])
        w.writerows(per_prop)
    print(f"\n[written] {out}/e1_variants.csv and e1_variants_per_property.csv")
    print("check: the no_skyline and alpha=0.85 rows must equal Table 3 "
          "(4.2/21.2/36.8/51.7 and 29.9/51.7/68.4/79.5).")


if __name__ == "__main__":
    main()
