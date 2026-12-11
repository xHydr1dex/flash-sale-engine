-- Postgres is the permanent record. Redis decides fast; Postgres keeps the truth.
-- Every statement is idempotent so the app can run this file on every startup.

CREATE TABLE IF NOT EXISTS events (
    id                  INT PRIMARY KEY,
    name                TEXT NOT NULL,
    total_seats         INT  NOT NULL CHECK (total_seats > 0),
    hold_seconds        INT  NOT NULL DEFAULT 300,
    -- Waiting room settings
    queue_enabled       BOOLEAN NOT NULL DEFAULT FALSE,
    batch_size          INT  NOT NULL DEFAULT 100,
    batch_interval_ms   INT  NOT NULL DEFAULT 1000,
    -- Used ONLY by the naive endpoint: a plain counter it reads, then writes back.
    naive_available     INT  NOT NULL
);

-- Added with the edge waiting room (app/edge.py). ADD COLUMN IF NOT EXISTS so databases
-- created before it get the column too.
ALTER TABLE events ADD COLUMN IF NOT EXISTS edge_queue BOOLEAN NOT NULL DEFAULT FALSE;

-- One row per physical seat. A booking must point at a row here, so a seat
-- number that does not exist (seat 501 of 500) can never be booked.
CREATE TABLE IF NOT EXISTS seats (
    event_id  INT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    seat_no   INT NOT NULL,
    PRIMARY KEY (event_id, seat_no)
);

-- Safe bookings. The constraints are the last line of defence:
--   UNIQUE (event_id, seat_no)  -> one seat can never be sold twice
--   UNIQUE (hold_id)            -> confirming the same hold twice books once
CREATE TABLE IF NOT EXISTS bookings (
    id          BIGSERIAL PRIMARY KEY,
    event_id    INT  NOT NULL,
    seat_no     INT  NOT NULL,
    user_id     TEXT NOT NULL,
    hold_id     TEXT NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (event_id, seat_no),
    FOREIGN KEY (event_id, seat_no) REFERENCES seats(event_id, seat_no) ON DELETE CASCADE
);

-- Naive bookings: deliberately NO constraints, like a first-draft app.
-- Overselling shows up as more rows here than the event has seats.
CREATE TABLE IF NOT EXISTS naive_bookings (
    id          BIGSERIAL PRIMARY KEY,
    event_id    INT  NOT NULL,
    user_id     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
