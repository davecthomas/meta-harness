-- Posts still cannot be edited. Cleanup names the exact threads and last posts the owner confirmed,
-- only for the transaction that deletes them. No other delete, even of an architect's post, is allowed.
CREATE OR REPLACE FUNCTION keep_entry() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.seat IS NOT NULL AND OLD.owner = planner.muxxy_user()
       AND OLD.seq <= (nullif(current_setting('chatroom.cleanup', true), '')::jsonb ->> OLD.root_id)::bigint THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'Chatroom entries cannot be changed.' USING ERRCODE = '23514';
END;
$$;
