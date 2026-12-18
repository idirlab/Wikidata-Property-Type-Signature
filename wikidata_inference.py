#!/usr/bin/env python3
###############################################################################
# WIKIDATA JOINT PAIRWISE TYPE INFERENCE  --  v3.4
#
# What changed from v3.3
#   1. Per-side class filter counts TRIPLES, not distinct entities.
#      A class is kept on a side iff the share of triples whose subject
#      (object) reaches it is >= --floor. Because a pair never covers more
#      triples than either of its classes, this filter is lossless: the
#      candidate set equals "every pair with jcov >= floor".
#      `--filter entity` reproduces v3.3 exactly (for comparison only).
#   2. Speed and RAM.
#      - P31, the P279 closure, P279 edges and class labels are loaded ONCE
#        into integer numpy files under --cache-dir and memory-mapped, so
#        every worker shares them (no per-property scans of 123M/141M rows).
#      - jcov, pair_dc_count and per-side coverages are sparse matrix
#        products over (subject signature, object signature) combinations,
#        not Python loops over sets of triple indices.
#      - Many properties run in parallel (--workers), largest first.
#      - No checkpoint pickles, no printed trees, no convergence mode.
#   3. Cleaner JSON. Scoring defaults (default_weights, score_weights,
#      default_alpha, ...) are gone: selection lives in select_canonical.py.
#      Hierarchy nodes carry both triple_coverage and entity_coverage;
#      `coverage` is the triple-based one the method uses.
#
# Unchanged on purpose
#   - Triples: the first --triples rows the database returns (default 10M),
#     duplicates included; triples with an untyped side stay in T.
#   - Ancestors and depth (shortest path to Q35120) from p279_closure.
#   - jcov, cov_l/cov_r, pair_dc_count, depth_norm, lift, p_r_given_l,
#     p_l_given_r, top_dc_pair, jcov_top1_share/top3_share: same definitions.
#   - Output folder data/output_<PID>/ and file names; candidate field names.
#
# Usage
#   python3 wikidata_inference.py -p P69                   # one property
#   python3 wikidata_inference.py -p P69 -p P19 --workers 2
#   python3 wikidata_inference.py --all --workers 12       # everything, largest first
#   python3 wikidata_inference.py --all --workers 12 --skip-done   # resume after a crash
# The first run builds --cache-dir (a few minutes); later runs reuse it.
###############################################################################

import argparse
import csv
import json
import multiprocessing as mp
import os
import sys
import time
import traceback
from datetime import datetime, timezone

import numpy as np
import scipy.sparse as sp

try:
    import orjson  # optional, ~5x faster JSON writing
except ImportError:  # pragma: no cover
    orjson = None

VERSION = "3.4"
ROOT = 35120                        # Q35120 "entity"
ROOT_Q = "Q35120"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(SCRIPT_DIR, "data")

# Shared, memory-mapped tables (set in the parent before forking workers).
G = {}
ARGS = None


# ══════════════════════════════════════════════════════════════════════════════
# Small helpers
# ══════════════════════════════════════════════════════════════════════════════

def qs(i):
    return f"Q{int(i)}"


def dump_json(path, obj):
    tmp = path + ".tmp"
    if orjson is not None:
        with open(tmp, "wb") as f:
            f.write(orjson.dumps(obj, option=orjson.OPT_SERIALIZE_NUMPY))
    else:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def gather(starts, ends):
    """Flat indices of the ranges [starts[i], ends[i]), and each range's length."""
    starts = np.asarray(starts, dtype=np.int64)
    lens = np.asarray(ends, dtype=np.int64) - starts
    tot = int(lens.sum())
    if tot == 0:
        return np.empty(0, np.int64), lens
    offs = np.cumsum(lens) - lens
    return np.repeat(starts - offs, lens) + np.arange(tot, dtype=np.int64), lens


def csc_col_bool(m, j, n_extra=0):
    """Dense boolean column j of a CSC matrix, optionally with False padding at the end."""
    out = np.zeros(m.shape[0] + n_extra, bool)
    out[m.indices[m.indptr[j]:m.indptr[j + 1]]] = True
    return out


def connect(db, threads, mem):
    import duckdb
    con = duckdb.connect(db, read_only=True)
    con.execute(f"SET threads = {int(threads)}")
    con.execute(f"SET memory_limit = '{mem}'")
    con.execute("SET preserve_insertion_order = true")
    return con


def rss_gb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 2**20
    except OSError:
        pass
    return -1.0


# ══════════════════════════════════════════════════════════════════════════════
# Shared cache: built once, memory-mapped by every worker
# ══════════════════════════════════════════════════════════════════════════════

CACHE_FILES = ["p31_e", "p31_t", "cl_cls", "cl_ptr", "cl_anc", "rd_cls", "rd_dep",
               "ed_cls", "ed_sup", "lab_id", "lab_off", "lab_blob"]
QID_SQL = "regexp_full_match({c}, 'Q[0-9]+')"
QINT = "CAST(substr({c}, 2) AS INTEGER)"


def _fetch_int_pairs(con, sql, params=()):
    res = con.execute(sql, list(params)).fetchnumpy()
    return [np.ascontiguousarray(res[k]).astype(np.int32, copy=False) for k in res]


