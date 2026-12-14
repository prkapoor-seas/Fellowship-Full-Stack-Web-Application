-- Permit retryable cancellation while Google Calendar deletion is pending.
ALTER TABLE interview_offers ADD COLUMN IF NOT EXISTS cancel_requested_by TEXT;
ALTER TABLE interview_offers DROP CONSTRAINT IF EXISTS interview_offers_status_check;
ALTER TABLE interview_offers ADD CONSTRAINT interview_offers_status_check
    CHECK (status IN ('offered','declined','booking','booked','cancel_pending','cancelled'));
