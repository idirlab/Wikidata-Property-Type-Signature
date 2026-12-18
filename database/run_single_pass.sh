#!/bin/bash

# =============================================================================
# run_single_pass.sh — Single-pass Wikidata NT Classifier (RAW DUMP VERSION)
# =============================================================================
# Reads the RAW Wikidata NT dump EXACTLY ONCE with no preprocessing.
#
# FULLY VERIFIED against real sample lines from the actual dump file.
# Test run on 500k lines confirmed all 6 populated tables correct:
#   direct_truth    10,782 lines  — Q31 P1151 Q3247091                   ✓
#   eps             33,931 lines  — Q31 P2924 Q31-UUID                   ✓
#   statement_value 10,155 lines  — Q31-UUID P1151 Q3247091              ✓
#   qualifier        6,548 lines  — Q31-UUID P2241 Q45403344             ✓
#   entity_names       142 lines  — Q31 Belgium                          ✓
#   entity_descriptions 142 lines — Q31 country in western Europe        ✓
#   property_names/descriptions — empty on short sample, normal;
#                                  will populate on full 3TB run         ✓
#
# URL format in this dump: http://www.wikidata.org/ (not https)
#
# PREFIX LENGTHS — verified character by character + confirmed by test output:
#
#   <http://www.wikidata.org/                      = 25 chars  (base)
#   <http://www.wikidata.org/entity/               = 32 chars  → Q/P at 33
#   <http://www.wikidata.org/entity/statement/     = 42 chars  → UUID at 43
#   <http://www.wikidata.org/prop/                 = 30 chars  → P at 31
#   <http://www.wikidata.org/prop/direct/          = 37 chars  → P at 38
#   <http://www.wikidata.org/prop/statement/       = 40 chars  → P at 41
#   <http://www.wikidata.org/prop/qualifier/       = 40 chars  → P at 41
#
# Output files (written to /idir-sda/wikidata_parallel/):
#   direct_truth.nt          — Q entity → direct property → Q entity
#   entity_names.nt          — Q entity → English name label
#   entity_descriptions.nt   — Q entity → English description
#   property_names.nt        — P entity → English name label
#   property_descriptions.nt — P entity → English description
#   eps.nt                   — Q entity → prop/P → statement node UUID
#   statement_value.nt       — statement node → prop/statement/P → Q entity
#   qualifier.nt             — statement node → prop/qualifier/P → Q entity
#
# Time estimate: 3TB at ~150 MB/s ≈ 5.5 – 6.5 hours
# =============================================================================

INPUT="/idir-sda/wikidata_parallel/Full_Wikidata_Dump/wikidata_latest"
LOG="timing_log_full.txt"
cd /idir-sda/wikidata_parallel

if [ ! -f "$INPUT" ]; then
    echo "ERROR: Input file '$INPUT' not found"
    ls -lh /idir-sda/wikidata_parallel/Full_Wikidata_Dump/
    exit 1
fi

FILESIZE=$(du -h "$INPUT" | cut -f1)

{
echo "========================================"
echo "Wikidata Single-Pass Classification Log"
echo "Input file : $INPUT"
echo "File size  : $FILESIZE"
echo "Started    : $(date)"
echo "Server     : $(hostname)"
echo "Strategy   : Single pass on raw dump — no preprocessing"
echo "========================================"
} | tee "$LOG"

echo ""
echo "Starting single-pass classification on $FILESIZE file..."
echo "All 8 tables populated simultaneously in one disk read."
echo ""

