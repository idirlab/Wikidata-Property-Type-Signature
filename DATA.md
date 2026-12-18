# Data layout

## data/

Written by `wikidata_inference.py`. One folder per property, `data/output_P<N>/`, with these files (T is the number of triples read):

| File | Contents |
|---|---|
| `pairs_P<N>.json` | all candidate class pairs (joint coverage at least τ = 0.5) with their coverage, depth and example triples |
| `hierarchy_left_P<N>.json` | class hierarchy of the subject side: classes, coverage, depth, edges, ancestors |
| `hierarchy_right_P<N>.json` | the same for the object side |
| `dc_pairs_P<N>.json` | counts of direct class pairs (subject direct class, object direct class) |
| `entity_dcs_P<N>.json` | direct classes of every entity seen |
| `triples_P<N>.jsonl` | the triples read: `idx`, `s_qid`, `o_qid` |
| `run_P<N>.json` | settings, counts and timings of the run |
| `error_P<N>.txt` | only if the property failed |

`data/run_log.csv` has one line per property and run: status, T, number of candidates, seconds, peak memory.

Main fields of a candidate in `pairs_P<N>.json`:

| Field | Meaning |
|---|---|
| `l_qid`, `l_label`, `r_qid`, `r_label` | subject class and object class |
| `jcov` | share of the T triples whose subject is in the subject class and whose object is in the object class (subclasses included) |
| `depth_l`, `depth_r`, `depth_norm` | depth of each class and the normalized depth |
| `cov_l`, `cov_r` | share of the T triples covered by each class alone |

## type_system_result/

Written by `select_canonical.py`. One folder per run: `alpha_0.85` (the one used in the paper), `alpha_1.00`, `alpha_0.95`, `alpha_0.90`, `alpha_0.70`, `alpha_0.50`, `alpha_0.00` and `no_skyline`.

| File | Contents |
|---|---|
| `<run>/summary.csv` | one row per property |
| `<run>/P<N>.json` | the chosen pair and the skyline of one property |
| `<run>/run_config.json` | settings of the run and a hash of the script that made it |
| `compare_runs.csv` | the chosen pair of every property under every run |
| `alpha_sweep.csv` | all runs stacked, one row per property and run |

Columns of `summary.csv`:

| Column | Meaning |
|---|---|
| `pid`, `property_label` | the property |
| `status` | `ok`, or `no_signature` if no pair reached τ |
| `domain_qid`, `domain_label` | subject class of the signature |
| `range_qid`, `range_label` | object class of the signature |
| `coverage` | joint coverage of the signature |
| `depth` | normalized depth of the signature |
| `n_candidates` | candidate pairs with coverage at least τ |
| `n_skyline` | pairs left after the skyline step |
| `skyline_pairs` | the pairs that survive, as a JSON list |

## Experiments/.../variants/

Baselines used in the evaluation.

| Path | Contents |
|---|---|
| `baseline_direct_indep/summary.csv` | for each side, the direct class held by the most triples |
| `baseline_direct_pair/summary.csv` | the most frequent (subject direct class, object direct class) pair |
| `e1_variants.csv` | agreement with the editor constraints (exact, within 1, 2 and 3 subclass steps) for each method |
| `e1_variants_per_property.csv` | the same, per property |
