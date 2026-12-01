-- Created by the meta-harness in run t-908ae25fb739:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- What the goal was created from: label names, a spec's name, an epic's key, "prompt", "picked issues" or "assigned issues". NULL: not known.
ALTER TABLE planner.goal ADD COLUMN source text[];
-- An existing goal gets a source only where its records prove it: a saved specification.
UPDATE planner.goal g SET source = ARRAY[s.name] FROM planner.goal_spec s WHERE s.goal_id = g.id AND g.source IS NULL;