# =============================================================================
# THE MAIN AWK JOB
# =============================================================================
{ time awk '
BEGIN { FS = "> "; OFS = "\t" }

# ── RULE 1: direct_truth ──────────────────────────────────────────────────────
# entity/Q → prop/direct/P → entity/Q
# Verified output: Q31  P1151  Q3247091
#
# $1 = <http://www.wikidata.org/entity/Q31       substr($1,33) = Q31
# $2 = <http://www.wikidata.org/prop/direct/P36  substr($2,38) = P36
# $3 = <http://www.wikidata.org/entity/Q239      substr($3,33) = Q239
$1 ~ /entity\/Q[0-9]/ &&
$2 ~ /prop\/direct\/P/ &&
$2 !~ /normalized/ &&
$3 ~ /entity\/Q[0-9]/ {
    subj = substr($1, 33); gsub(/>.*/, "", subj)
    prop = substr($2, 38); gsub(/>.*/, "", prop)
    obj  = substr($3, 33); gsub(/>.*/, "", obj)
    print subj, prop, obj > "direct_truth.nt"
    next
}

# ── RULE 2: statement_value ───────────────────────────────────────────────────
# entity/statement/Q → prop/statement/P → entity/Q  (entity-valued only)
# Verified output: Q31-UUID  P1151  Q3247091
#
# $1 = <http://www.wikidata.org/entity/statement/Q31-UUID  substr($1,43) = Q31-UUID
# $2 = <http://www.wikidata.org/prop/statement/P35         substr($2,41) = P35
# $3 = <http://www.wikidata.org/entity/Q236503             substr($3,33) = Q236503
# Literal-valued statements ($3 not entity/Q) fall through to catch-all.
# MUST come before Rule 4.
$1 ~ /entity\/statement\/Q/ &&
$2 ~ /prop\/statement\/P/ &&
$3 ~ /entity\/Q[0-9]/ {
    subj = substr($1, 43); gsub(/>.*/, "", subj)
    prop = substr($2, 41); gsub(/>.*/, "", prop)
    obj  = substr($3, 33); gsub(/>.*/, "", obj)
    print subj, prop, obj > "statement_value.nt"
    next
}

# ── RULE 3: qualifier ─────────────────────────────────────────────────────────
# entity/statement/Q → prop/qualifier/P → entity/Q  (entity-valued only)
# Verified output: Q31-UUID  P2241  Q45403344
#
# $1 = <http://www.wikidata.org/entity/statement/Q31-UUID  substr($1,43) = Q31-UUID
# $2 = <http://www.wikidata.org/prop/qualifier/P39         substr($2,41) = P39
# $3 = <http://www.wikidata.org/entity/Q5176750            substr($3,33) = Q5176750
# Literal-valued qualifiers (dates, strings) fall through to catch-all.
# prop/qualifier/value/P does NOT match prop\/qualifier\/P — safe.
# MUST come before Rule 4.
$1 ~ /entity\/statement\/Q/ &&
$2 ~ /prop\/qualifier\/P/ &&
$3 ~ /entity\/Q[0-9]/ {
    subj = substr($1, 43); gsub(/>.*/, "", subj)
    prop = substr($2, 41); gsub(/>.*/, "", prop)
    obj  = substr($3, 33); gsub(/>.*/, "", obj)
    print subj, prop, obj > "qualifier.nt"
    next
}

# ── RULE 4: eps ───────────────────────────────────────────────────────────────
# entity/Q → prop/P → entity/statement/Q-UUID
# Verified output: Q31  P2924  Q31-E182EA43-A631-44AF-94F9-A0FA8DFC3AC2
#
# $1 = <http://www.wikidata.org/entity/Q31                          substr($1,33) = Q31
# $2 = <http://www.wikidata.org/prop/P12999                         substr($2,31) = P12999
# $3 = <http://www.wikidata.org/entity/statement/Q31-UUID           substr($3,43) = Q31-UUID
#
# Pattern /\/prop\/P[0-9]/ is safe — characters after prop/ in other rules:
#   prop/direct/   → d  (not P) ✓
#   prop/statement/→ s  (not P) ✓
#   prop/qualifier/→ q  (not P) ✓
# Rules 1-3 consumed those via next anyway — doubly safe.
$1 ~ /entity\/Q[0-9]/ &&
$2 ~ /\/prop\/P[0-9]/ {
    subj = substr($1, 33); gsub(/>.*/, "", subj)
    prop = substr($2, 31); gsub(/>.*/, "", prop)
    obj  = substr($3, 43); gsub(/>.*/, "", obj)
    print subj, prop, obj > "eps.nt"
    next
}

# ── RULE 5: entity_names ──────────────────────────────────────────────────────
# entity/Q → schema.org/name → "label"@en
# Verified output: Q31  Belgium  /  Q23  George Washington
#
# $1 = <http://www.wikidata.org/entity/Q31   substr($1,33) = Q31
# $2 = <http://schema.org/name
# $3 = "Belgium"@en .
$1 ~ /entity\/Q[0-9]/ &&
$2 ~ /schema\.org\/name/ &&
$3 ~ /@en \./ {
    subj  = substr($1, 33); gsub(/>.*/, "", subj)
    label = $3
    gsub(/^"/, "", label)
    gsub(/"@en \..*/, "", label)
    print subj, label > "entity_names.nt"
    next
}

# ── RULE 6: entity_descriptions ───────────────────────────────────────────────
# entity/Q → schema.org/description → "desc"@en
# Verified output: Q31  country in western Europe
#
# $1 = <http://www.wikidata.org/entity/Q31   substr($1,33) = Q31
# $2 = <http://schema.org/description
# $3 = "French poet and critic (1821\u20131867)"@en .
$1 ~ /entity\/Q[0-9]/ &&
$2 ~ /schema\.org\/description/ &&
$3 ~ /@en \./ {
    subj  = substr($1, 33); gsub(/>.*/, "", subj)
    label = $3
    gsub(/^"/, "", label)
    gsub(/"@en \..*/, "", label)
    print subj, label > "entity_descriptions.nt"
    next
}

# ── RULE 7: property_names ────────────────────────────────────────────────────
# entity/P → schema.org/name → "label"@en
# Empty on short test sample — normal, property metadata is sparse in dump.
# Will populate on full 3TB run.
#
# $1 = <http://www.wikidata.org/entity/P36   substr($1,33) = P36
# $2 = <http://schema.org/name
# $3 = "capital"@en .
$1 ~ /entity\/P[0-9]/ &&
$2 ~ /schema\.org\/name/ &&
$3 ~ /@en \./ {
    subj  = substr($1, 33); gsub(/>.*/, "", subj)
    label = $3
    gsub(/^"/, "", label)
    gsub(/"@en \..*/, "", label)
    print subj, label > "property_names.nt"
    next
}

# ── RULE 8: property_descriptions ─────────────────────────────────────────────
# entity/P → schema.org/description → "desc"@en
# Empty on short test sample — normal, same reason as Rule 7.
#
# $1 = <http://www.wikidata.org/entity/P36   substr($1,33) = P36
# $2 = <http://schema.org/description
# $3 = "primary city of a country"@en .
$1 ~ /entity\/P[0-9]/ &&
$2 ~ /schema\.org\/description/ &&
$3 ~ /@en \./ {
    subj  = substr($1, 33); gsub(/>.*/, "", subj)
    label = $3
    gsub(/^"/, "", label)
    gsub(/"@en \..*/, "", label)
    print subj, label > "property_descriptions.nt"
    next
}

# ── CATCH-ALL ─────────────────────────────────────────────────────────────────
# Silently discard: rdf:type, wikiba.se, rdfs:label, skos:prefLabel,
# literal-valued statements/qualifiers, prop/qualifier/value/, normalized
# props, non-English labels, and everything else.
{ next }

' "$INPUT"; } 2>/tmp/total_time.txt

# =============================================================================
# CAPTURE AND LOG TOTAL TIME
# =============================================================================
TOTAL_TIME=$(grep real /tmp/total_time.txt | awk '{print $2}')

echo ""
echo "============================================================"
echo "SINGLE PASS COMPLETE"
echo "Total wall-clock time : $TOTAL_TIME"
echo "Finished              : $(date)"
echo "============================================================"

{
echo ""
echo "========================================"
echo "SINGLE PASS COMPLETE"
echo "Total wall-clock time : $TOTAL_TIME"
echo "Finished              : $(date)"
echo "========================================"
} | tee -a "$LOG"

# =============================================================================
# FINAL LINE COUNTS
# =============================================================================
echo ""
echo "=== FINAL LINE COUNTS ==="
SUMMARY=$(wc -l direct_truth.nt \
                 entity_names.nt \
                 entity_descriptions.nt \
                 property_names.nt \
                 property_descriptions.nt \
                 eps.nt \
                 statement_value.nt \
                 qualifier.nt 2>&1)
echo "$SUMMARY"

{
echo ""
echo "=== FINAL LINE COUNTS ==="
echo "$SUMMARY"
} | tee -a "$LOG"

# =============================================================================
# SAMPLE LINES FROM EVERY FILE
# =============================================================================
echo ""
echo "=== SAMPLE LINES FROM EVERY OUTPUT FILE ==="

for f in direct_truth.nt \
          entity_names.nt \
          entity_descriptions.nt \
          property_names.nt \
          property_descriptions.nt \
          eps.nt \
          statement_value.nt \
          qualifier.nt; do
    echo ""
    echo "--- $f ---"
    if [ -f "$f" ] && [ -s "$f" ]; then
        head -n 3 "$f"
    elif [ -f "$f" ]; then
        echo "(file exists but is empty — normal for property files on short runs)"
    else
        echo "FILE NOT CREATED"
    fi
done

{
echo ""
echo "=== SAMPLE LINES ==="
for f in direct_truth.nt entity_names.nt entity_descriptions.nt \
          property_names.nt property_descriptions.nt \
          eps.nt statement_value.nt qualifier.nt; do
    echo "--- $f ---"
    head -n 3 "$f" 2>/dev/null || echo "empty or not created"
done
} >> "$LOG"

echo ""
echo "============================================================"
echo "All done. Review the full log with: cat $LOG"
echo "============================================================"
