-- Keep the original long discipline name without altering the existing
-- varchar column or the materialized views used by other services.
ALTER TABLE subjects ADD COLUMN IF NOT EXISTS legacy_full_name TEXT;
