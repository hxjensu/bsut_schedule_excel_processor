-- Create migrations tracking table for excel_processor
CREATE TABLE IF NOT EXISTS excel_processor_migrations (
  name TEXT PRIMARY KEY,
  applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
