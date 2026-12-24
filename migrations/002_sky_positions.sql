-- Where each approach is in the sky, from JPL Horizons, as seen from the centre
-- of the Earth: every 3 hours, from a day before the closest moment to a day after.
-- A path belongs to the prediction with the same approach_id, orbit_id and
-- closest_jd (its jd), so a prediction that has not changed needs no new path.
CREATE TABLE sky_positions (
    -- Refetching a day can remove an approach, and its positions go with it.
    approach_id         bigint  NOT NULL REFERENCES approaches (id) ON DELETE CASCADE,
    orbit_id            text    NOT NULL,
    closest_jd          numeric NOT NULL,  -- Julian date, TDB
    jd                  numeric NOT NULL,  -- time of this position, TT (within 2 ms of TDB)
    ra_deg              numeric NOT NULL CHECK (ra_deg BETWEEN 0 AND 360),    -- ICRF
    dec_deg             numeric NOT NULL CHECK (dec_deg BETWEEN -90 AND 90),  -- ICRF
    distance_au         numeric NOT NULL,
    constellation       text    NOT NULL,  -- three-letter code
    uncertainty_arcsec  numeric,           -- radius around the position, 3-sigma
    magnitude           numeric,
    PRIMARY KEY (approach_id, orbit_id, closest_jd, jd)
);
