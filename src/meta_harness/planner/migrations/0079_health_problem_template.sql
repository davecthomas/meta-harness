-- System health (VL-15223, docs/specs/system-health.md, Signatures): a problem's signature includes the file its
-- log call is in, from service_problem version 3 (24 hex digits; the older ones have 16). template_signature is the
-- signature without the file (the logger and the message template), which every row had as its signature before,
-- and which an issue filed then names. The planner's ingest moves each older row to its new signature, with its
-- sightings and every choice on it (health/store.py, resign), since the planner still running the old code ingests
-- by the old signature until it restarts.
ALTER TABLE health_problem ADD COLUMN template_signature text;
-- split_from: the older signature a row was moved from. A row a later event makes for the same template in another
-- file takes the moved row's lasting choices, and a Health page call naming the older signature finds this row.
ALTER TABLE health_problem ADD COLUMN split_from text;
CREATE INDEX health_problem_split_from ON health_problem (split_from) WHERE split_from IS NOT NULL;
