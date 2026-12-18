#!/usr/bin/env python3
"""
build_closure.py -- build the P279 closure tables in the Wikidata DuckDB database.

Run it after load_db.sql has created p31 and p279:

    python3 build_closure.py --db wikidata.duckdb

It adds three tables to the database:

  p279_closure           class, ancestor, min_depth   every ancestor of every class and the
                                                      shortest number of P279 steps; no step limit;
                                                      every class reaches Q35120 (entity)
  p279_root_attachments  class, superclass, reason    the extra edges to Q35120 (see below)
  p279_closure_levels    level, new_pairs             number of new pairs found at each step count

Method
  1. Take the distinct (class, superclass) edges of p279.
  2. Pass A: every class (seen in p31.type, p279.class or p279.superclass) that has no
     P279 statement is attached to Q35120.
  3. Compute the closure one step count at a time. A pair is added when it is first found,
     so min_depth is the shortest distance, and cycles end by themselves.
  4. Pass B: a class that still has no path to Q35120 is in, or below, a cycle with no exit.
     One member of every such cycle (the smallest id, string order) is attached to Q35120;
     every class that reaches it gets a row to Q35120 with depth = shortest distance to
     the attached class + 1.
  5. Remove rows where a class is its own ancestor, write the tables sorted, create indexes.

Use --suffix to build next to an existing closure (tables get the suffix) and --compare to
compare the result with an existing table.
"""
import argparse
import sys
import time

import duckdb

