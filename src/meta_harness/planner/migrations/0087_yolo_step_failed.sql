-- Why a step Muxxy took for a YOLO goal's plan failed when it pressed the button (planner/yolo.py); NULL
-- when the press went through. The plan's page gives the buttons back to the owner at once with it set, where
-- it used to say Muxxy was taking the step for two more minutes.
ALTER TABLE planner.yolo_step ADD COLUMN IF NOT EXISTS failed text;
