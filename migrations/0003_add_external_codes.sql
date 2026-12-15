-- Add external code columns for canonical upserts
ALTER TABLE IF EXISTS teachers ADD COLUMN IF NOT EXISTS prep_code TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_teachers_prep_code ON teachers(prep_code);

ALTER TABLE IF EXISTS buildings ADD COLUMN IF NOT EXISTS external_code TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_buildings_external_code ON buildings(external_code);

-- Note: these columns are nullable and will be populated during sync runs.
