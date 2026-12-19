-- A goal's stop is its stops_after column alone (docs/technical-design.md, "Goal types"). Code from before this
-- migration still reads plan_only to tell a goal that stops after its plan, and runs beside the code that no longer
-- writes it while a deploy restarts the services, or again after a rollback. So the database keeps plan_only in step
-- with stops_after. A later migration drops the trigger, its function and the column, once no running code reads
-- plan_only.

-- Every goal stores its stop. One saved before stops_after says it by plan_only, and the rest stop after build, their
-- type's last stage. A stored stop of plan with plan_only cleared was cleared by code from before stops_after, whose
-- Build this plan knew only plan_only: that goal builds, as code from before this migration reads it.
UPDATE planner.goal
    SET stops_after = CASE WHEN plan_only THEN 'plan' ELSE 'build' END
    WHERE stops_after IS NULL OR (stops_after = 'plan' AND plan_only IS NOT TRUE);

CREATE OR REPLACE FUNCTION planner.goal_plan_only_follows_stop() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.stops_after IS NOT NULL THEN
        NEW.plan_only := NEW.stops_after = 'plan';
    END IF;
    RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS goal_plan_only_follows_stop ON planner.goal;
CREATE TRIGGER goal_plan_only_follows_stop
    BEFORE INSERT OR UPDATE OF stops_after ON planner.goal
    FOR EACH ROW EXECUTE FUNCTION planner.goal_plan_only_follows_stop();