def build_cache(db, cache_dir, log):
    os.makedirs(cache_dir, exist_ok=True)
    con = connect(db, threads=os.environ.get("DUCKDB_THREADS", "16"),
                  mem=os.environ.get("DUCKDB_MEMORY_LIMIT", "60GB"))
    t0 = time.time()

    log("  [cache] P31 ...")
    e, t = _fetch_int_pairs(con, f"""
        SELECT {QINT.format(c='entity')} AS e, {QINT.format(c='type')} AS t FROM p31
        WHERE {QID_SQL.format(c='entity')} AND {QID_SQL.format(c='type')}""")
    key = np.unique((e.astype(np.int64) << 32) | t.astype(np.int64))   # distinct, sorted by (e, t)
    np.save(os.path.join(cache_dir, "p31_e.npy"), (key >> 32).astype(np.int32))
    np.save(os.path.join(cache_dir, "p31_t.npy"), (key & 0xFFFFFFFF).astype(np.int32))
    del e, t, key
    log(f"  [cache] P31 done ({time.time() - t0:.0f}s)")

    log("  [cache] P279 closure ...")
    res = con.execute(f"""
        SELECT {QINT.format(c='class')} AS c, {QINT.format(c='ancestor')} AS a,
               CAST(min_depth AS INTEGER) AS d
        FROM p279_closure
        WHERE {QID_SQL.format(c='class')} AND {QID_SQL.format(c='ancestor')}""").fetchnumpy()
    c = res["c"].astype(np.int32); a = res["a"].astype(np.int32); d = res["d"].astype(np.int32)
    del res
    order = np.lexsort((a, c))
    c, a, d = c[order], a[order], d[order]
    cls_u, start = np.unique(c, return_index=True)
    ptr = np.append(start, len(c)).astype(np.int64)
    np.save(os.path.join(cache_dir, "cl_cls.npy"), cls_u.astype(np.int32))
    np.save(os.path.join(cache_dir, "cl_ptr.npy"), ptr)
    np.save(os.path.join(cache_dir, "cl_anc.npy"), a)
    at_root = a == ROOT
    np.save(os.path.join(cache_dir, "rd_cls.npy"), c[at_root])       # sorted, one row per class
    np.save(os.path.join(cache_dir, "rd_dep.npy"), d[at_root].astype(np.int16))
    class_ids = np.union1d(cls_u, np.unique(a))
    del c, a, d, order, at_root
    log(f"  [cache] closure done ({time.time() - t0:.0f}s)")

    log("  [cache] P279 edges ...")
    ec, es = _fetch_int_pairs(con, f"""
        SELECT {QINT.format(c='class')} AS c, {QINT.format(c='superclass')} AS s FROM p279
        WHERE {QID_SQL.format(c='class')} AND {QID_SQL.format(c='superclass')}""")
    key = np.unique((ec.astype(np.int64) << 32) | es.astype(np.int64))
    np.save(os.path.join(cache_dir, "ed_cls.npy"), (key >> 32).astype(np.int32))
    np.save(os.path.join(cache_dir, "ed_sup.npy"), (key & 0xFFFFFFFF).astype(np.int32))
    del ec, es, key

    log("  [cache] class labels ...")
    p31t = np.load(os.path.join(cache_dir, "p31_t.npy"), mmap_mode="r")
    class_ids = np.union1d(class_ids, np.unique(p31t))
    class_ids = np.union1d(class_ids, [ROOT]).astype(np.int32)
    con.execute("CREATE TEMP TABLE cls_ids (e VARCHAR)")
    con.execute("INSERT INTO cls_ids SELECT 'Q' || CAST(x AS VARCHAR) FROM (SELECT unnest(?) AS x)",
                [class_ids.tolist()])
    rows = con.execute("""SELECT n.entity, n.name FROM entity_names n
                          JOIN cls_ids c ON n.entity = c.e""").fetchall()
    best = {}
    for ent, name in rows:                 # first label per entity, like a dict update
        best.setdefault(int(ent[1:]), name)
    ids = np.array(sorted(best), dtype=np.int32)
    blobs = [best[i].encode("utf-8") for i in ids.tolist()]
    off = np.zeros(len(blobs) + 1, dtype=np.int64)
    off[1:] = np.cumsum([len(b) for b in blobs])
    np.save(os.path.join(cache_dir, "lab_id.npy"), ids)
    np.save(os.path.join(cache_dir, "lab_off.npy"), off)
    np.save(os.path.join(cache_dir, "lab_blob.npy"), np.frombuffer(b"".join(blobs), dtype=np.uint8))

    meta = {"db": db, "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n_p31": int(len(p31t)), "n_closure": int(ptr[-1]), "n_classes_labelled": int(len(ids)),
            "version": VERSION}
    with open(os.path.join(cache_dir, "meta.json"), "w") as f:
        json.dump(meta, f, indent=2)
    con.close()
    log(f"  [cache] built in {time.time() - t0:.0f}s -> {cache_dir}")


def load_cache(cache_dir):
    for k in CACHE_FILES:
        G[k] = np.load(os.path.join(cache_dir, f"{k}.npy"), mmap_mode="r")
    with open(os.path.join(cache_dir, "meta.json")) as f:
        G["meta"] = json.load(f)
    eu, ei = np.unique(np.asarray(G["ed_cls"]), return_index=True)   # ed_cls is sorted
    G["ed_u"], G["ed_ptr"] = eu, np.append(ei, len(G["ed_cls"])).astype(np.int64)


def class_label(i):
    ids = G["lab_id"]
    k = int(np.searchsorted(ids, i))
    if k < len(ids) and int(ids[k]) == int(i):
        a, b = int(G["lab_off"][k]), int(G["lab_off"][k + 1])
        return bytes(G["lab_blob"][a:b]).decode("utf-8")
    return None


def lookup_ranges(sorted_keys, ptr, ids):
    """For ids, the [start, end) row ranges in a CSR-style table (empty if absent)."""
    k = np.searchsorted(sorted_keys, ids)
    kc = np.minimum(k, len(sorted_keys) - 1)
    found = (k < len(sorted_keys)) & (np.asarray(sorted_keys)[kc] == ids) if len(sorted_keys) else np.zeros(len(ids), bool)
    starts = np.where(found, np.asarray(ptr)[kc], 0)
    ends = np.where(found, np.asarray(ptr)[np.minimum(kc + 1, len(ptr) - 1)], 0)
    return starts, ends, found


# ══════════════════════════════════════════════════════════════════════════════
# One side (subjects or objects)
# ══════════════════════════════════════════════════════════════════════════════

