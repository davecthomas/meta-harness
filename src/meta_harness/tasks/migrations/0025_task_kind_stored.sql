-- Every task made before kinds were kept stores its kind (tasks/kinds.py), so no reader tells a task apart by the
-- test it used before. Each kind comes from the test the readers used then:
-- - a plan's review and a document's review: a planning task whose external ref starts as review_run.ref_of writes
--   it, plan-review[-asked]: or document-review[-asked]:;
-- - a document's fix: the task its fix's row names (planner.document_fix.task_id), or the task of the issue the fix
--   was filed as (planner.document_fix.ref, in the fix's goal);
-- - every other task: an ordinary one, "".
-- planner.document_fix is the planner's table. `mh migrate` applies the components in name order, so the planner's
-- migrations, the one that makes the table among them, run before this folder's, and it works as the owner of both.
UPDATE tasks.task AS t
    SET kind = CASE
        WHEN t.task_type = 'plan' AND t.external_ref ~ '^plan-review(-asked)?:' THEN 'plan_review'
        WHEN t.task_type = 'plan' AND t.external_ref ~ '^document-review(-asked)?:' THEN 'document_review'
        WHEN EXISTS (
            SELECT 1 FROM planner.document_fix AS f
            WHERE f.task_id = t.id OR (f.goal_id = t.goal_id AND f.ref = t.external_ref)
        ) THEN 'document_fix'
        ELSE ''
    END
    WHERE t.kind IS NULL;
