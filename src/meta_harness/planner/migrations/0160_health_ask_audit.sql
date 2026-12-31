-- The comparison spans hold the grouped requests and the permissions at each
-- observation. Keep outcomes independently: a request can leave Needs you
-- before either the operator or a passing check settles it.
CREATE TABLE planner.health_ask_audit (
    generation text NOT NULL,
    episode uuid NOT NULL,
    scope_hash text NOT NULL,
    signature_hash text NOT NULL,
    version integer NOT NULL,
    asked_at timestamptz NOT NULL,
    acted_at timestamptz,
    human_action text CHECK (human_action IN ('file','send','dismiss','undismiss','kind')),
    expired_at timestamptz,
    recovered_at timestamptz,
    PRIMARY KEY (generation, episode),
    CHECK ((acted_at IS NULL) = (human_action IS NULL)),
    CHECK (recovered_at IS NULL OR expired_at IS NOT NULL)
);
CREATE INDEX health_ask_open ON planner.health_ask_audit (generation, signature_hash)
    WHERE expired_at IS NULL;

-- Match the result to the original claim even across a change of episode.
CREATE TABLE planner.health_ask_attempt (
    generation text NOT NULL,
    episode uuid NOT NULL,
    signature_hash text NOT NULL,
    action text NOT NULL CHECK (action IN ('file','repair')),
    permitted boolean,
    claimed_at timestamptz NOT NULL,
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('filed','failed','no_issue','withdrawn','verified','regressed')),
    PRIMARY KEY (generation, signature_hash, action, claimed_at),
    CHECK ((finished_at IS NULL) = (outcome IS NULL))
);
CREATE INDEX health_ask_attempt_episode ON planner.health_ask_attempt (generation, episode);
