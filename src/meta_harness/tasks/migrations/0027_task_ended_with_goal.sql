-- Whether the task was canceled because its goal was: the goal's Cancel, or a sysadmin's cancel of the goal's tasks.
-- Nobody decided about the task itself then, so its issue is not one a person answered for (planner/aside.py). A
-- workflow that ends canceled gives one reason whoever asked for it, so the reason cannot tell the two apart.
ALTER TABLE task ADD COLUMN ended_with_goal boolean NOT NULL DEFAULT false;
-- The tasks such a cancel ended before this was kept: the ones that had not started say so in their reason.
UPDATE task SET ended_with_goal = true
    WHERE status = 'canceled'
    AND (status_reason LIKE '%its goal was canceled%'
        OR status_reason LIKE '%the Muxxy sysadmin stopped its goal and canceled its tasks%');
