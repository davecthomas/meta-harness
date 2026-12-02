-- The kind of a task's last status change and its facts (src/meta_harness/said.py KINDS), beside the reason
-- written for the log: what a person reads is the kind's sentence. Empty for a change recorded without a kind,
-- whose reason is cleaned instead.

ALTER TABLE task ADD COLUMN reason_kind text;
ALTER TABLE task ADD COLUMN reason_facts jsonb;
