CREATE TABLE IF NOT EXISTS faculty_calendar_connections (
    faculty_net_id TEXT PRIMARY KEY REFERENCES faculty(net_id) ON DELETE CASCADE,
    refresh_token_ciphertext TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS interview_offers (
    offer_id TEXT PRIMARY KEY,
    application_id BIGINT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
    faculty_net_id TEXT NOT NULL REFERENCES faculty(net_id),
    slots_json TEXT NOT NULL,
    zone_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'offered' CHECK (status IN ('offered','booking','booked','cancelled')),
    selected_index INTEGER,
    calendar_event_id TEXT,
    booking_started_at BIGINT,
    created_at TEXT NOT NULL DEFAULT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
);
CREATE INDEX IF NOT EXISTS idx_interview_offers_application
    ON interview_offers(application_id, created_at DESC);
ALTER TABLE interview_offers ADD COLUMN IF NOT EXISTS booking_started_at BIGINT;
