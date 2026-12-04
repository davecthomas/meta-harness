-- System health (VL-15223, docs/specs/system-health.md, Signatures): a problem's signature includes the file its
-- log call is in, from service_problem version 3. template_signature is the signature without the file (the logger
-- and the message template), which every row had as its signature before, and which an issue filed then names.
-- A row with none was keyed before this change: the planner's first ingest moves it to its new signature, with its
-- sightings and every choice on it (health/store.py, resign), since the planner still running the old code ingests
-- by the old signature until it restarts.
ALTER TABLE health_problem ADD COLUMN template_signature text;
