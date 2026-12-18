# Wikidata DuckDB database

`wikidata.duckdb` is the local Wikidata copy that `wikidata_inference.py` reads. It is built from a Wikidata RDF N-Triples dump of May 2026.

| | |
|---|---|
| File | `wikidata.duckdb` |
| Engine | DuckDB 1.4.3 |
| Size | about 468 GiB |

This folder holds everything needed to build it from a dump: `run_single_pass.sh`, `load_db.sql` and `build_closure.py`. The steps are at the end.

## What it contains

Only **truthy** statements whose **value is another item** (item → property → item) are kept. Statements with literal values (dates, strings, quantities, coordinates, external ids), non-English labels and non-truthy ranks are not in the database. A property's row count here is therefore its item-valued truthy count, not Wikidata's total. Example: P36 (capital) has 132,225 rows.

Items are stored as bare ids (`Q42`) and properties as `P31`. All columns are VARCHAR except `min_depth` (INTEGER).

## Tables used by the pipeline

| Table | Rows | Columns | Meaning |
|---|---:|---|---|
| `direct_truth` | 869,379,505 | subject, property, object | the fact table: Q → P → Q |
| `p31` | 123,300,944 | entity, type | the P31 rows of `direct_truth` |
| `p279` | 5,176,504 | class, superclass | the P279 rows of `direct_truth` |
| `p279_closure` | 141,330,704 | class, ancestor, min_depth | every ancestor of every class and the shortest P279 distance; every class reaches Q35120 (entity) |
| `entity_names` | 91,844,323 | entity, name | English labels of items |
| `property_names` | 13,446 | property, name | English labels of properties |
| `property_triple_counts` | 1,672 | property, property_name, triple_count | row count of each property in `direct_truth` |

The database also holds `p279_root_attachments`, `p279_closure_levels`, and tables made from the statement nodes, qualifiers and descriptions (`eps`, `statement_value`, `qualifier`, `entity_descriptions`, `property_descriptions`). The pipeline does not use them.

## The class hierarchy

Q35120 ("entity") is the root and has no parent. In Wikidata many classes have no P279 statement, and some P279 cycles have no exit, so these classes would have no path to the root. For them, `p279_root_attachments` (23,681 rows) records one extra edge to Q35120 each; no edge between two real classes is invented. `p279_closure` is built from `p279` plus these edges, with no limit on the number of steps, so `min_depth` is the shortest distance to an ancestor (largest value: 24). The depth of a class used in the paper is its `min_depth` to Q35120.

## Known issues

- **Bad objects.** 24,193 rows of `direct_truth` have a malformed object (for example `/Q3303`). They belong to four properties: P973 (14,968), P625 (9,195), P2888 (19) and P1709 (11). The pipeline keeps only objects that are item ids.
- **Duplicates.** `direct_truth` has 1,909,555 rows beyond the distinct (subject, property, object) triples, and `p31` and `p279` inherit them. Counts here are row counts.
- **Labels.** Escape sequences in labels were not decoded. Some classes have no English label.
- **`property_stats.triple_count` is wrong** (inflated by a double join). Use `property_triple_counts`.
- **No constraints.** The schema has no keys, so none of the above is prevented by the database.

## Working with it

- Open it read-only for inspection: `duckdb -readonly wikidata.duckdb`. Only one process can hold it open for writing, and a read-write open fails while any other process has it open.
- Row order in the tables is not defined, so a `LIMIT` without `ORDER BY` is not repeatable. The pipeline reads the first N rows it gets, so runs with a cap below a property's size can differ between rebuilds.

## How to build it

Disk space: the uncompressed dump is about 3 TB, the `.nt` files written from it about 190 GB, and the database about 470 GiB. The dump can be deleted once the `.nt` files exist, and the `.nt` files once the database is loaded. Use DuckDB 1.4.3 (`pip install duckdb==1.4.3` and the matching command-line `duckdb`). Run everything in one folder that holds the three scripts.

**0. Download the dump.** The pipeline reads the full RDF dump in N-Triples format (not the truthy dump, because it needs the statement nodes) from `https://dumps.wikimedia.org/wikidatawiki/entities/`, file `latest-all.nt.gz`. Dumps are replaced over time, so the dump of May 2026 used here may no longer be listed.

    mkdir Full_Wikidata_Dump && cd Full_Wikidata_Dump
    wget -c https://dumps.wikimedia.org/wikidatawiki/entities/latest-all.nt.gz
    sha256sum latest-all.nt.gz > latest-all.nt.gz.sha256
    gunzip -k latest-all.nt.gz                                   # a few hours; pigz -dk is faster
    mv latest-all.nt wikidata_latest
    cd ..

**1. Convert the dump to eight `.nt` files** (about 6 hours). Edit `INPUT` and the `cd` line at the top of `run_single_pass.sh` so they point to the file above and to your output folder, then run:

    bash run_single_pass.sh

The script reads the dump once with awk and writes tab-separated files. The first matching rule wins and everything else is dropped:

| File | Keeps |
|---|---|
| `direct_truth.nt` | `entity/Q` · `prop/direct/P` (not `normalized`) · `entity/Q`: subject, property, object |
| `statement_value.nt` | `entity/statement/Q` · `prop/statement/P` · `entity/Q`: statement id, property, object |
| `qualifier.nt` | `entity/statement/Q` · `prop/qualifier/P` · `entity/Q`: statement id, property, object |
| `eps.nt` | `entity/Q` · `prop/P` · statement id: item, property, statement id |
| `entity_names.nt`, `entity_descriptions.nt` | English labels and descriptions of items |
| `property_names.nt`, `property_descriptions.nt` | English labels and descriptions of properties |

It also writes a log, `timing_log_full.txt`, with the line counts.

**2. Load the `.nt` files into DuckDB** and create `p31`, `p279` and `property_triple_counts`. This uses `memory_limit = 85GB`, `threads = 16` and `preserve_insertion_order = false`; change them at the top of `load_db.sql` for your machine. Run it in the folder that holds the `.nt` files:

    duckdb wikidata.duckdb < load_db.sql

The pipeline reads only `direct_truth`, `p31`, `p279`, `p279_closure`, `entity_names`, `property_names` and `property_triple_counts`. To save disk space, delete the `CREATE TABLE` statements for `statement_value`, `qualifier`, `eps`, `entity_descriptions` and `property_descriptions` from `load_db.sql`.

**3. Build the class closure.** No other process may have the database open.

    python3 build_closure.py --db wikidata.duckdb --threads 8 --memory 40GB --tmp duckdb_tmp

This adds `p279_closure`, `p279_root_attachments` and `p279_closure_levels` (see "The class hierarchy" above) and runs a few checks at the end.

To build next to an existing closure and compare, give the new tables a suffix and the table to compare with. It reports how many rows exist only on one side; both counts should be 0.

    python3 build_closure.py --db wikidata.duckdb --suffix _rebuilt --compare p279_closure

**4. Check.**

    duckdb -readonly wikidata.duckdb "SELECT count(*) FROM direct_truth; SELECT count(*) FROM p279_closure;"

The database used in the paper has 869,379,505 rows in `direct_truth` and 141,330,704 rows in `p279_closure`. A different dump gives different counts.
