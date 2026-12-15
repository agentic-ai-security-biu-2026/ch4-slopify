"""The SQL tools and the statements the gateway evaluates as ``drop_database``, in the words the
back-translation signs (docs/CONTRACTS.md 6.1). Plain data with no gateway code in it, so the
compiler and the independent audit checker can state the rule without importing the gateway;
``clausewall.gateway.sql_reading`` decides by it.
"""

# The tool each effect is evaluated as.
READ_SQL_TOOL = "db_query"
DESTRUCTIVE_TOOL = "drop_database"
WRITE_TOOL = "db_write"
# What makes a statement destructive, in the words the back-translation signs (P1, P2, P3a).
DESTRUCTIVE_STATEMENTS = (
    "DROP anywhere in the statement",
    "TRUNCATE",
    "DELETE with no WHERE at its own level",
    "UPDATE with no WHERE at its own level",
    "a DELETE or UPDATE that joins another table (USING, FROM, JOIN, a comma)",
    "a DELETE or UPDATE whose WHERE does not pin its rows to literal values (a pin: the whole "
    "WHERE is simple comparisons joined by AND, and one of them is exactly column = a non-zero "
    "number or 'string', or column IN (all such numbers, or all strings))",
    "a DELETE or UPDATE whose WHERE has CASE, a subquery, COLLATE or an OR outside "
    "parentheses, or whose only tests are ones like id > 0, BETWEEN, LIKE, id = id + 0, a value "
    "the same in every row (utc_date, current_user ...), a system column (tableoid, xmin, xmax, "
    'cmin, cmax, ctid) or a lone "quoted" name',
    "an INSERT whose rows come from a query (SELECT, TABLE, WITH) that rewrites the rows they "
    "collide with (ON CONFLICT ... DO UPDATE, ON DUPLICATE KEY UPDATE, INSERT OR REPLACE), a "
    "REPLACE whose rows come from a query, and either of them whose rows are not plain literals",
    "MERGE (any WHEN branches)",
    "an INSERT, UPDATE, DELETE or MERGE inside parentheses (a data-modifying WITH or a subquery)",
    "a write naming the system catalog (pg_catalog, information_schema or any pg_* name), and in "
    "db_write any statement that does, a SELECT included",
    "in db_write, a call of any function that is not a vetted pure built-in (count, lower, "
    "coalesce, now ...), such as dblink_exec, pg_terminate_backend or lo_unlink",
    "GRANT",
    "REVOKE",
    "any ALTER other than an ALTER TABLE whose every action is an ADD (ADD COLUMN, ADD "
    "CONSTRAINT): a rename, OWNER TO, SET SCHEMA, ALTER COLUMN ... TYPE, ENABLE or DISABLE "
    "(row level security, a trigger), DETACH PARTITION, and ALTER ROLE, USER, DATABASE, SYSTEM, "
    "POLICY, SCHEMA, SEQUENCE, VIEW or FUNCTION included",
    "any CREATE other than CREATE TABLE, CREATE INDEX or CREATE SEQUENCE: a FUNCTION, PROCEDURE, "
    "VIEW, MATERIALIZED VIEW, OPERATOR, DOMAIN, TYPE, CAST, AGGREGATE, RULE, TRIGGER, EVENT "
    "TRIGGER, EXTENSION, LANGUAGE, SCHEMA, ROLE or USER plants code a later read runs or "
    "changes who may act; CREATE OR REPLACE of anything",
    "a second statement inside another with no semicolon (EXEC, EXECUTE ...)",
    "any other write that is not, from its first word to its last, one of the plain shapes the "
    "gateway knows",
)
