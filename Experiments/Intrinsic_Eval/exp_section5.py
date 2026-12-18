#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
exp_section5.py -- intrinsic evaluation of the alpha-skyline canonical type signatures
===================================================================================

WHAT THIS SCRIPT ANSWERS
    For every Wikidata WikibaseItem property we infer ONE canonical (subject class,
    object class) pair with select_canonical.py. This script measures how good that pair
    is, using only the released run folders and Wikidata's own editor-declared type
    constraints (P2302) as a reference. It has six parts:

    1. COMPRESSION   How many candidate pairs does the skyline remove?
                     (pool size before vs. after, for every alpha)
    2. STABILITY     Does the chosen pair change when alpha changes?
    3. ABLATION      Does the skyline matter? Compare the winner with and without it.
    4. E1  WINNER    Is our final pair close to what the editors declared?
    5. E2  POOL      Is the surviving candidate pool closer to the editors than the raw pool?
    6. E3  CARTESIAN Does the editors' exact pair still exist in the pool after pruning?
                     (the cost of pruning: recall)

    Parts 1-3 need no editor data. Parts 4-6 compare against the editors.

INPUTS  (everything is read-only)
    type_system_result/<run>/summary.csv    one folder per run of select_canonical.py:
                                              alpha_0.85, alpha_1.00, ..., no_skyline
                                            columns used: pid, status, domain_qid, range_qid,
                                            depth, n_candidates, n_skyline, skyline_pairs
    data/output_P*/pairs_P*.json            the full candidate pool of each property
                                            (before the skyline, coverage >= tau)
    editor_constraints_labels.csv           editor-declared classes
                                            (property, side, class_qid, class_label);
                                            side is "subject" or "object"
    paper_numbers/wikibaseitem_properties.csv   the real WikibaseItem properties
                                            (drops properties of other datatypes)
    wikidata.duckdb, table p279(class, superclass)   direct subclass-of edges

OUTPUTS  (results/ next to this script)
    compression.csv  stability.csv  ablation.csv  e1_winner.csv  e2_pool.csv
    e3_cartesian.csv  section5_log.txt (the full printed report)

HOW TO RUN
    Put this file and editor_constraints_labels.csv in one folder, then
        python3 exp_section5.py
    Runs that do not exist are simply skipped (alpha_0.85 is required: it is the reference).

DEFINITIONS
    Hop distance between two classes a and e (true subclass-of / P279 distance)
        0 hops : the same class
        k hops : one class is exactly k subclass-of steps above or below the other
                 (shortest chain if there are several)
        none   : not related within 3 steps. Siblings, cousins and unrelated classes
                 are NOT counted as close.
        Example: if A is a subclass of B and B is a subclass of C, then A is 1 hop from B
                 and 2 hops from C. If A and D are both direct subclasses of B, they are
                 siblings: they are NOT within any hop bin of each other.

    Distance of one side (subject or object)
        An editor may declare several classes for a side. We compare our class with every
        declared class and keep the SMALLEST distance.

    Distance of a pair
        Each side has its own distance. A pair is "within k hops" when BOTH sides are
        <= k hops away (any combination, e.g. (0,1), (1,0), (1,1) all count for k = 1).
        "Exact" means both sides are 0 hops.
        The bins are cumulative: exact is a subset of <=1, which is a subset of <=2, <=3.

    Population for the editor experiments (E1-E3)
        WikibaseItem properties for which editors declared BOTH a subject class and an
        object class AND we produced a signature at the reference alpha.

    The skyline (for context; implemented in select_canonical.py)
        Candidate q dominates p if q is at or below p on both sides, keeps at least
        alpha x p's joint coverage, and is strictly more specific or strictly better
        covered. alpha = 1 is strict Pareto dominance; smaller alpha tolerates a coverage
        loss in exchange for specificity.
