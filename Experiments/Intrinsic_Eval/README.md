# Intrinsic evaluation

`exp_section5.py` measures how good the inferred canonical type signatures are, using the released
run folders and Wikidata's editor-declared type constraints (P2302) as a reference.

## Before you run

This script needs the `data/` folder, and `data/` is **not included** in this release. It is created (and filled) when you run
step 1 of the main pipeline (`wikidata_inference.py`, see the main `README.md`); step 2 (`select_canonical.py`) then fills
`type_system_result/`. The `type_system_result/` folder shipped here is only for looking at the results: it is regenerated when you
run step 2. So run steps 1 and 2 first, then this script.

## Run

Run everything from the repository root. The scripts' built-in defaults point to paths on our server, so pass `--root` and `--db`.

1. Make the runs you want to compare, with `select_canonical.py` (see the main `README.md`). `alpha_0.85` is required (it is the reference). The other runs are optional and skipped if missing: `alpha_0.00`, `alpha_0.50`, `alpha_0.70`, `alpha_0.90`, `alpha_0.95`, `alpha_1.00` and `no_skyline`.
2. Main experiments (writes `results/`):

       python3 Experiments/Intrinsic_Eval/exp_section5.py --root . --db /path/to/wikidata.duckdb

3. Direct-class baselines, then their scoring (writes `variants/`):

       python3 Experiments/Intrinsic_Eval/baselines.py --data data
       python3 Experiments/Intrinsic_Eval/score_variants.py --root . --db /path/to/wikidata.duckdb

`exp_section5.py` and `score_variants.py` read the DuckDB database (table `p279`), so you need it as described in `database/DATABASE.md`. `editor_constraints_labels.csv` is in this folder.

## Inputs

| File | What it is |
|---|---|
| `type_system_result/<run>/summary.csv` | one folder per `select_canonical.py` run (`alpha_0.85`, `alpha_1.00`, ..., `no_skyline`) |
| `data/output_P*/pairs_P*.json` | full candidate pool of each property (before the skyline) |
| `editor_constraints_labels.csv` | editor-declared classes: `property, side (subject/object), class_qid, class_label` |
| `paper_numbers/wikibaseitem_properties.csv` | the WikibaseItem properties |
| `wikidata.duckdb`, table `p279(class, superclass)` | direct subclass-of edges |

## Experiments

| Output | Question | Needs editors |
|---|---|---|
| `compression.csv` | How many candidate pairs does the skyline remove, at each alpha? | no |
| `stability.csv` | Does the chosen pair change when alpha changes? | no |
| `ablation.csv` | How often does the skyline change the winner compared with scoring all candidates? | no |
| `e1_winner.csv` | Is our final pair close to the editors' declared classes? (includes the `no_skyline` ablation) | yes |
| `e2_pool.csv` | Is the surviving pool closer to the editors than the raw pool? | yes |
| `e3_cartesian.csv` | Does the editors' exact (subject, object) pair still exist after pruning? (recall cost) | yes |

## Definitions

- **Hop distance**: true subclass-of (P279) distance. 0 = same class; k = one class is exactly k steps above
  or below the other (shortest chain); otherwise "not close". Siblings and unrelated classes are not close.
  Only distances up to 3 are computed.
- **Side distance**: if the editors declare several classes on a side, take the smallest distance.
- **Within k hops**: both sides are at most k hops away. **Exact**: both sides are 0. Bins are cumulative.
- **Population (E1-E3)**: WikibaseItem properties with both a subject and an object editor class and a
  signature at the reference alpha.
- **E3 caveat**: editors declare subject and object classes as two independent lists. The Cartesian product is
  our modelling assumption, not something editors asserted.