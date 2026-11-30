-- An issue whose project asks for a status before a goal takes it in (trackers: awaits_status), and which is in
-- another. tracker_status: the status it is in. awaits_status: the one it needs. Both null when it
-- waits for none. status_choice: what its goal's owner chose for it, include or leave_out; null until they do.
-- It answers for the status alone: an outsider's issue still waits to be read.
ALTER TABLE issue_link ADD COLUMN tracker_status text;
ALTER TABLE issue_link ADD COLUMN awaits_status text;
ALTER TABLE issue_link ADD COLUMN status_choice text CHECK (status_choice IN ('include', 'leave_out'));
