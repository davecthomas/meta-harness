-- A hold for a wait on a held issue records that issue as its cause (planner/plan_holds.py, `held_wait:`), and lifts
-- once that wait is over. The holds with no cause name the issue by its title in their reason alone, so nothing lifts
-- them. A title may fit more than one issue, so none is matched here: each such hold lifts once, and the goal's next
-- intake plans the issue again. A plan that still has the problem holds it again, with its cause.
UPDATE planner.issue_link SET held_kind = NULL, held_reason = NULL, held_text_hash = NULL, held_cause = NULL,
    hold_auto_lifted = false
WHERE held_kind = 'plan_problem' AND held_cause IS NULL
  AND held_reason LIKE 'Muxxy could not plan it: it waits on %, which is on hold.';
