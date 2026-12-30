-- What a stopped task waits on, so an event that names it reaches the task (supervisor/loop.py reached): the condition
-- of the stop that stands (stop_steps/conditions.py), and the people, issues, repos and goals that condition is about.
-- `about` may hold a person's email, so no answer, log line or event shows it. `answer` is what only GitHub could say of
-- the condition, for the stop it names, and stays once the task goes on. `steps` are the steps offered at the last look,
-- so a change of them is told. The other three are null for a task that is not stopped, and all four for a row written
-- before. `condition` and `about` are null too for a stopped task whose goal ended, or whose issue left or was split.
ALTER TABLE standing ADD COLUMN condition text;
ALTER TABLE standing ADD COLUMN about jsonb;
ALTER TABLE standing ADD COLUMN answer jsonb;
ALTER TABLE standing ADD COLUMN steps jsonb;
