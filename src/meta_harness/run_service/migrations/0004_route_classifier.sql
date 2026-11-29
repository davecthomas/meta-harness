-- The classifier that picked a routed task's tier, as "engine:model": the main one, or a fallback when it could
-- not answer (docs/specs/classifier-fallback.md). Null for a route no classifier picked, and for every route
-- made before this column.
ALTER TABLE run_service.routing_decision ADD COLUMN IF NOT EXISTS classifier text;
