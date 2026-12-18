-- load_db.sql: load the eight .nt files made by run_single_pass.sh into DuckDB
-- and create the derived tables. Run from the folder that holds the .nt files:
--   duckdb wikidata.duckdb < load_db.sql
-- Statements follow the ones that were run for the database in the paper.

SET memory_limit = '85GB';
SET threads = 16;
SET preserve_insertion_order = false;
SET temp_directory = 'duckdb_tmp';

CREATE TABLE direct_truth AS
SELECT column0 AS subject, column1 AS property, column2 AS object
FROM read_csv('direct_truth.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR','column2':'VARCHAR'});

CREATE TABLE statement_value AS
SELECT column0 AS statement_id, column1 AS property, column2 AS object
FROM read_csv('statement_value.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR','column2':'VARCHAR'});

CREATE TABLE qualifier AS
SELECT column0 AS statement_id, column1 AS property, column2 AS object
FROM read_csv('qualifier.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR','column2':'VARCHAR'});

CREATE TABLE eps AS
SELECT column0 AS subject, column1 AS property, column2 AS statement_id
FROM read_csv('eps.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR','column2':'VARCHAR'});

CREATE TABLE entity_names AS
SELECT column0 AS entity, column1 AS name
FROM read_csv('entity_names.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR'});

CREATE TABLE entity_descriptions AS
SELECT column0 AS entity, column1 AS description
FROM read_csv('entity_descriptions.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR'});

CREATE TABLE property_names AS
SELECT column0 AS property, column1 AS name
FROM read_csv('property_names.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR'});

CREATE TABLE property_descriptions AS
SELECT column0 AS property, column1 AS description
FROM read_csv('property_descriptions.nt', delim='\t', header=false,
     columns={'column0':'VARCHAR','column1':'VARCHAR'});

-- derived tables
CREATE TABLE p31  AS SELECT subject AS entity, object AS type
                     FROM direct_truth WHERE property = 'P31';
CREATE TABLE p279 AS SELECT subject AS class, object AS superclass
                     FROM direct_truth WHERE property = 'P279';

CREATE TABLE property_triple_counts AS
SELECT dt.property, pn.name AS property_name, COUNT(*) AS triple_count
FROM direct_truth dt LEFT JOIN property_names pn ON pn.property = dt.property
GROUP BY dt.property, pn.name ORDER BY triple_count DESC;

-- indexes
CREATE INDEX idx_dt_property  ON direct_truth(property);
CREATE INDEX idx_dt_prop_subj ON direct_truth(property, subject);
CREATE INDEX idx_dt_prop_obj  ON direct_truth(property, object);
CREATE INDEX idx_p31_entity   ON p31(entity);
CREATE INDEX idx_p279_class   ON p279(class);
CREATE INDEX idx_en_entity    ON entity_names(entity);
CREATE INDEX idx_pn_property  ON property_names(property);
CREATE INDEX idx_ptc_property ON property_triple_counts(property);

CHECKPOINT;
