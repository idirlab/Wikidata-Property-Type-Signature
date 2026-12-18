# paper_numbers

Counts, tables and LaTeX macros used in the paper, and the SPARQL outputs they are computed from.

## Files

| File | Contents | Source |
|---|---|---|
| `wikibaseitem_properties.csv` | all WikibaseItem properties with flags for subject type and value type constraints (1,796 rows) | SPARQL query 1, 2026-12-07 |
| `paper_numbers.sql` | computes the funnel and constraint counts and writes the macros | this folder |
| `paper_numbers.tex` | `\newcommand\raw...` macros included by the paper | output of `paper_numbers.sql` |

`editor_constraints_labels.csv` (the editor-declared classes, from query 2 below) is not in this folder. It is in `Experiments/Intrinsic_Eval/`.

## Reproduce

Run from the project root (the folder that contains `data/`, `type_system_result/` and `paper_numbers/`), after `select_canonical.py --alpha 0.85` has finished:

    duckdb < paper_numbers/paper_numbers.sql

- Use the DuckDB command-line tool, version 1.4.3. The Python library cannot run the `.output` commands in the script.
- The script opens the Wikidata database read-only; the database path is set in its first statement. Runtime is a minute or two.
- Inputs: `data/output_P*/pairs_P*.json`, `type_system_result/alpha_0.85/summary.csv`, `paper_numbers/wikibaseitem_properties.csv`, and the tables `property_triple_counts` and `property_stats` in the database.
- Output: the funnel and constraint tables are printed, and `paper_numbers.tex` is written.

## Snapshots

| Source | Date | Used for |
|---|---|---|
| Wikidata truthy dump in DuckDB | May 2026 | triples, which properties have data, all inference results |
| Wikidata SPARQL endpoint (query.wikidata.org) | 7 December 2026 | property list, editor constraints |

## Results (run of 2026-12-07)

### Funnel

| Step | Meaning | Count | Macro |
|---|---|---|---|
| A | WikibaseItem properties (SPARQL) | 1,796 | `\rawWikibaseItemProps` |
| A − B | no truthy triples in the dump (qualifier-only, created after the dump, or unused) | 130 | `\rawQualifierOnlyProps` |
| B | in the dump (applicable) | 1,666 | derived |
| B − C | in the dump but not processed | 0 | `\rawNotProcessedProps` |
| C | processed by inference | 1,666 | |
| D | with a signature | 1,512 | `\rawInferredProps` |
| E | no pair reaches τ = 0.5 | 154 | derived |
| E1 | of E: a side is less than 50% typed (from `property_stats`) | 101 | `\rawNoSigUntyped` |
| E2 | of E: both sides at least 50% typed, usage too varied | 53 | `\rawNoSigHeterogeneous` |
| T | truthy triples of WikibaseItem properties | 869,355,289 | `\nWikibaseItemTriplesMillion` (869) |

### Editor constraints

Counts over all 1,796 properties. "With signature" means the property is also in row D.

| Constraint | All | With signature | Macro |
|---|---|---|---|
| subject type and value type | 918 | 835 | `\rawConstrBoth`, `\rawInferredBothConstr` |
| subject type only | 334 | 254 | `\rawConstrSubjOnly` |
| value type only | 281 | 229 | `\rawConstrValOnly` |
| neither | 263 | 194 | derived, `\rawInferredNoConstr` |

The 835 properties with both constraints and a signature are the population of the editor-agreement evaluation. 194 properties have a signature and no type constraint.

### Other numbers from the SPARQL files (not macros yet)

- 14,116 properties in total; 12.7% are WikibaseItem and 76.3% are ExternalId.
- The median number of classes listed per constraint is 2. 826 of 1,259 subject type constraints and 637 of 1,200 value type constraints list more than one class.

## Limitations of the constraint data

- Query 2 does not exclude deprecated constraints, so its totals can differ slightly from the flags in query 1, which do.
- Query 2 records the classes (qualifier P2308) but not the relation (P2309: instance of, subclass of, or instance or subclass of). The evaluation compares signatures with the listed classes only.

## SPARQL queries

Run at https://query.wikidata.org on 2026-12-07, Download as CSV.

### Query 1: `wikibaseitem_properties.csv`

Every WikibaseItem property, with whether it has an active (non-deprecated) subject type constraint (Q21503250) and value type constraint (Q21510865).

    SELECT ?property ?label ?hasSubjectType ?hasValueType WHERE {
      ?p a wikibase:Property ; wikibase:propertyType wikibase:WikibaseItem .
      BIND(STRAFTER(STR(?p), "entity/") AS ?property)
      BIND(EXISTS { ?p p:P2302 ?s1 . ?s1 ps:P2302 wd:Q21503250 .
                    ?s1 wikibase:rank ?r1 . FILTER(?r1 != wikibase:DeprecatedRank) } AS ?hasSubjectType)
      BIND(EXISTS { ?p p:P2302 ?s2 . ?s2 ps:P2302 wd:Q21510865 .
                    ?s2 wikibase:rank ?r2 . FILTER(?r2 != wikibase:DeprecatedRank) } AS ?hasValueType)
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". ?p rdfs:label ?label . }
    }

### Query 2: `editor_constraints_labels.csv` (saved in `Experiments/Intrinsic_Eval/`)

The classes (qualifier P2308) listed in each subject type and value type constraint.

    SELECT ?property ?side ?class_qid ?class_label WHERE {
      ?p wikibase:propertyType wikibase:WikibaseItem .
      ?p p:P2302 ?st .
      ?st ps:P2302 ?ctype .
      VALUES (?ctype ?side) { (wd:Q21503250 "subject") (wd:Q21510865 "object") }
      ?st pq:P2308 ?cls .
      BIND(STRAFTER(STR(?p),   "entity/") AS ?property)
      BIND(STRAFTER(STR(?cls), "entity/") AS ?class_qid)
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". ?cls rdfs:label ?class_label . }
    }

## What `paper_numbers.sql` does

1. Attaches the Wikidata database read-only.
2. Loads `wikibaseitem_properties.csv` and labels each property as both, subject only, value only or neither.
3. Marks the properties with at least one truthy triple (`property_triple_counts`).
4. Marks the properties that were processed (`data/output_P*/pairs_P*.json` exists).
5. Marks the properties with a signature (`type_system_result/alpha_0.85/summary.csv`, status ok).
6. Joins the typed percentages from `property_stats`. These are distinct-entity counts and are not affected by the known inflation of `property_stats.triple_count`.
7. Prints the funnel, the constraint table, the B − C list (expected empty) and the list of non-WikibaseItem properties.
8. Writes `paper_numbers.tex`.
