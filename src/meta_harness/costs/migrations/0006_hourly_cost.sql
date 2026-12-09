-- What model calls cost, by the hour: the rows of daily_cost with the hour in place of the day, for the cost
-- charts' Hour view and the Day view's line at hourly points. Its own harvest fills it (model_source.HOURS), from
-- the first event on, so the hours of costs counted before this table existed are filled too. The cloud bill has
-- only days here.
CREATE TABLE hourly_cost (
    hour timestamptz NOT NULL,
    source text NOT NULL,
    item text NOT NULL,
    goal_id text NOT NULL DEFAULT '',
    task_id text NOT NULL DEFAULT '',
    repo text NOT NULL DEFAULT '',
    model text NOT NULL DEFAULT '',
    engine text NOT NULL DEFAULT '',
    operator text NOT NULL DEFAULT '',
    usd numeric(14, 6) NOT NULL,
    PRIMARY KEY (hour, source, item, goal_id, task_id, repo, model, engine, operator)
);

CREATE INDEX hourly_cost_hour ON hourly_cost (hour);
