#!/usr/bin/env python3
"""
make_signatures.py -- write signatures.csv, the type signatures of the paper (alpha = 0.85).

Reads type_system_result/<run>/summary.csv (written by select_canonical.py) and keeps
one row per property that has a signature, with six columns:

    property, property_label, domain_qid, domain_label, range_qid, range_label

    python3 make_signatures.py                  # alpha_0.85 -> signatures.csv
    python3 make_signatures.py --run alpha_0.90 --out signatures_0.90.csv
"""
import argparse
import csv
import os

here = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--run", default="alpha_0.85", help="folder in type_system_result/")
ap.add_argument("--results", default=os.path.join(here, "type_system_result"))
ap.add_argument("--out", default=os.path.join(here, "signatures.csv"))
a = ap.parse_args()

src = os.path.join(a.results, a.run, "summary.csv")
rows = []
with open(src, newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["status"] != "ok":
            continue
        rows.append({
            "property": r["pid"],
            "property_label": r["property_label"],
            "domain_qid": r["domain_qid"],
            "domain_label": r["domain_label"],
            "range_qid": r["range_qid"],
            "range_label": r["range_label"],
        })
rows.sort(key=lambda r: int(r["property"][1:]))

with open(a.out, "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
print(f"{len(rows)} signatures -> {a.out}")