class Side:
    """Typing, hierarchy and coverage for one side of a property."""

    def __init__(self, ent_ids, ent_of_triple, T):
        p31e, p31t = G["p31_e"], G["p31_t"]
        n = len(ent_ids)
        l = np.searchsorted(p31e, ent_ids, "left")
        r = np.searchsorted(p31e, ent_ids, "right")
        idx, lens = gather(l, r)
        types = np.asarray(p31t[idx], dtype=np.int32)
        starts = np.concatenate([[0], np.cumsum(lens)])

        # signatures: distinct sets of direct classes
        sig_of_ent = np.full(n, -1, dtype=np.int32)
        index, sigs = {}, []
        for i in np.flatnonzero(lens).tolist():
            seg = types[starts[i]:starts[i + 1]]
            key = seg.tobytes()
            sid = index.get(key)
            if sid is None:
                sid = len(sigs)
                index[key] = sid
                sigs.append(seg)
            sig_of_ent[i] = sid
        self.ent_ids, self.sig_of_ent, self.sigs = ent_ids, sig_of_ent, sigs
        nsig = len(sigs)
        self.nsig = nsig
        self.n_typed = int((sig_of_ent >= 0).sum())

        dcs = np.unique(types) if len(types) else np.empty(0, np.int32)
        self.dcs = dcs
        ndc = len(dcs)
        sig_len = np.array([len(s) for s in sigs], dtype=np.int64)
        flat = np.concatenate(sigs) if sigs else np.empty(0, np.int32)
        self.G = sp.csr_matrix((np.ones(len(flat), np.int64),
                                (np.repeat(np.arange(nsig), sig_len), np.searchsorted(dcs, flat))),
                               shape=(nsig, ndc))

        # ancestors of the direct classes (closure, no self rows)
        s0, e0, _ = lookup_ranges(G["cl_cls"], G["cl_ptr"], dcs)
        aidx, alens = gather(s0, e0)
        dc_anc = np.asarray(G["cl_anc"][aidx], dtype=np.int32)
        nodes = np.unique(np.concatenate([dcs, dc_anc, np.array([ROOT], np.int32)]))
        self.nodes = nodes
        nn = len(nodes)
        self.root_col = int(np.searchsorted(nodes, ROOT))
        col = lambda x: np.searchsorted(nodes, x)
        rows = np.concatenate([np.arange(ndc), np.repeat(np.arange(ndc), alens), np.arange(ndc)])
        cols = np.concatenate([col(dcs), col(dc_anc), np.full(ndc, self.root_col)])
        Rdc = sp.csr_matrix((np.ones(len(rows), np.int64), (rows, cols)), shape=(ndc, nn))
        Rdc.sum_duplicates(); Rdc.data[:] = 1
        self.Rdc = Rdc                                   # dc x node: dc reaches node
        self.Rdc_c = Rdc.tocsc()
        self.n_desc = np.diff(self.Rdc_c.indptr)         # direct classes at or below each node
        reach = (self.G @ Rdc).tocsr()
        reach.data[:] = 1
        self.reach = reach                               # sig x node

        # coverage over entities and over triples
        ent_cnt = np.bincount(sig_of_ent[sig_of_ent >= 0], minlength=nsig).astype(np.int64)
        self.sig_of_triple = sig_of_ent[ent_of_triple] if len(ent_of_triple) else np.empty(0, np.int32)
        st = self.sig_of_triple
        tri_cnt = np.bincount(st[st >= 0], minlength=nsig).astype(np.int64)
        self.node_ent = reach.T @ ent_cnt                # entities reaching each node
        self.node_tri = reach.T @ tri_cnt                # triples reaching each node
        self.dc_ent = self.G.T @ ent_cnt                 # entities with each dc as a direct class
        self.ecov = self.node_ent / self.n_typed if self.n_typed else np.zeros(nn)
        self.tcov = self.node_tri / T if T else np.zeros(nn)

        # depth = shortest P279 path to the root, from the closure
        rd_cls, rd_dep = G["rd_cls"], G["rd_dep"]
        k = np.searchsorted(rd_cls, nodes)
        kc = np.minimum(k, max(len(rd_cls) - 1, 0))
        found = (k < len(rd_cls)) & (np.asarray(rd_cls[kc]) == nodes) if len(rd_cls) else np.zeros(len(nodes), bool)
        depth = np.where(found, np.asarray(rd_dep[kc]), 0).astype(np.int64)
        depth[nodes == ROOT] = 0
        self.n_missing_depth = int((~found & (nodes != ROOT)).sum())
        self.depth = depth
        self.max_depth = int(depth.max()) if nn else 0

        # ancestors of every node (for ancestors_map / dominance)
        s2, e2, _ = lookup_ranges(G["cl_cls"], G["cl_ptr"], nodes)
        nidx, nlens = gather(s2, e2)
        self.node_anc_flat = np.asarray(G["cl_anc"][nidx], dtype=np.int32)
        self.node_anc_ptr = np.concatenate([[0], np.cumsum(nlens)])
        self.dc_pos = {int(d): i for i, d in enumerate(dcs.tolist())}

    def col_of(self, q):
        return int(np.searchsorted(self.nodes, q))

    def desc_dcs(self, node_col):
        """Indices (into dcs) of direct classes at or below this node."""
        c = self.Rdc_c
        return c.indices[c.indptr[node_col]:c.indptr[node_col + 1]]

    def in_dc(self, node_col):
        """Boolean over direct classes: at or below this node."""
        m = np.zeros(len(self.dcs), bool)
        m[self.desc_dcs(node_col)] = True
        return m


# ══════════════════════════════════════════════════════════════════════════════
# One property
# ══════════════════════════════════════════════════════════════════════════════

