-- How many times the room asked about a run's update and got nothing to post. It decides when the next try is due, and
-- when to stop (agents.WAITS).
ALTER TABLE chat_turn ADD COLUMN lost integer NOT NULL DEFAULT 0;
-- Before this a lost update got no other try. Until 2026-12-27 the room rejected an answer for one missing label, so it
-- lost nearly every update it had. The architects can still discuss what a run recorded: its plan, summary, rules or
-- review. The private note of a lost update was wiped, so a run that left no more than changed files has nothing to
-- discuss. Its turn ends as unverified, with no model call. Only a room still on under the same consent takes them.
UPDATE chat_turn t SET state = 'queued', outcome = NULL, claimed_at = NULL, due_at = now(), lost = 1
  FROM chat_room r
 WHERE r.owner = t.owner AND r.enabled AND r.generation = t.generation AND t.kind = 'note' AND t.state = 'skipped'
   AND t.outcome IN ('failed', 'unanswered') AND t.claimed_at > now() - interval '3 days';
