-- Marks a speciality whose legacy code and faculty are known, while its
-- authoritative name is absent from the supplied Spr_Spec reference file.
ALTER TABLE specialities ADD COLUMN IF NOT EXISTS legacy_placeholder BOOLEAN NOT NULL DEFAULT FALSE;
