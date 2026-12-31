-- A pending fix outlives both the symptom's episode and its raw observations.
CREATE TABLE planner.health_verification (
    generation text NOT NULL,
    scoped_key text NOT NULL,
    deployment text NOT NULL,
    checkpoint jsonb NOT NULL,
    PRIMARY KEY (generation, scoped_key, deployment)
);
