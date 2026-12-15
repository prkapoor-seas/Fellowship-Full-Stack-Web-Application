-- Preserve faculty OAuth connections and add read-only student connections.
CREATE TABLE IF NOT EXISTS user_calendar_connections (
    user_net_id TEXT PRIMARY KEY REFERENCES users(net_id) ON DELETE CASCADE,
    refresh_token_ciphertext TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student','faculty'))
);
INSERT INTO user_calendar_connections (user_net_id, refresh_token_ciphertext, role)
SELECT faculty_net_id, refresh_token_ciphertext, 'faculty'
FROM faculty_calendar_connections
WHERE true
ON CONFLICT (user_net_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS interview_assistant_requests (
    application_id BIGINT PRIMARY KEY REFERENCES applications(application_id) ON DELETE CASCADE,
    faculty_net_id TEXT NOT NULL REFERENCES faculty(net_id),
    plan_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('waiting_student','processing','offered','needs_attention')),
    error_text TEXT,
    processing_started_at BIGINT,
    offer_id TEXT,
    updated_at TEXT NOT NULL DEFAULT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
);
ALTER TABLE interview_offers ADD COLUMN IF NOT EXISTS expires_at TEXT;
ALTER TABLE interview_offers DROP CONSTRAINT IF EXISTS interview_offers_status_check;
ALTER TABLE interview_offers ADD CONSTRAINT interview_offers_status_check
    CHECK (status IN ('offered','declined','booking','booked','cancel_pending','cancelled','expired'));
