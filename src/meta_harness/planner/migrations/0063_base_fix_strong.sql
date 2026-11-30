-- Whether this failure's fix task is its second, which runs on the strongest tier. There is no third unasked.
ALTER TABLE planner.base_fix ADD COLUMN strong boolean NOT NULL DEFAULT false;
