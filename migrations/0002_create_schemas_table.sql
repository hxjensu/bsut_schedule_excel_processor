-- Create a table to store JSON structure schemas for excel_processor
CREATE TABLE IF NOT EXISTS excel_processor_schemas (
  id BIGSERIAL PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  schema JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
