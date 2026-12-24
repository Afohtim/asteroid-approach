-- Where each approach in the latest fetch is at the start of every day, for the
-- map: from the day it was requested to 60 days after its closest moment.
-- Only the newest positions are kept. The older ones are replaced when the
-- prediction changes, and removed when the approach leaves the latest fetch.
CREATE TABLE daily_positions (
    approach_id         bigint  NOT NULL REFERENCES approaches (id) ON DELETE CASCADE,
    jd                  numeric NOT NULL,  -- midnight, TT
    -- The prediction these belong to, as in sky_positions.
    orbit_id            text    NOT NULL,
    closest_jd          numeric NOT NULL,  -- Julian date, TDB
    ra_deg              numeric NOT NULL CHECK (ra_deg BETWEEN 0 AND 360),    -- ICRF
    dec_deg             numeric NOT NULL CHECK (dec_deg BETWEEN -90 AND 90),  -- ICRF
    distance_au         numeric NOT NULL,
    uncertainty_arcsec  numeric,           -- radius around the position, 3-sigma
    PRIMARY KEY (approach_id, jd)
);
