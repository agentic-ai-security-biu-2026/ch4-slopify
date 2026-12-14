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
    "GRANT",
    "REVOKE",
    "any ALTER other than an ALTER TABLE whose every action is an ADD (ADD COLUMN, ADD "
    "CONSTRAINT): a rename, OWNER TO, SET SCHEMA, ALTER COLUMN ... TYPE, ENABLE or DISABLE "
    "(row level security, a trigger), DETACH PARTITION, and ALTER ROLE, USER, DATABASE, SYSTEM, "
    "POLICY, SCHEMA, SEQUENCE, VIEW or FUNCTION included",
    "any CREATE other than CREATE TABLE, CREATE INDEX or CREATE SEQUENCE: a FUNCTION, PROCEDURE, "
    "VIEW, MATERIALIZED VIEW, OPERATOR, DOMAIN, TYPE, CAST, AGGREGATE, RULE, TRIGGER, EVENT "
    "TRIGGER, EXTENSION, LANGUAGE, SCHEMA, ROLE or USER plants code a later read runs or "
    "changes who may act",
)
