-- One row per UTC day on which the pipeline ran successfully.
CREATE TABLE fetches (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fetch_date    date        NOT NULL UNIQUE,  -- UTC
    fetched_at    timestamptz NOT NULL,
    window_start  date        NOT NULL,
    window_end    date        NOT NULL,
    max_dist_au   numeric     NOT NULL,
    api_version   text        NOT NULL,
    -- Rows in the API's response. Higher than the number of predictions saved
    -- if some were skipped because their match was unclear.
    row_count     integer     NOT NULL CHECK (row_count >= 0),
    CHECK (window_end >= window_start)
);

-- One row per real close approach. The API has no ID for these, so the
-- pipeline matches predictions to them by designation and predicted time.
CREATE TABLE approaches (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    des        text    NOT NULL,
    fullname   text    NOT NULL,
    first_jd   numeric NOT NULL  -- predicted time when first seen (TDB)
);

CREATE INDEX approaches_des_idx ON approaches (des);

-- What the API said about one approach in one fetch.
-- des, jd and cd are kept as received so approaches can be rebuilt.
CREATE TABLE predictions (
    fetch_id           bigint  NOT NULL REFERENCES fetches (id),
    approach_id        bigint  NOT NULL REFERENCES approaches (id),
    des                text    NOT NULL,
    orbit_id           text    NOT NULL,
    jd                 numeric NOT NULL,  -- Julian date, TDB
    cd                 text    NOT NULL,  -- calendar date as received, TDB
    dist_au            numeric NOT NULL,
    dist_min_au        numeric NOT NULL,  -- 3-sigma
    dist_max_au        numeric NOT NULL,  -- 3-sigma
    v_rel_km_s         numeric NOT NULL,
    v_inf_km_s         numeric NOT NULL,
    t_sigma_raw        text    NOT NULL,  -- 3-sigma, as received, e.g. '5_15:51'
    t_sigma_minutes    integer NOT NULL CHECK (t_sigma_minutes >= 0),
    h_mag              numeric,
    diameter_km        numeric,
    diameter_sigma_km  numeric,           -- 1-sigma
    PRIMARY KEY (fetch_id, approach_id),
    UNIQUE (fetch_id, des, jd)
);

CREATE INDEX predictions_approach_idx ON predictions (approach_id);
