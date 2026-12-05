ALTER TABLE instrument_certificates ADD COLUMN standard boolean NOT NULL DEFAULT false;

CREATE UNIQUE INDEX single_standard_meter ON instrument_certificates (standard) WHERE standard;

CREATE TABLE instrument_recheck_orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shift_date date NOT NULL,
    slot smallint NOT NULL CHECK (slot IN (1, 2)),
    probe_serial text NOT NULL REFERENCES instrument_certificates(serial),
    standard_serial text NOT NULL REFERENCES instrument_certificates(serial),
    requested_by text NOT NULL REFERENCES users(username),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'passed', 'failed')),
    failure_probability float NOT NULL CHECK (failure_probability BETWEEN 0 AND 1),
    unresolved_sweeps integer NOT NULL CHECK (unresolved_sweeps >= 0),
    priority float NOT NULL CHECK (priority >= 0),
    result_by text REFERENCES users(username),
    requested_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    CONSTRAINT rechecked_probe_is_not_the_standard CHECK (probe_serial <> standard_serial),
    CONSTRAINT one_recheck_per_slot_per_shift UNIQUE (shift_date, slot),
    CONSTRAINT resolved_recheck_has_result CHECK (
        status = 'pending' OR (result_by IS NOT NULL AND resolved_at IS NOT NULL)
    )
);

CREATE INDEX instrument_recheck_history ON instrument_recheck_orders (probe_serial, id);
