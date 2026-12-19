-- What a drill report needs beyond V4: when the traffic actually began to move, how much was served
-- meanwhile (errors alone say nothing without it), and how long the way back took.
ALTER TABLE drills
    ADD COLUMN shift_started_at timestamptz,
    ADD COLUMN requests_during bigint,
    ADD COLUMN failback_seconds int;
