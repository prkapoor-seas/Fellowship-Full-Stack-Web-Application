CREATE TABLE IF NOT EXISTS external_jobs (
    job_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN (
        'calendar_cancel', 'calendar_reconcile', 'calendar_reschedule',
        'calendar_book', 'calendar_propose', 'calendar_preview',
        'calendar_send_offer', 'acceptance_email',
        'signup_email', 'password_reset_email', 'fellowship_email')),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'running', 'done', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after BIGINT NOT NULL DEFAULT 0,
    leased_at BIGINT,
    last_error TEXT,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_external_jobs_ready
    ON external_jobs(status, run_after);

CREATE TABLE IF NOT EXISTS calendar_connection_health (
    user_net_id TEXT PRIMARY KEY REFERENCES users(net_id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN (
        'unchecked', 'checking', 'ok', 'reconnect_required', 'temporary_error')),
    checked_at BIGINT,
    last_error TEXT
);
INSERT INTO calendar_connection_health (user_net_id, status)
SELECT user_net_id, 'unchecked' FROM user_calendar_connections
WHERE true
ON CONFLICT (user_net_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS interview_previews (
    application_id BIGINT PRIMARY KEY REFERENCES applications(application_id) ON DELETE CASCADE,
    faculty_net_id TEXT NOT NULL REFERENCES faculty(net_id),
    generation TEXT NOT NULL,
    form_json TEXT NOT NULL,
    result_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'ready', 'failed')),
    error_text TEXT,
    created_at_epoch BIGINT NOT NULL
);
