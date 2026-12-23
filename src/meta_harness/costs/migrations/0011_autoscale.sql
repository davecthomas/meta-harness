-- What Muxxy keeps to resize the VM by itself (costs/autoscale.py).

-- When the newest deploy for the ask was started, or took it. Null before any, and once a deploy that could not apply
-- the ask has left it to the next one.
ALTER TABLE size_ask ADD COLUMN deploy_at timestamptz;
-- When Muxxy last started a deploy for the ask by itself, with no person's press. It starts one in 24 hours at most,
-- counted over every ask, and the planner restarts on every deploy, so the time is kept here.
ALTER TABLE size_ask ADD COLUMN self_started_at timestamptz;

-- Why Muxxy has not moved the VM to the size picked, as the last vm_size_planned event said it: "" when nothing holds
-- the move.
ALTER TABLE size_plan ADD COLUMN waits text NOT NULL DEFAULT '';
-- Since when the pick has called for a larger VM with auto-scaling on. Null while it does not. After 24 hours the VM
-- moves with sandboxes alive too.
ALTER TABLE size_plan ADD COLUMN grow_since timestamptz;
