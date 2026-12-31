-- An episode, action and peak already identify a receipt. Keep history out of the
-- Inbox without marking anything read for any of its recipients.
ALTER TABLE planner.health_notice ADD COLUMN suppressed_by uuid;

-- A transaction with a lower position can commit later. Only the events the
-- switch actually reviewed are history, never a whole range of positions.
CREATE TABLE planner.health_filed_receipt (
    position bigint PRIMARY KEY,
    event_id uuid NOT NULL,
    episode uuid,
    run_id uuid NOT NULL
);
