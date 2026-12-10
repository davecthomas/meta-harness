-- Where the exception a problem's newest report carried was raised (problems.frames), the innermost frame last:
-- what a filed issue's draft names a cause from (health/filing.py). NULL while no report carried an exception.
ALTER TABLE health_problem ADD COLUMN IF NOT EXISTS frames text[];
