-- How many times the room asked about a run's update and got nothing to post. It decides when the next try is due, and
-- when to stop (agents.WAITS).
ALTER TABLE chat_turn ADD COLUMN lost integer NOT NULL DEFAULT 0;
-- Before this a lost update got no other try. Until 2026-12-27 the room rejected an answer for one missing label, so it
-- lost nearly every update it had. Each run's own records are still there, so the architects can discuss those updates
-- now. Only a room that is still on under the same consent takes them.
UPDATE chat_turn t SET state = 'queued', outcome = NULL, claimed_at = NULL, due_at = now(), lost = 1
  FROM chat_room r
 WHERE r.owner = t.owner AND r.enabled AND r.generation = t.generation AND t.kind = 'note' AND t.state = 'skipped'
   AND t.outcome IN ('failed', 'unanswered') AND t.claimed_at > now() - interval '3 days';
