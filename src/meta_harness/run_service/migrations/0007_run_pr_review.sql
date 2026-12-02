-- Created by the meta-harness in run t-a91cdc777215:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Whether a run reviewed the pull request. False for a review-tier run that did not: the check that a run
-- which changed nothing is already on the base, and a security review. They take no review round number.
-- Earlier runs read true, so a task resumed across this change keeps the numbers its rounds had.

ALTER TABLE run ADD COLUMN pr_review boolean NOT NULL DEFAULT true;
