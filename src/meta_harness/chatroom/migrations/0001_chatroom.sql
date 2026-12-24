-- The room is the lock for every change. Its revision orders posts as well as
-- changes that add no post (a comparison ending, for example).
CREATE TABLE chat_room (
    owner text PRIMARY KEY CHECK (owner = lower(btrim(owner)) AND owner NOT IN ('', 'system')),
    revision bigint NOT NULL DEFAULT 0,
    announced_revision bigint NOT NULL DEFAULT 0,
    enabled boolean NOT NULL DEFAULT false,
    enabled_at timestamptz,
    confirmed_model text,
    generation bigint NOT NULL DEFAULT 0,
    event_position bigint NOT NULL DEFAULT 0,
    role text NOT NULL DEFAULT 'user'
);

CREATE TABLE chat_seat (
    owner text NOT NULL REFERENCES chat_room,
    seat integer NOT NULL CHECK (seat BETWEEN 1 AND 4),
    name text NOT NULL CHECK (name ~ '^[A-Za-z]{3,16}$'),
    voice text NOT NULL,
    picked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, seat),
    UNIQUE (owner, voice)
);
CREATE UNIQUE INDEX chat_seat_name ON chat_seat (owner, lower(name));

-- A retry can keep the run ID, but always has a new opening event.
CREATE TABLE chat_run (
    owner text NOT NULL REFERENCES chat_room,
    start_event_id text NOT NULL,
    run_id text NOT NULL,
    task_id text NOT NULL,
    repo_id text NOT NULL,
    account_id text NOT NULL,
    visibility text NOT NULL,
    role text NOT NULL,
    generation bigint NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    PRIMARY KEY (owner, start_event_id)
);
CREATE INDEX chat_run_active ON chat_run (owner, task_id, run_id) WHERE ended_at IS NULL;

CREATE TABLE chat_note (
    owner text NOT NULL,
    start_event_id text NOT NULL,
    text text CHECK (length(text) <= 300),
    received_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'pending',
    PRIMARY KEY (owner, start_event_id),
    FOREIGN KEY (owner, start_event_id) REFERENCES chat_run
);

CREATE TABLE chat_entry (
    owner text NOT NULL REFERENCES chat_room,
    id text NOT NULL,
    seq bigint NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    repo_id text NOT NULL,
    repo_name text NOT NULL,
    account_id text NOT NULL,
    visibility text NOT NULL,
    root_id text NOT NULL,
    parent_id text,
    kind text NOT NULL CHECK (kind IN ('message', 'insight', 'proposal', 'decision')),
    text text NOT NULL CHECK (length(text) BETWEEN 1 AND 600),
    evidence text NOT NULL DEFAULT '' CHECK (length(evidence) <= 300),
    why text NOT NULL DEFAULT '' CHECK (length(why) <= 300),
    alternative text NOT NULL DEFAULT '' CHECK (length(alternative) <= 300),
    verdict text CHECK (verdict IN ('accept', 'decline')),
    proposal_id text,
    replaces_id text,
    request_id text NOT NULL,
    subject text CHECK (length(subject) <= 80),
    category text,
    topic text CHECK (length(topic) <= 60),
    seat integer CHECK (seat BETWEEN 1 AND 4),
    ask integer CHECK (ask BETWEEN 1 AND 4),
    start_event_id text,
    note_type text,
    source jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (owner, id),
    UNIQUE (owner, seq),
    UNIQUE (owner, request_id),
    UNIQUE (owner, proposal_id),
    FOREIGN KEY (owner, root_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, parent_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, proposal_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, replaces_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, seat) REFERENCES chat_seat,
    FOREIGN KEY (owner, ask) REFERENCES chat_seat,
    FOREIGN KEY (owner, start_event_id) REFERENCES chat_run,
    CHECK ((parent_id IS NULL) = (id = root_id)),
    CHECK (parent_id IS NULL OR (subject IS NULL AND category IS NULL AND topic IS NULL)),
    CHECK (ask IS NULL OR kind = 'message'),
    CHECK ((kind = 'decision') = (proposal_id IS NOT NULL)),
    CHECK ((kind = 'decision') = (verdict IS NOT NULL)),
    CHECK (kind <> 'decision' OR (seat IS NULL AND parent_id IS NOT NULL AND parent_id = proposal_id))
);
CREATE UNIQUE INDEX chat_entry_successor ON chat_entry (owner, replaces_id) WHERE verdict = 'accept';
CREATE INDEX chat_entry_thread ON chat_entry (owner, root_id, seq);
CREATE INDEX chat_entry_parent ON chat_entry (owner, parent_id);
CREATE INDEX chat_entry_repo ON chat_entry (owner, repo_id, seq);
CREATE INDEX chat_entry_kind ON chat_entry (owner, kind, seq);
CREATE INDEX chat_entry_category ON chat_entry (owner, category, repo_id) WHERE parent_id IS NULL;
CREATE INDEX chat_entry_alternatives ON chat_entry (owner, replaces_id) WHERE kind = 'proposal';

-- Keep the original words even after a correction or a replacement.
CREATE FUNCTION keep_entry() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Chatroom entries cannot be changed.' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER chat_entry_history BEFORE UPDATE OR DELETE ON chat_entry
    FOR EACH ROW EXECUTE FUNCTION keep_entry();

-- Labels belong to the root. A search can match some words there and the
-- remaining words in a reply, without copying the labels to every reply.
CREATE FUNCTION words(VARIADIC fields text[]) RETURNS tsvector LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT to_tsvector('simple', array_to_string(fields, ' '))
$$;
CREATE INDEX chat_entry_words ON chat_entry USING gin (words(text, evidence, why, alternative));
CREATE INDEX chat_entry_labels ON chat_entry USING gin (words(subject, topic)) WHERE parent_id IS NULL;

CREATE TABLE chat_pair (
    owner text NOT NULL,
    root_id text NOT NULL,
    first_id text NOT NULL,
    second_id text NOT NULL,
    second_repo_id text NOT NULL,
    second_repo_name text NOT NULL,
    stopped_at timestamptz,
    PRIMARY KEY (owner, root_id),
    FOREIGN KEY (owner, root_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, first_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, second_id) REFERENCES chat_entry,
    CHECK (first_id <> second_id)
);
CREATE INDEX chat_pair_repo ON chat_pair (owner, second_repo_id);

CREATE TABLE chat_turn (
    owner text NOT NULL REFERENCES chat_room,
    id text NOT NULL,
    trigger_key text NOT NULL,
    generation bigint NOT NULL,
    root_id text,
    parent_id text,
    start_event_id text,
    repo_id text,
    source_key text,
    source_ids jsonb NOT NULL DEFAULT '[]',
    -- A naming turn is for a seat that does not exist yet.
    seat integer CHECK (seat BETWEEN 1 AND 4),
    kind text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'claimed', 'done', 'skipped')),
    due_at timestamptz NOT NULL DEFAULT now(),
    claimed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    outcome text,
    entry_id text,
    PRIMARY KEY (owner, id),
    UNIQUE (owner, trigger_key),
    UNIQUE (owner, source_key),
    FOREIGN KEY (owner, root_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, parent_id) REFERENCES chat_entry,
    FOREIGN KEY (owner, start_event_id) REFERENCES chat_run,
    FOREIGN KEY (owner, entry_id) REFERENCES chat_entry
);
CREATE INDEX chat_turn_due ON chat_turn (due_at, owner) WHERE state IN ('queued', 'claimed');
CREATE INDEX chat_turn_parent ON chat_turn (owner, parent_id);
