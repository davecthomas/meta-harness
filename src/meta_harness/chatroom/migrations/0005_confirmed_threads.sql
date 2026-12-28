-- The new confirmation covers the owner's posts too. A service still running the
-- old cleanup during a deploy can only remove posts by agents.
CREATE OR REPLACE FUNCTION keep_entry() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.owner = planner.muxxy_user() AND (
        OLD.seq <= (nullif(current_setting('chatroom.confirmed_threads', true), '')::jsonb ->> OLD.root_id)::bigint
        OR (OLD.seat IS NOT NULL AND
            OLD.seq <= (nullif(current_setting('chatroom.cleanup', true), '')::jsonb ->> OLD.root_id)::bigint)
    ) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Chatroom entries cannot be changed.' USING ERRCODE = '23514';
END;
$$;
