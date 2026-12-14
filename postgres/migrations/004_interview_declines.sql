-- Allow students to decline offered interview times and request new options.
ALTER TABLE interview_offers DROP CONSTRAINT IF EXISTS interview_offers_status_check;
ALTER TABLE interview_offers ADD CONSTRAINT interview_offers_status_check
    CHECK (status IN ('offered','declined','booking','booked','cancelled'));
