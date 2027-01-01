-- What System health waits for, now that it looks again only when something changed or one of these times has come.

-- When the first event the report reader left was sent. It is read once it has settled, and what is read reaches no
-- further until then. Null while the reader left none.
ALTER TABLE planner.health_report_reader ADD COLUMN left_at timestamptz;
-- When time alone can next change a decision. Null while only an event can.
ALTER TABLE planner.health_generation ADD COLUMN next_at timestamptz;
