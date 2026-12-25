-- A failed refresh never erases the last complete catalog.
CREATE TABLE model_catalog (
    slot text PRIMARY KEY CHECK (slot = 'current'),
    service_version text NOT NULL,
    library_version text NOT NULL,
    document jsonb NOT NULL,
    read_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Advance a model's standing only after the event service accepts its notice.
CREATE TABLE model_told (
    model text PRIMARY KEY,
    standing text NOT NULL,
    told_at timestamptz NOT NULL DEFAULT now()
);
