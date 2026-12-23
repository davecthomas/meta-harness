-- How the task's goal ended, when that end is what canceled the task: canceled, met (a person completed it), left (its
-- goal no longer holds its issue) or paused (a sysadmin stopped the goal and its tasks). Empty for any other task. Nobody
-- decided about the task itself then, so its issue is not one a person answered for (planner/aside.py). A run that ends
-- canceled gives one reason whoever asked for it, so the reason cannot tell the two apart.
ALTER TABLE tasks.task ADD COLUMN goal_ended text NOT NULL DEFAULT '';
-- The tasks such an end canceled before this was kept. One that had not started says so in its reason. One whose run
-- was stopped does not: it is counted as its goal's while that goal is canceled, so a goal reopened later asks again.
-- planner.goal is the planner's table, as in 0025: its migrations run first, and `mh migrate` owns both.
UPDATE tasks.task AS t
    SET goal_ended = CASE
        WHEN t.status_reason LIKE '%its goal was canceled%' THEN 'canceled'
        WHEN t.status_reason LIKE '%its goal was completed%' THEN 'met'
        WHEN t.status_reason LIKE '%its goal no longer holds its issue%' THEN 'left'
        WHEN t.status_reason LIKE '%stopped its goal and canceled its tasks%' THEN 'paused'
        WHEN t.reason_kind = 'run_canceled' AND EXISTS (
            SELECT 1 FROM planner.goal AS g WHERE g.id = t.goal_id AND g.status = 'canceled'
        ) THEN 'canceled'
        ELSE ''
    END
    WHERE t.status = 'canceled';
