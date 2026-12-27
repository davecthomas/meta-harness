-- What the ADR agent wrote for a decision, or is still writing. It is private to the room's owner, as a post is, and
-- it is no post: only the decision form shows it, and nobody is asked to reply to it.
CREATE TABLE chat_draft (
    owner text NOT NULL REFERENCES chat_room,
    id text NOT NULL,
    -- The order of the asks. The clock can step back, so it can't say which one is the last.
    seq bigint GENERATED ALWAYS AS IDENTITY,
    -- The post the decision is made from.
    entry_id text NOT NULL,
    request_id text NOT NULL,
    note text NOT NULL DEFAULT '' CHECK (length(note) <= 600),
    started_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'writing' CHECK (state IN ('writing', 'written', 'failed')),
    answer jsonb,
    -- The model call that wrote it (call_provenance.py).
    made_by jsonb NOT NULL DEFAULT '{}',
    -- Why nothing was written, in words the owner reads.
    problem text NOT NULL DEFAULT '',
    -- The decision it was saved as, in the room and in the repo's ADR.
    saved_as text,
    decision_id text,
    PRIMARY KEY (owner, id),
    UNIQUE (owner, request_id),
    FOREIGN KEY (owner, entry_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, saved_as) REFERENCES chat_entry,
    CHECK ((state = 'written') = (answer IS NOT NULL)),
    CHECK (saved_as IS NULL OR state = 'written'),
    CHECK (decision_id IS NULL OR saved_as IS NOT NULL)
);
CREATE UNIQUE INDEX chat_draft_writing ON chat_draft (owner, entry_id) WHERE state = 'writing';
CREATE INDEX chat_draft_entry ON chat_draft (owner, entry_id, seq);
CREATE UNIQUE INDEX chat_draft_saved ON chat_draft (owner, saved_as) WHERE saved_as IS NOT NULL;
CREATE INDEX chat_draft_started ON chat_draft (started_at) WHERE state = 'writing';

-- A decision no longer needs a proposal. It answers one, or its parent is any other post of the thread.
ALTER TABLE chat_entry
    DROP CONSTRAINT chat_entry_check3,
    DROP CONSTRAINT chat_entry_check5,
    ADD CONSTRAINT chat_entry_answers CHECK (proposal_id IS NULL OR (kind = 'decision' AND parent_id = proposal_id)),
    ADD CONSTRAINT chat_entry_decision CHECK (
        kind <> 'decision' OR (seat IS NULL AND parent_id IS NOT NULL)
    ),
    ADD CONSTRAINT chat_entry_decline CHECK (verdict IS DISTINCT FROM 'decline' OR proposal_id IS NOT NULL);