"""
import argparse, csv, glob, json, os, re, statistics, sys
from collections import defaultdict

# skyline_pairs cells can be very large (alpha 0 / 1.0): lift the csv field limit
_lim = sys.maxsize
while True:
    try:
        csv.field_size_limit(_lim)
        break
    except OverflowError:
        _lim //= 10

QID_RE = re.compile(r"\((Q\d+)\)\s*$")
MAXK = 3
BINS = [("exact", 0), ("le1", 1), ("le2", 2), ("le3", 3)]


# --------------------------------------------------------------------------- IO
def qid_of(text):
    m = QID_RE.search(text or "")
    return m.group(1) if m else None


def read_summary(path):
    with open(path, encoding="utf-8", newline="") as f:
        return {r["pid"]: r for r in csv.DictReader(f)}


def parse_pool(cell):
    """skyline_pairs JSON cell -> set of (domain_qid, range_qid)."""
    if not cell:
        return set()
    out = set()
    for d in json.loads(cell):
        a, b = qid_of(d.get("domain")), qid_of(d.get("range"))
        if a and b:
            out.add((a, b))
    return out


def load_full_pool(root, pid, tau):
    p = os.path.join(root, "data", f"output_{pid}", f"pairs_{pid}.json")
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    return {(c["l_qid"], c["r_qid"]) for c in d.get("candidates", [])
            if c.get("jcov", 0.0) >= tau}


def load_constraints(path, keep):
    subj, obj = defaultdict(set), defaultdict(set)
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["property"] not in keep:
                continue
            (subj if r["side"] == "subject" else obj)[r["property"]].add(r["class_qid"])
    return subj, obj


# --------------------------------------------------------------------------- hops
class Hops:
    def __init__(self, db_path, memory="8GB"):
        import duckdb
        con = duckdb.connect(db_path, read_only=True)
        con.execute(f"SET memory_limit='{memory}'")
        self.parents = defaultdict(list)
        cur = con.execute("SELECT class, superclass FROM p279")
        while True:
            rows = cur.fetchmany(500000)
            if not rows:
                break
            for c, s in rows:
                self.parents[c].append(s)
        self._cache = {}

    def up(self, q):
        """{ancestor: shortest distance} for distance 1..MAXK."""
        if q in self._cache:
            return self._cache[q]
        dist, frontier = {}, [q]
        for k in range(1, MAXK + 1):
            nxt = []
            for x in frontier:
                for p in self.parents.get(x, ()):
                    if p != q and p not in dist:
                        dist[p] = k
                        nxt.append(p)
            frontier = nxt
        self._cache[q] = dist
        return dist

    def hop(self, a, e):
        if a == e:
            return 0
        c = [d for d in (self.up(a).get(e), self.up(e).get(a)) if d is not None]
        return min(c) if c else None

    def side_hop(self, a, editor_classes):
        c = [h for h in (self.hop(a, e) for e in editor_classes) if h is not None]
        return min(c) if c else None


def flags(dl, dr):
    return {lab: (dl is not None and dr is not None and dl <= k and dr <= k) for lab, k in BINS}


# --------------------------------------------------------------------------- stats
def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def median(xs):
    xs = list(xs)
    return statistics.median(xs) if xs else float("nan")


def pct(a, b):
    return 100.0 * a / b if b else float("nan")


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--root", default="/idir-sda/wikidata_skyline",
                    help="folder that holds data/, type_system_result/, paper_numbers/")
    ap.add_argument("--runs-dir", default="type_system_result")
    ap.add_argument("--constraints", default=os.path.join(here, "editor_constraints_labels.csv"))
    ap.add_argument("--wb-list", default="paper_numbers/wikibaseitem_properties.csv")
    ap.add_argument("--db", default="/idir-sda/wikidata_database/wikidata.duckdb")
    ap.add_argument("--ref", type=float, default=0.85, help="reference alpha")
    ap.add_argument("--tau", type=float, default=0.5)
    ap.add_argument("--stab-alphas", type=float, nargs="+", default=[0.5, 0.7, 0.85, 0.9, 0.95, 1.0],
                    help="alphas that must all agree for 'identical across alpha'")
    ap.add_argument("--out", default=os.path.join(here, "results"))
    ap.add_argument("--db-memory", default="8GB")
    args = ap.parse_args()

    R = lambda p: p if os.path.isabs(p) else os.path.join(args.root, p)
    os.makedirs(R(args.out), exist_ok=True)
    log_lines = []

    def log(s=""):
        print(s)
        log_lines.append(s)

    def explain(what, read):
        log(f"  WHAT : {what}")
        log(f"  READ : {read}")
        log("")

    # ---- runs
    runs = {}
    for d in sorted(glob.glob(os.path.join(R(args.runs_dir), "alpha_*"))):
        try:
            a = float(os.path.basename(d)[len("alpha_"):])
        except ValueError:
            continue
        if os.path.isfile(os.path.join(d, "summary.csv")):
            runs[a] = read_summary(os.path.join(d, "summary.csv"))
    nosky_path = os.path.join(R(args.runs_dir), "no_skyline", "summary.csv")
    nosky = read_summary(nosky_path) if os.path.isfile(nosky_path) else None
    if args.ref not in runs:
        sys.exit(f"reference run alpha_{args.ref:.2f} not found in {R(args.runs_dir)}")
    alphas = sorted(runs, reverse=True)
    log("exp_section5.py -- intrinsic evaluation of alpha-skyline canonical type signatures")
    log("Hop distance = true subclass-of (P279) distance, up to 3 steps; a pair is 'within k hops'")
    log("when BOTH sides are <= k hops from the nearest editor-declared class. exact = both 0.")
    log("")
    log(f"runs found: alphas={alphas}  no_skyline={'yes' if nosky else 'NO'}")

    # ---- WikibaseItem property list
    with open(R(args.wb_list), encoding="utf-8", newline="") as f:
        wb = {r["property"].split("/")[-1] for r in csv.DictReader(f)}
    ref = runs[args.ref]
    ok = {p for p, r in ref.items() if p in wb and r["status"] == "ok" and int(r["n_candidates"] or 0) > 0}
    log(f"WikibaseItem properties in list: {len(wb)}   with a signature at alpha={args.ref}: {len(ok)}")

    # ======================================================================= 5.2 compression
    log("\n" + "=" * 90 + "\n  COMPRESSION (all properties with a signature; no editors needed)\n" + "=" * 90)
    explain("For each property, how many candidate (subject, object) pairs survive the skyline "
            "compared with the pool before it. ratio = survivors / pool.",
            "Smaller is more compression. A low alpha tolerates a coverage loss, so more pairs are "
            "dominated; alpha = 1 (strict Pareto) removes the least.")
    pool_sizes = [int(ref[p]["n_candidates"]) for p in ok]
    log(f"  candidate pool (before skyline): mean={mean(pool_sizes):.1f} median={median(pool_sizes):.1f} "
        f"min={min(pool_sizes)} max={max(pool_sizes)}  n={len(pool_sizes)}")
    log(f"  {'alpha':>6}{'mean':>9}{'median':>8}{'min':>6}{'max':>7}{'ratio_mean':>12}{'ratio_med':>11}{'sky=1 %':>9}")
    comp_rows = [["full_pool", len(pool_sizes), mean(pool_sizes), median(pool_sizes), min(pool_sizes),
                  max(pool_sizes), 1, 1, ""]]
    for a in alphas:
        rows = [runs[a][p] for p in ok if p in runs[a] and runs[a][p]["status"] == "ok"]
        sz = [int(r["n_skyline"]) for r in rows]
        ratio = [int(r["n_skyline"]) / int(r["n_candidates"]) for r in rows]
        one = pct(sum(1 for s in sz if s == 1), len(sz))
        log(f"  {a:>6.2f}{mean(sz):>9.2f}{median(sz):>8.1f}{min(sz):>6}{max(sz):>7}"
            f"{mean(ratio):>12.4f}{median(ratio):>11.4f}{one:>8.1f}%")
        comp_rows.append([a, len(sz), mean(sz), median(sz), min(sz), max(sz), mean(ratio), median(ratio), one])
    write_csv(R(args.out + "/compression.csv"),
              ["stage", "n", "mean", "median", "min", "max", "ratio_mean", "ratio_median", "pct_size_1"], comp_rows)

    # ======================================================================= 5.3 stability
    log("\n" + "=" * 90 + f"\n  STABILITY (reference alpha={args.ref})\n" + "=" * 90)

    explain("Whether the chosen pair and the surviving set change when alpha changes. 'same winner' "
            "compares each run with the reference alpha; Jaccard compares the skyline sets.",
            "High values mean the result does not depend on the exact alpha.")

    def win(run, p):
        r = run.get(p)
        return (r["domain_qid"], r["range_qid"]) if r and r["status"] == "ok" else None

    ref_pools = {p: parse_pool(ref[p]["skyline_pairs"]) for p in ok}
    log(f"  {'alpha':>6}{'same winner as ref %':>22}{'mean Jaccard of skyline set':>30}")
    stab_rows = []
    for a in alphas:
        same = sum(1 for p in ok if win(runs[a], p) == win(ref, p))
        jac = []
        for p in ok:
            if p in runs[a]:
                s, t = parse_pool(runs[a][p]["skyline_pairs"]), ref_pools[p]
                jac.append(len(s & t) / len(s | t) if (s | t) else 1.0)
        log(f"  {a:>6.2f}{pct(same, len(ok)):>21.1f}%{mean(jac):>30.3f}")
        stab_rows.append([a, pct(same, len(ok)), mean(jac)])
    sa = [a for a in args.stab_alphas if a in runs]
    all_same = sum(1 for p in ok if len({win(runs[a], p) for a in sa}) == 1 and win(runs[sa[0]], p) is not None)
    log(f"\n  winner identical across alphas {sa}: {pct(all_same, len(ok)):.1f}%  ({all_same}/{len(ok)})")
    stab_rows.append([f"identical_across_{'_'.join(str(a) for a in sa)}", pct(all_same, len(ok)), ""])
    write_csv(R(args.out + "/stability.csv"), ["alpha", "pct_same_winner_as_ref", "mean_jaccard_skyline"], stab_rows)

    # ======================================================================= 5.5 ablation (grid A)
    if nosky:
        both = [p for p in ok if win(nosky, p) is not None]
        diff = sum(1 for p in both if win(nosky, p) != win(ref, p))
        dd = mean(float(ref[p]["depth"]) - float(nosky[p]["depth"]) for p in both)
        log("\n" + "=" * 90 + "\n  ABLATION: does the skyline change the winner?\n" + "=" * 90)
        explain("Compares the winner chosen from the skyline with the winner chosen by the same score "
                "over ALL candidates (run no_skyline). Depth difference = skyline winner minus no-skyline winner.",
                "A high 'differs' share means the skyline is not decorative. Whether the change is an "
                "improvement is judged by the E1 rows below (no_skyline vs alpha rows).")
        log(f"  winner differs between no_skyline and alpha={args.ref}: {pct(diff, len(both)):.1f}%  ({diff}/{len(both)})")
        log(f"  mean depth difference (skyline - no_skyline): {dd:+.4f}")
        write_csv(R(args.out + "/ablation.csv"), ["n", "n_differ", "pct_differ", "mean_depth_diff"],
                  [[len(both), diff, pct(diff, len(both)), dd]])

    # ======================================================================= editor experiments
    log("\n" + "=" * 90 + "\n  EDITOR EXPERIMENTS (E1 winner, E2 pool, E3 cartesian)\n" + "=" * 90)
    subj, obj = load_constraints(R(args.constraints), wb)
    n_both = sum(1 for p in wb if subj.get(p) and obj.get(p))
    pop = sorted(p for p in ok if subj.get(p) and obj.get(p))
    log(f"  WikibaseItem properties with BOTH editor sides: {n_both};  with a signature too (population): {len(pop)}")

    log("  loading P279 edges ...")
    hops = Hops(R(args.db) if not os.path.isabs(args.db) else args.db, args.db_memory)
    log(f"  P279 edges loaded for {len(hops.parents):,} classes")

    def pair_hops(l, r, p):
        return hops.side_hop(l, subj[p]), hops.side_hop(r, obj[p])

    # ---- E1
    log("\n  E1 -- WINNER: % of properties whose winner lands in each bin")
    explain("For each property take the final pair and measure its hop distance to the editors' classes. "
            "Report the share of properties in each cumulative bin. One row per alpha, plus the no_skyline ablation.",
            "Higher is closer to what the editors declared. Compare the no_skyline row with the alpha rows "
            "to see what the skyline adds.")
    log(f"  {'run':>12}{'n':>6}{'exact%':>9}{'<=1%':>8}{'<=2%':>8}{'<=3%':>8}")
    e1_rows = []
    e1_runs = ([("no_skyline", nosky)] if nosky else []) + [(f"alpha={a:.2f}", runs[a]) for a in alphas]
    for name, run in e1_runs:
        cnt, n = {lab: 0 for lab, _ in BINS}, 0
        for p in pop:
            w = win(run, p)
            if w is None:
                continue
            n += 1
            fl = flags(*pair_hops(w[0], w[1], p))
            for lab in cnt:
                cnt[lab] += fl[lab]
        vals = [pct(cnt[lab], n) for lab, _ in BINS]
        log(f"  {name:>12}{n:>6}{vals[0]:>8.1f}%{vals[1]:>7.1f}%{vals[2]:>7.1f}%{vals[3]:>7.1f}%")
        e1_rows.append([name, n] + vals)
    write_csv(R(args.out + "/e1_winner.csv"), ["run", "n", "exact", "le1", "le2", "le3"], e1_rows)

    # ---- pools
    full = {}
    mismatch = []
    for p in pop:
        fp = load_full_pool(args.root, p, args.tau)
        full[p] = fp or set()
        if fp is not None and len(fp) != int(ref[p]["n_candidates"]):
            mismatch.append((p, len(fp), int(ref[p]["n_candidates"])))
    log(f"\n  pool check: full pool size != n_candidates in summary for {len(mismatch)}/{len(pop)} properties"
        + (f"  e.g. {mismatch[:3]}" if mismatch else "  (all match)"))
    stages = [("full_pool", {p: full[p] for p in pop})] + \
             [(f"alpha={a:.2f}", {p: parse_pool(runs[a][p]["skyline_pairs"]) for p in pop if p in runs[a]})
              for a in alphas]

    # ---- E2
    log("\n  E2 -- POOL: per property, fraction of candidates in each bin; averaged over properties")
    explain("Ignore the winner and look at EVERY candidate still in the pool. For each property compute "
            "the fraction of its candidates in each bin, then average over properties (equal weight per property). "
            "The full_pool row is the pool before any pruning.",
            "A rise from full_pool to an alpha row means pruning concentrates good candidates. It does not show "
            "that no good candidate was lost; that is what E3 checks.")
    log(f"  {'stage':>12}{'n':>6}{'exact%':>9}{'<=1%':>8}{'<=2%':>8}{'<=3%':>8}")
    e2_rows = []
    for name, pools in stages:
        per = {lab: [] for lab, _ in BINS}
        for p in pop:
            pool = pools.get(p)
            if not pool:
                continue
            cnt = {lab: 0 for lab, _ in BINS}
            for l, r in pool:
                fl = flags(*pair_hops(l, r, p))
                for lab in cnt:
                    cnt[lab] += fl[lab]
            for lab in cnt:
                per[lab].append(cnt[lab] / len(pool))
        n = len(per["exact"])
        vals = [100 * mean(per[lab]) for lab, _ in BINS]
        log(f"  {name:>12}{n:>6}{vals[0]:>8.1f}%{vals[1]:>7.1f}%{vals[2]:>7.1f}%{vals[3]:>7.1f}%")
        e2_rows.append([name, n] + vals)
    write_csv(R(args.out + "/e2_pool.csv"), ["stage", "n", "exact", "le1", "le2", "le3"], e2_rows)

    # ---- E3
    cart = {p: [(s, o) for s in subj[p] for o in obj[p]] for p in pop}
    combos = [len(v) for v in cart.values()]
    log(f"\n  E3 -- CARTESIAN: editor subject x object combinations per property: mean={mean(combos):.1f} "
        f"min={min(combos)} max={max(combos)}")
    log("  (caveat: the product is our modelling assumption; editors declare the two sides independently)")
    explain("Editors declare subject classes and object classes separately. Take every (subject class, object "
            "class) combination and check whether that exact pair is present in the pool. "
            "AVG = per property, the fraction of combinations present, averaged over properties. "
            "MAX = share of properties where at least one combination is present.",
            "A drop from full_pool to an alpha row is the recall cost of pruning. A likely reason is that editors "
            "often declare general classes while the skyline prefers more specific ones.")
    log(f"  {'stage':>12}{'n':>6}{'AVG%':>9}{'MAX%':>9}")
    e3_rows = []
    for name, pools in stages:
        avgs, hits, n = [], 0, 0
        for p in pop:
            pool = pools.get(p)
            if pool is None:
                continue
            n += 1
            h = sum(1 for c in cart[p] if c in pool)
            avgs.append(h / len(cart[p]))
            hits += 1 if h else 0
        log(f"  {name:>12}{n:>6}{100 * mean(avgs):>8.1f}%{pct(hits, n):>8.1f}%")
        e3_rows.append([name, n, 100 * mean(avgs), pct(hits, n)])
    write_csv(R(args.out + "/e3_cartesian.csv"), ["stage", "n", "avg_pct", "max_pct"], e3_rows)

    with open(R(args.out + "/section5_log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines))
    log(f"\n[written] {R(args.out)}/*.csv and section5_log.txt")


if __name__ == "__main__":
    main()