ROOT = "Q35120"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def one(con, sql):
    return con.execute(sql).fetchone()[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="DuckDB file with the tables p31 and p279")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--memory", default="40GB", help="DuckDB memory_limit")
    ap.add_argument("--tmp", default="duckdb_tmp", help="DuckDB temp_directory")
    ap.add_argument("--suffix", default="", help="added to the names of the three tables, e.g. _rebuilt")
    ap.add_argument("--compare", default=None, metavar="TABLE",
                    help="existing closure table to compare with (e.g. p279_closure)")
    ap.add_argument("--max-levels", type=int, default=200)
    args = ap.parse_args()

    con = duckdb.connect(args.db)
    con.execute(f"SET memory_limit='{args.memory}'")
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET temp_directory='{args.tmp}'")
    con.execute("SET preserve_insertion_order=false")

    T_CLOSURE = "p279_closure" + args.suffix
    T_ATTACH = "p279_root_attachments" + args.suffix
    T_LEVELS = "p279_closure_levels" + args.suffix
    for t in (T_CLOSURE, T_ATTACH, T_LEVELS):
        if one(con, f"SELECT count(*) FROM information_schema.tables WHERE table_name = '{t}'"):
            sys.exit(f"table {t} already exists; use --suffix or drop it first")

    # work tables (dropped at the end)
    for t in ("w_edges", "w_classes", "w_attach", "w_all_edges", "w_cl", "w_front", "w_new"):
        con.execute(f"DROP TABLE IF EXISTS {t}")

    log("distinct edges and classes")
    con.execute("CREATE TABLE w_edges AS SELECT DISTINCT class, superclass FROM p279")
    con.execute("""
        CREATE TABLE w_classes AS
        SELECT type AS c FROM p31 UNION
        SELECT class FROM p279 UNION
        SELECT superclass FROM p279""")
    n_edges = one(con, "SELECT count(*) FROM w_edges")
    n_classes = one(con, "SELECT count(*) FROM w_classes")
    log(f"{n_edges:,} edges, {n_classes:,} classes")

    log("pass A: classes with no P279 statement")
    con.execute(f"""
        CREATE TABLE w_attach AS
        SELECT c AS class, '{ROOT}' AS superclass, 'no_p279_statement' AS reason
        FROM w_classes
        WHERE c <> '{ROOT}' AND c NOT IN (SELECT class FROM w_edges)""")
    log(f"{one(con, 'SELECT count(*) FROM w_attach'):,} attached")

    con.execute("""
        CREATE TABLE w_all_edges AS
        SELECT class, superclass FROM w_edges
        UNION
        SELECT class, superclass FROM w_attach""")
    con.execute("CREATE INDEX w_all_edges_class ON w_all_edges(class)")

    # --- closure, one step count at a time -------------------------------------------------
    con.execute("CREATE TABLE w_cl (class VARCHAR, ancestor VARCHAR, min_depth INTEGER)")
    con.execute("CREATE TABLE w_front (class VARCHAR, ancestor VARCHAR)")
    con.execute("INSERT INTO w_cl SELECT class, superclass, 1 FROM w_all_edges")
    con.execute("INSERT INTO w_front SELECT class, superclass FROM w_all_edges")
    levels = [(1, one(con, "SELECT count(*) FROM w_cl"))]
    log(f"level 1: {levels[0][1]:,} pairs")

    def extend(level):
        """new pairs at step count `level`, from the pairs found at level - 1"""
        con.execute("DROP TABLE IF EXISTS w_new")
        con.execute(f"""
            CREATE TABLE w_new AS
            SELECT DISTINCT f.class AS class, e.superclass AS ancestor
            FROM w_front f
            JOIN w_all_edges e ON e.class = f.ancestor
            WHERE NOT EXISTS (SELECT 1 FROM w_cl c
                              WHERE c.class = f.class AND c.ancestor = e.superclass)""")
        n = one(con, "SELECT count(*) FROM w_new")
        if n:
            con.execute(f"INSERT INTO w_cl SELECT class, ancestor, {level} FROM w_new")
            con.execute("DELETE FROM w_front")
            con.execute("INSERT INTO w_front SELECT class, ancestor FROM w_new")
        return n

    level = 1
    while True:
        level += 1
        if level > args.max_levels:
            sys.exit(f"still finding new pairs at level {args.max_levels}")
        n = extend(level)
        if n == 0:
            break
        levels.append((level, n))
        log(f"level {level}: {n:,} new pairs")
    log(f"converged: no new pairs at level {level}")

    con.execute("CREATE INDEX w_cl_class ON w_cl(class)")
    con.execute("CREATE INDEX w_cl_anc ON w_cl(ancestor)")

    # --- pass B: cycles without exit ---------------------------------------------------------
    log("pass B: classes with no path to the root")
    con.execute(f"""
        CREATE TEMP TABLE w_unrooted AS
        SELECT c FROM w_classes
        WHERE c <> '{ROOT}'
          AND c NOT IN (SELECT class FROM w_cl WHERE ancestor = '{ROOT}')""")
    n_unrooted = one(con, "SELECT count(*) FROM w_unrooted")
    log(f"{n_unrooted:,} classes without a root path")

    # a member of a cycle that has no exit: it is its own ancestor, and every ancestor
    # of it also has it as an ancestor
    con.execute("""
        CREATE TEMP TABLE w_terminal AS
        SELECT u.c
        FROM w_unrooted u
        WHERE EXISTS (SELECT 1 FROM w_cl s WHERE s.class = u.c AND s.ancestor = u.c)
          AND NOT EXISTS (
              SELECT 1 FROM w_cl x
              WHERE x.class = u.c AND x.ancestor <> u.c
                AND NOT EXISTS (SELECT 1 FROM w_cl y WHERE y.class = x.ancestor AND y.ancestor = u.c))""")
    # one member per cycle: the smallest id among the members of the same cycle
    con.execute("""
        CREATE TEMP TABLE w_reps AS
        SELECT t.c
        FROM w_terminal t
        WHERE NOT EXISTS (SELECT 1 FROM w_cl a
                          WHERE a.class = t.c AND a.ancestor < t.c
                            AND a.ancestor IN (SELECT c FROM w_terminal)
                            AND EXISTS (SELECT 1 FROM w_cl b WHERE b.class = a.ancestor AND b.ancestor = t.c))""")
    n_reps = one(con, "SELECT count(*) FROM w_reps")
    log(f"{n_reps:,} cycles without exit")
    con.execute(f"""
        INSERT INTO w_attach
        SELECT c, '{ROOT}', 'cycle_without_exit' FROM w_reps""")

    # rows to the root: the attached class itself (1 step) and every class below it
    # (shortest distance to the attached class + 1); keep the shortest per class
    con.execute(f"""
        INSERT INTO w_cl
        SELECT class, '{ROOT}', min(d) FROM (
            SELECT c AS class, 1 AS d FROM w_reps
            UNION ALL
            SELECT cl.class, cl.min_depth + 1 FROM w_cl cl JOIN w_reps r ON cl.ancestor = r.c
        ) GROUP BY class""")

    still = one(con, f"""
        SELECT count(*) FROM w_classes
        WHERE c <> '{ROOT}' AND c NOT IN (SELECT class FROM w_cl WHERE ancestor = '{ROOT}')""")
    if still:
        sys.exit(f"{still:,} classes still have no path to {ROOT}")

    # --- write the final tables --------------------------------------------------------------
    log("writing tables")
    con.execute(f"""
        CREATE TABLE {T_CLOSURE} AS
        SELECT class, ancestor, min_depth FROM w_cl
        WHERE class <> ancestor
        ORDER BY class, ancestor""")
    con.execute(f"CREATE TABLE {T_ATTACH} AS SELECT * FROM w_attach ORDER BY class")
    con.execute(f"CREATE TABLE {T_LEVELS} (level INTEGER, new_pairs BIGINT)")
    con.executemany(f"INSERT INTO {T_LEVELS} VALUES (?, ?)", levels)
    con.execute(f"CREATE INDEX idx_closure_class{args.suffix} ON {T_CLOSURE}(class)")
    con.execute(f"CREATE INDEX idx_closure_ancestor{args.suffix} ON {T_CLOSURE}(ancestor)")

    # --- checks ------------------------------------------------------------------------------
    log("checks")
    ok = True

    def check(name, bad):
        nonlocal ok
        print(f"  {'PASS' if bad == 0 else 'FAIL'}  {name}" + ("" if bad == 0 else f"  ({bad:,})"))
        ok = ok and bad == 0

    check("every class has a row to the root",
          one(con, f"SELECT count(*) FROM w_classes WHERE c <> '{ROOT}' AND c NOT IN "
                   f"(SELECT class FROM {T_CLOSURE} WHERE ancestor = '{ROOT}')"))
    check("no class is its own ancestor",
          one(con, f"SELECT count(*) FROM {T_CLOSURE} WHERE class = ancestor"))
    check("every distinct non-self edge is a distance-1 row",
          one(con, f"""SELECT count(*) FROM w_edges e WHERE e.class <> e.superclass AND NOT EXISTS
                       (SELECT 1 FROM {T_CLOSURE} c WHERE c.class = e.class AND c.ancestor = e.superclass
                        AND c.min_depth = 1)"""))
    check("no duplicate (class, ancestor) rows",
          one(con, f"SELECT count(*) FROM (SELECT class, ancestor FROM {T_CLOSURE} "
                   f"GROUP BY class, ancestor HAVING count(*) > 1)"))
    print(f"  rows: {one(con, f'SELECT count(*) FROM {T_CLOSURE}'):,}   "
          f"max min_depth: {one(con, f'SELECT max(min_depth) FROM {T_CLOSURE}')}   "
          f"attachments: {one(con, f'SELECT count(*) FROM {T_ATTACH}'):,}")

    if args.compare:
        a = one(con, f"SELECT count(*) FROM (SELECT class, ancestor, min_depth FROM {T_CLOSURE} "
                     f"EXCEPT SELECT class, ancestor, min_depth FROM {args.compare})")
        b = one(con, f"SELECT count(*) FROM (SELECT class, ancestor, min_depth FROM {args.compare} "
                     f"EXCEPT SELECT class, ancestor, min_depth FROM {T_CLOSURE})")
        print(f"  compare with {args.compare}: {a:,} rows only here, {b:,} rows only there")
        ok = ok and a == 0 and b == 0

    for t in ("w_edges", "w_classes", "w_attach", "w_all_edges", "w_cl", "w_front", "w_new"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    con.execute("CHECKPOINT")
    log("done" if ok else "done, with failed checks")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
