-- Earlier filing attempts came only from the automatic pass. A manual
-- retry can explain a filing error but cannot prove an ask was avoidable.
ALTER TABLE planner.health_ask_attempt
    ADD COLUMN manual boolean NOT NULL DEFAULT false;