def process_property(pid):
    a = ARGS
    t_start = time.time()
    step = {}
    out_dir = os.path.join(DATA_DIR, f"output_{pid}")
    os.makedirs(out_dir, exist_ok=True)
    con = connect(a.db, a.duckdb_threads, a.duckdb_memory)

    # ── triples ──────────────────────────────────────────────────────────────
    t0 = time.time()
    order_sql = "ORDER BY RANDOM()" if a.random else ""
    res = con.execute(f"""
        SELECT COALESCE(TRY_CAST(substr(subject, 2) AS INTEGER), -1) AS s,
               COALESCE(TRY_CAST(substr(object, 2) AS INTEGER), -1)  AS o
        FROM (SELECT subject, object FROM direct_truth WHERE property = ? {order_sql} LIMIT ?)""",
                      [pid, int(a.triples)]).fetchnumpy()
    s_arr = np.asarray(res["s"], dtype=np.int32)
    o_arr = np.asarray(res["o"], dtype=np.int32)
    del res
    T = len(s_arr)
    step["triples"] = time.time() - t0
    if T == 0:
        con.close()
        return {"pid": pid, "status": "no_triples", "T": 0, "n_candidates": 0,
                "seconds": round(time.time() - t_start, 1), "peak_gb": round(rss_gb(), 2)}

    # ── sides ────────────────────────────────────────────────────────────────
    t0 = time.time()
    su, sinv = np.unique(s_arr, return_inverse=True)
    ou, oinv = np.unique(o_arr, return_inverse=True)
    L = Side(su, sinv, T)
    R = Side(ou, oinv, T)
    step["hierarchies"] = time.time() - t0

    # ── per-side filter ──────────────────────────────────────────────────────
    t0 = time.time()
    fl = a.floor
    covL = L.tcov if a.filter == "triple" else L.ecov
    covR = R.tcov if a.filter == "triple" else R.ecov
    vL = np.flatnonzero(covL >= fl)
    vR = np.flatnonzero(covR >= fl)

    # ── (subject signature, object signature) combinations ──────────────────
    sl, sr = L.sig_of_triple, R.sig_of_triple
    typed = (sl >= 0) & (sr >= 0)
    tri_idx = np.flatnonzero(typed)
    ckey = sl[tri_idx].astype(np.int64) * max(R.nsig, 1) + sr[tri_idx]
    order = np.argsort(ckey, kind="stable")
    ks = ckey[order]
    ucomb, cstart, ccnt = np.unique(ks, return_index=True, return_counts=True)
    cL = (ucomb // max(R.nsig, 1)).astype(np.int64)
    cR = (ucomb % max(R.nsig, 1)).astype(np.int64)
    K = 5
    ex = np.full((len(ucomb), K), -1, dtype=np.int64)
    for j in range(K):
        ok = ccnt > j
        ex[ok, j] = tri_idx[order[cstart[ok] + j]]
    C = sp.csr_matrix((ccnt.astype(np.int64), (cL, cR)), shape=(L.nsig, R.nsig))

    # ── joint counts for every kept (L, R) in two sparse products ───────────
    A = L.reach[:, vL].tocsc()
    B = R.reach[:, vR].tocsc()
    JC = np.asarray((A.T @ C @ B).todense(), dtype=np.int64)          # |vL| x |vR|
    # exact direct-class counts (pair_dc_count): only for kept classes that are DCs
    dcL_cols = np.array([L.dc_pos.get(int(L.nodes[i]), -1) for i in vL], dtype=np.int64)
    dcR_cols = np.array([R.dc_pos.get(int(R.nodes[i]), -1) for i in vR], dtype=np.int64)
    GLc, GRc = L.G.tocsc(), R.G.tocsc()
    PDC = np.zeros_like(JC)
    li, ri = np.flatnonzero(dcL_cols >= 0), np.flatnonzero(dcR_cols >= 0)
    if len(li) and len(ri):
        PDC[np.ix_(li, ri)] = np.asarray(
            (GLc[:, dcL_cols[li]].T @ C @ GRc[:, dcR_cols[ri]]).todense(), dtype=np.int64)

    # direct-class cell counts, sorted like v3.3: (count, dl, dr) descending, QIDs as strings
    D = (L.G.T @ C @ R.G).tocoo()
    dl_rank = np.argsort(np.argsort(np.array([qs(x) for x in L.dcs.tolist()], dtype=object))) if len(L.dcs) else np.empty(0, np.int64)
    dr_rank = np.argsort(np.argsort(np.array([qs(x) for x in R.dcs.tolist()], dtype=object))) if len(R.dcs) else np.empty(0, np.int64)
    dorder = np.lexsort((-dr_rank[D.col], -dl_rank[D.row], -D.data)) if D.nnz else np.empty(0, np.int64)
    Drow, Dcol, Ddat = D.row[dorder], D.col[dorder], D.data[dorder].astype(np.int64)
    step["joint"] = time.time() - t0

    # ── candidates and their per-pair signals ────────────────────────────────
    # Everything per candidate works on small per-class index sets, never on
    # all signature combinations: samples come from a short scan of the first
    # triples, top-3 shares from inclusion-exclusion over the three cells.
    t0 = time.time()
    maxdl, maxdr = max(L.max_depth, 1), max(R.max_depth, 1)
    reachLc, reachRc = L.reach.tocsc(), R.reach.tocsc()
    nsL, nsR = L.nsig, R.nsig
    sl_x = np.where(sl >= 0, sl, nsL).astype(np.int64)      # untyped -> an extra "False" slot
    sr_x = np.where(sr >= 0, sr, nsR).astype(np.int64)
    CI = sp.csr_matrix((np.arange(1, len(ucomb) + 1, dtype=np.int64), (cL, cR)), shape=(nsL, nsR))
    Cr = C.tocsr()
    col_idx_L, col_idx_R = {}, {}

    def sigs_with_dc(side_cache, Gc, dc):
        v = side_cache.get(dc)
        if v is None:
            v = side_cache[dc] = np.sort(Gc.indices[Gc.indptr[dc]:Gc.indptr[dc + 1]]).astype(np.int64)
        return v

    def bilinear(xs, ys):
        """Triples whose subject signature is in xs and object signature in ys."""
        if not len(xs) or not len(ys):
            return 0
        sub = Cr[xs]
        keep = np.isin(sub.indices, ys, assume_unique=False)
        return int(sub.data[keep].sum())

    def union_of_cells(cells):
        """|T_1 ∪ ... ∪ T_k| for direct-class cells (dl, dr), by inclusion-exclusion."""
        from itertools import combinations
        tot = 0
        for r_ in range(1, len(cells) + 1):
            for sub_ in combinations(cells, r_):
                xs = sigs_with_dc(col_idx_L, GLc, sub_[0][0])
                ys = sigs_with_dc(col_idx_R, GRc, sub_[0][1])
                for dl_, dr_ in sub_[1:]:
                    xs = np.intersect1d(xs, sigs_with_dc(col_idx_L, GLc, dl_), assume_unique=True)
                    ys = np.intersect1d(ys, sigs_with_dc(col_idx_R, GRc, dr_), assume_unique=True)
                tot += (-1) ** (r_ + 1) * bilinear(xs, ys)
        return tot

    def first_matches(mask_fn, n_total, want):
        """First `want` positions where mask_fn(lo, hi) is True, scanning in growing chunks."""
        found, lo, step_ = [], 0, 512
        while lo < n_total and len(found) < want:
            hi = min(n_total, lo + step_)
            found.extend((np.flatnonzero(mask_fn(lo, hi)) + lo)[:want - len(found)].tolist())
            lo, step_ = hi, step_ * 2
        return found

    rcache = {}
    cands, needed_ents = [], set()
    n_pruned = 0
    nD = len(Drow)
    for ii, lcol in enumerate(vL.tolist()):
        jrow = JC[ii]
        hit = np.flatnonzero((jrow > 0) & (jrow / T >= fl))
        n_pruned += int(np.sum(np.minimum(L.tcov[lcol], R.tcov[vR]) < fl))
        if not len(hit):
            continue
        l_q = int(L.nodes[lcol])
        reachL_x = csc_col_bool(reachLc, lcol, 1)
        inL_dc = L.in_dc(lcol)
        dcL = int(dcL_cols[ii])
        exactL_x = csc_col_bool(GLc, dcL, 1) if dcL >= 0 else None
        rowsL = sigs_with_dc(col_idx_L, GLc, dcL) if dcL >= 0 else None
        tcl = float(L.tcov[lcol])
        for jj in hit.tolist():
            rcol = int(vR[jj])
            r_q = int(R.nodes[rcol])
            if rcol not in rcache:
                dcR = int(dcR_cols[jj])
                rcache[rcol] = (csc_col_bool(reachRc, rcol, 1),
                                R.in_dc(rcol),
                                csc_col_bool(GRc, dcR, 1) if dcR >= 0 else None)
            reachR_x, inR_dc, exactR_x = rcache[rcol]
            jc = int(JC[ii, jj])
            jcov = jc / T
            pdc = int(PDC[ii, jj])
            tcr = float(R.tcov[rcol])
            assert pdc <= jc and jcov <= min(tcl, tcr) + 1e-9
            if a.check:          # slow self-check over all combinations (tests only)
                cov_c = reachL_x[:-1][cL] & reachR_x[:-1][cR]
                assert int(ccnt[cov_c].sum()) == jc, f"{pid}: jcov mismatch for ({l_q}, {r_q})"

            # top direct-class cells inside this pair (same order as v3.3)
            top_dc_pair, top1, top3 = None, 0.0, 0.0
            if nD and not a.no_extras:
                sel = first_matches(lambda lo, hi: inL_dc[Drow[lo:hi]] & inR_dc[Dcol[lo:hi]], nD, 3)
                if sel:
                    k0 = sel[0]
                    top1 = int(Ddat[k0]) / jc
                    top3 = union_of_cells([(int(Drow[k]), int(Dcol[k])) for k in sel]) / jc
                    dlq, drq = int(L.dcs[Drow[k0]]), int(R.dcs[Dcol[k0]])
                    top_dc_pair = {"l_qid": qs(dlq), "l_label": None, "r_qid": qs(drq), "r_label": None,
                                   "count": int(Ddat[k0]), "share": top1}

            # sample triples: exact (both classes asserted directly) and via descendants
            exact_on = exactL_x is not None and exactR_x is not None
            ex_exact = []
            if exact_on and pdc > 0 and not a.no_extras:
                sub = CI[rowsL]
                cids = sub.data[exactR_x[:-1][sub.indices]] - 1
                e_ = np.sort(ex[cids].ravel()); ex_exact = e_[e_ >= 0][:K].tolist()
            n_desc = jc - (pdc if exact_on else 0)
            ex_desc = []
            if n_desc > 0 and not a.no_extras:
                if exact_on:
                    mfn = lambda lo, hi: (reachL_x[sl_x[lo:hi]] & reachR_x[sr_x[lo:hi]]
                                          & ~(exactL_x[sl_x[lo:hi]] & exactR_x[sr_x[lo:hi]]))
                else:
                    mfn = lambda lo, hi: reachL_x[sl_x[lo:hi]] & reachR_x[sr_x[lo:hi]]
                ex_desc = first_matches(mfn, T, K)
            for t_i in ex_exact + ex_desc:
                needed_ents.add(int(s_arr[t_i])); needed_ents.add(int(o_arr[t_i]))

            lift_raw = jcov / (tcl * tcr) if tcl > 0 and tcr > 0 else 0.0
            dl_, dr_ = int(L.depth[lcol]), int(R.depth[rcol])
            cands.append({
                "l_qid": qs(l_q), "l_label": None, "r_qid": qs(r_q), "r_label": None,
                "jc": jc, "jcov": jcov,
                "pair_dc_count": pdc, "pair_dc_ratio": pdc / T,
                "depth_l": dl_, "depth_r": dr_,
                "depth_norm": (dl_ / maxdl + dr_ / maxdr) / 2,
                "cov_l": tcl, "cov_r": tcr,
                "n_desc_dcs_l": int(L.n_desc[lcol]), "n_desc_dcs_r": int(R.n_desc[rcol]),
                "n_entities_direct_l": int(L.dc_ent[L.dc_pos[l_q]]) if l_q in L.dc_pos else 0,
                "n_entities_covered_l": int(L.node_ent[lcol]),
                "n_entities_direct_r": int(R.dc_ent[R.dc_pos[r_q]]) if r_q in R.dc_pos else 0,
                "n_entities_covered_r": int(R.node_ent[rcol]),
                "lift_raw": lift_raw, "lift_norm": lift_raw / (1.0 + lift_raw),
                "p_r_given_l": jcov / tcl if tcl > 0 else 0.0,
                "p_l_given_r": jcov / tcr if tcr > 0 else 0.0,
                "top_dc_pair": top_dc_pair,
                "jcov_top1_share": top1, "jcov_top3_share": top3,
                "_ex": ex_exact, "_exd": ex_desc,
            })
        if a.progress and (ii + 1) % 50 == 0:
            print(f"    [{pid}] {ii + 1}/{len(vL)} subject classes, {len(cands):,} candidates "
                  f"({time.time() - t0:.0f}s)", flush=True)
    cands.sort(key=lambda c: (-c["jcov"], c["l_qid"], c["r_qid"]))
    step["candidates"] = time.time() - t0

    # ── labels: classes from the cache, sample entities from the database ───
    t0 = time.time()
    first50 = list(range(min(50, T)))
    for t_i in first50:
        needed_ents.add(int(s_arr[t_i])); needed_ents.add(int(o_arr[t_i]))
    needed_ents.discard(-1)
    ent_lab = {}
    if needed_ents:
        lst = [qs(x) for x in needed_ents]
        con.execute("CREATE OR REPLACE TEMP TABLE need (e VARCHAR)")
        con.execute("INSERT INTO need SELECT unnest(?)", [lst])
        for e_, n_ in con.execute("SELECT n.entity, n.name FROM entity_names n JOIN need ON n.entity = need.e").fetchall():
            ent_lab.setdefault(e_, n_)
    con.close()
    lab_cache = {}

    def N(qid_int):
        q = qs(qid_int)
        if q in ent_lab:
            return ent_lab[q]
        if qid_int not in lab_cache:
            lab_cache[qid_int] = class_label(qid_int)
        return lab_cache[qid_int] if lab_cache[qid_int] is not None else q

    def tri(t_i):
        s, o = int(s_arr[t_i]), int(o_arr[t_i])
        return {"s_qid": qs(s) if s >= 0 else None, "s_label": N(s) if s >= 0 else None,
                "o_qid": qs(o) if o >= 0 else None, "o_label": N(o) if o >= 0 else None}

    for c in cands:
        c["l_label"] = N(int(c["l_qid"][1:])); c["r_label"] = N(int(c["r_qid"][1:]))
        if c["top_dc_pair"]:
            c["top_dc_pair"]["l_label"] = N(int(c["top_dc_pair"]["l_qid"][1:]))
            c["top_dc_pair"]["r_label"] = N(int(c["top_dc_pair"]["r_qid"][1:]))
        c["sample_triples_exact"] = [tri(t) for t in c.pop("_ex")]
        c["sample_triples_via_descendants"] = [tri(t) for t in c.pop("_exd")]

    def ent_dcs(side, ent):
        k = int(np.searchsorted(side.ent_ids, ent))
        if k < len(side.ent_ids) and int(side.ent_ids[k]) == ent and side.sig_of_ent[k] >= 0:
            return sorted(qs(x) for x in side.sigs[side.sig_of_ent[k]].tolist())
        return []

    sample_triples = []
    for t_i in first50:
        d = tri(t_i)
        d["s_dcs"] = [{"qid": q, "label": N(int(q[1:]))} for q in ent_dcs(L, int(s_arr[t_i]))[:3]]
        d["o_dcs"] = [{"qid": q, "label": N(int(q[1:]))} for q in ent_dcs(R, int(o_arr[t_i]))[:3]]
        sample_triples.append({k: d[k] for k in ("s_qid", "s_label", "s_dcs", "o_qid", "o_label", "o_dcs")})
    step["labels"] = time.time() - t0

    # ── write ────────────────────────────────────────────────────────────────
    t0 = time.time()
    pl = PROP_LABELS.get(pid, pid)
    common = {"schema_version": "3.4", "pipeline_version": VERSION, "property": pid, "property_label": pl}
    stop_reason = (f"loaded full population ({T:,} triples)" if T < a.triples
                   else f"reached the triple cap ({T:,} triples)")

    def hierarchy_json(side, name):
        nodes = side.nodes
        nn = len(nodes)
        is_dc = np.zeros(nn, bool); is_dc[np.searchsorted(nodes, side.dcs)] = True
        anc_lists, ndesc = [], np.zeros(nn, np.int64)
        for i in range(nn):
            anc = side.node_anc_flat[side.node_anc_ptr[i]:side.node_anc_ptr[i + 1]]
            anc_lists.append(anc)
        allanc = side.node_anc_flat
        inside = np.isin(allanc, nodes)
        np.add.at(ndesc, np.searchsorted(nodes, allanc[inside]), 1)
        Rdcc = side.Rdc_c
        dc_q = np.array([qs(x) for x in side.dcs.tolist()], dtype=object)
        node_q = [qs(x) for x in nodes.tolist()]
        dc_ent_node = np.zeros(nn, np.int64)
        dc_ent_node[np.searchsorted(nodes, side.dcs)] = side.dc_ent
        # P279 edges among the nodes, plus dead ends wired to the root (as in v3.3)
        es, ee, _ = lookup_ranges(G["ed_u"], G["ed_ptr"], nodes)
        eidx, elens = gather(es, ee)
        e_child = np.repeat(nodes, elens); e_par = np.asarray(G["ed_sup"][eidx])
        keep = np.isin(e_par, nodes)
        e_child, e_par = e_child[keep], e_par[keep]
        has_parent = np.isin(nodes, e_child)
        dead = nodes[(~has_parent) & (nodes != ROOT)]
        edges = [[qs(c), qs(p)] for c, p in zip(e_child.tolist(), e_par.tolist())] + \
                [[qs(c), ROOT_Q] for c in dead.tolist()]
        nd = {}
        for i, q in enumerate(node_q):
            ne = int(side.node_ent[i])
            nd[q] = {"label": N(int(nodes[i])), "depth": int(side.depth[i]),
                     "coverage": float(side.tcov[i]),
                     "triple_coverage": float(side.tcov[i]),
                     "entity_coverage": float(side.ecov[i]),
                     "node_dc_ratio": (int(dc_ent_node[i]) / ne) if ne else 0.0,
                     "n_ancestors": int(len(anc_lists[i])),
                     "n_descendants": int(ndesc[i]),
                     "n_descendant_dcs": int(side.n_desc[i]),
                     "n_triples_covered": int(side.node_tri[i]),
                     "n_entities_covered": ne,
                     "n_entities_direct": int(dc_ent_node[i]),
                     "is_direct_class": bool(is_dc[i])}
        h = {**common, "side": name, "root": ROOT_Q, "floor": a.floor, "filter": a.filter,
             "max_depth": side.max_depth, "n_entities": side.n_typed,
             "n_entities_with_p31": side.n_typed, "n_entities_seen": int((side.ent_ids >= 0).sum()),
             "n_direct_classes": int(len(side.dcs)), "n_dag_nodes": nn,
             "n_missing_depth": side.n_missing_depth,
             "direct_classes": sorted(dc_q.tolist()),
             "nodes": nd, "edges": edges,
             "ancestors_map": {node_q[i]: sorted(qs(x) for x in anc_lists[i].tolist()) for i in range(nn)}}
        if not a.slim:
            h["desc_dcs_map"] = {node_q[i]: sorted(dc_q[side.desc_dcs(i)].tolist()) for i in range(nn)}
        return h

    dump_json(os.path.join(out_dir, f"hierarchy_left_{pid}.json"), hierarchy_json(L, "left"))
    dump_json(os.path.join(out_dir, f"hierarchy_right_{pid}.json"), hierarchy_json(R, "right"))

    nested = {}
    for r_, c_, v_ in zip(D.row.tolist(), D.col.tolist(), D.data.tolist()):
        nested.setdefault(qs(L.dcs[r_]), {})[qs(R.dcs[c_])] = int(v_)
    dump_json(os.path.join(out_dir, f"dc_pairs_{pid}.json"),
              {**common, "T": T, "n_unique_pairs": int(D.nnz),
               "note": "pair_dc_ratio(L,R) = pairs[L].get(R,0) / T.", "pairs": nested})

    if not a.no_replay:
        def side_map(side):
            out = {}
            for e_, s_ in zip(side.ent_ids.tolist(), side.sig_of_ent.tolist()):
                if s_ >= 0 and e_ >= 0:
                    out[qs(e_)] = sorted(qs(x) for x in side.sigs[s_].tolist())
            return out
        dump_json(os.path.join(out_dir, f"entity_dcs_{pid}.json"),
                  {**common, "T": T, "note": "Replay primitive.", "left": side_map(L), "right": side_map(R)})
        with open(os.path.join(out_dir, f"triples_{pid}.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({**common, "T": T, "_header": True}) + "\n")
            sq = np.char.add("Q", s_arr.astype(str)); oq = np.char.add("Q", o_arr.astype(str))
            for i in range(T):
                s_, o_ = (f'"{sq[i]}"' if s_arr[i] >= 0 else "null"), (f'"{oq[i]}"' if o_arr[i] >= 0 else "null")
                f.write(f'{{"idx":{i},"s_qid":{s_},"o_qid":{o_}}}\n')

    pairs = {**common, "T": T, "stop_reason": stop_reason, "floor": a.floor, "tau": a.floor,
             "filter": a.filter, "extras": not a.no_extras,
             "coverage_definition": ("jcov = triples whose subject reaches l and object reaches r, / T. "
                                     "cov_l, cov_r = the same per side. T counts every triple read, "
                                     "including those with an untyped side."),
             "n_candidates": len(cands), "n_pairs": len(cands),
             "candidates": cands, "sample_triples": sample_triples}
    dump_json(os.path.join(out_dir, f"pairs_{pid}.json"), pairs)
    step["write"] = time.time() - t0

    run = {**common, "T": T, "stop_reason": stop_reason, "backend": "duckdb-local", "db_path": a.db,
           "cache": G.get("meta"),
           "config": {"max_triples": a.triples, "floor": a.floor, "filter": a.filter,
                      "use_random": a.random, "use_converge": False, "resumed": False},
           "files": {"triples": f"triples_{pid}.jsonl", "entity_dcs": f"entity_dcs_{pid}.json",
                     "hierarchy_left": f"hierarchy_left_{pid}.json",
                     "hierarchy_right": f"hierarchy_right_{pid}.json",
                     "dc_pairs": f"dc_pairs_{pid}.json", "pairs": f"pairs_{pid}.json"},
           "stats": {"n_typed_subjects": L.n_typed, "n_typed_objects": R.n_typed,
                     "n_signatures_left": L.nsig, "n_signatures_right": R.nsig,
                     "n_nodes_left": int(len(L.nodes)), "n_nodes_right": int(len(R.nodes)),
                     "n_kept_left": int(len(vL)), "n_kept_right": int(len(vR)),
                     "n_combinations": int(len(ucomb)),
                     "pairs_pruned_marginal": n_pruned,
                     "n_missing_depth_left": L.n_missing_depth, "n_missing_depth_right": R.n_missing_depth,
                     "peak_rss_gb": round(rss_gb(), 2)},
           "step_times": {k: round(v, 2) for k, v in step.items()},
           "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    dump_json(os.path.join(out_dir, f"run_{pid}.json"), run)
    return {"pid": pid, "status": "ok", "T": T, "n_candidates": len(cands),
            "seconds": round(time.time() - t_start, 1), "peak_gb": round(rss_gb(), 2)}


def worker(pid):
    try:
        return process_property(pid)
    except Exception:
        err = traceback.format_exc()
        os.makedirs(os.path.join(DATA_DIR, f"output_{pid}"), exist_ok=True)
        with open(os.path.join(DATA_DIR, f"output_{pid}", f"error_{pid}.txt"), "w") as f:
            f.write(err)
        return {"pid": pid, "status": "error", "T": "", "n_candidates": "", "seconds": "",
                "peak_gb": round(rss_gb(), 2), "error": err.strip().splitlines()[-1]}


# ══════════════════════════════════════════════════════════════════════════════
# Driver
# ══════════════════════════════════════════════════════════════════════════════

PROP_LABELS = {}


def main():
    global ARGS, PROP_LABELS
    ap = argparse.ArgumentParser(description=f"Wikidata joint pairwise type inference v{VERSION}")
    ap.add_argument("-p", "--property", action="append", default=[], help="property id (repeatable)")
    ap.add_argument("--all", action="store_true", help="every property in property_triple_counts")
    ap.add_argument("--only-list", help="csv with a 'property' column: restrict --all to these")
    ap.add_argument("--db", default="/idir-sda/wikidata_database/wikidata.duckdb")
    ap.add_argument("--cache-dir", default=os.path.join(SCRIPT_DIR, "cache"))
    ap.add_argument("--rebuild-cache", action="store_true")
    ap.add_argument("--triples", "-t", type=int, default=10_000_000, help="cap per property")
    ap.add_argument("--random", action="store_true", help="ORDER BY RANDOM() before the cap")
    ap.add_argument("--floor", type=float, default=0.50, help="tau, for the per-side filter and jcov")
    ap.add_argument("--filter", choices=["triple", "entity"], default="triple",
                    help="per-side filter: triple (method) or entity (v3.3 behaviour, for comparison)")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--duckdb-threads", type=int, default=int(os.environ.get("DUCKDB_THREADS", "2")))
    ap.add_argument("--duckdb-memory", default=os.environ.get("DUCKDB_MEMORY_LIMIT", "4GB"))
    ap.add_argument("--skip-done", action="store_true", help="skip properties whose run_<P>.json says v3.4")
    ap.add_argument("--no-replay", action="store_true", help="do not write entity_dcs / triples.jsonl")
    ap.add_argument("--slim", action="store_true", help="omit desc_dcs_map from hierarchy files")
    ap.add_argument("--no-extras", action="store_true",
                    help="skip sample triples and top-dc-pair shares per candidate (viewer only; much faster)")
    ap.add_argument("--check", action="store_true", help="slow self-checks (for testing)")
    ap.add_argument("--progress", action="store_true", help="print progress inside big properties")
    ARGS = ap.parse_args()
    a = ARGS

    def log(msg):
        print(msg, flush=True)

    if a.rebuild_cache or not all(os.path.exists(os.path.join(a.cache_dir, f"{k}.npy")) for k in CACHE_FILES):
        log(f"building cache in {a.cache_dir} (one time) ...")
        build_cache(a.db, a.cache_dir, log)
    load_cache(a.cache_dir)

    con = connect(a.db, 2, "4GB")
    PROP_LABELS = dict(con.execute("SELECT property, name FROM property_names").fetchall())
    counts = dict(con.execute("SELECT property, triple_count FROM property_triple_counts").fetchall())
    con.close()

    pids = [p.upper() for p in a.property]
    if a.all:
        pids = [p for p, n in counts.items() if n and n > 0]
        if a.only_list:
            with open(a.only_list, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            colname = next((k for k in rows[0] if k.lower() in ("property", "pid", "id")), list(rows[0])[0])
            keep = {r[colname].strip().split("/")[-1] for r in rows}
            pids = [p for p in pids if p in keep]
    if not pids:
        ap.error("give -p P<N> (repeatable) or --all")
    pids = sorted(set(pids), key=lambda p: -(counts.get(p) or 0))      # largest first
    if a.skip_done:
        def done(p):
            f = os.path.join(DATA_DIR, f"output_{p}", f"run_{p}.json")
            try:
                return json.load(open(f)).get("pipeline_version") == VERSION
            except Exception:
                return False
        before = len(pids)
        pids = [p for p in pids if not done(p)]
        log(f"skip-done: {before - len(pids)} already done, {len(pids)} to go")

    os.makedirs(DATA_DIR, exist_ok=True)
    log_path = os.path.join(DATA_DIR, "run_log.csv")
    new_file = not os.path.exists(log_path)
    fields = ["pid", "status", "T", "n_candidates", "seconds", "peak_gb", "error", "finished_at"]
    logf = open(log_path, "a", newline="", encoding="utf-8")
    w = csv.DictWriter(logf, fieldnames=fields, extrasaction="ignore")
    if new_file:
        w.writeheader()
    log(f"v{VERSION}: {len(pids)} properties, {a.workers} worker(s), filter={a.filter}, floor={a.floor}")
    t0 = time.time()
    n_ok = n_err = 0

    def record(r):
        nonlocal n_ok, n_err
        r["finished_at"] = datetime.now().isoformat(timespec="seconds")
        w.writerow(r); logf.flush()
        n_ok += r["status"] == "ok"; n_err += r["status"] == "error"
        log(f"  [{n_ok + n_err}/{len(pids)}] {r['pid']:<8} {r['status']:<10} T={r['T']!s:>11} "
            f"cands={r['n_candidates']!s:>6} {r['seconds']!s:>7}s peak={r['peak_gb']}GB"
            + (f"  {r.get('error', '')}" if r["status"] == "error" else ""))

    if a.workers <= 1:
        for p in pids:
            record(worker(p))
    else:
        ctx = mp.get_context("fork")
        with ctx.Pool(a.workers, maxtasksperchild=1) as pool:
            for r in pool.imap_unordered(worker, pids):
                record(r)
    logf.close()
    log(f"done in {time.time() - t0:.0f}s: {n_ok} ok, {n_err} errors  (log: {log_path})")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
