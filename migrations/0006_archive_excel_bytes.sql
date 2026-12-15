-- Preserve exact original bytes even if an uploaded object is later removed.
-- Identical uploads share one blob; workbook records retain their own history.
CREATE TABLE IF NOT EXISTS excel_processor_source_blobs (
    content_sha256 TEXT PRIMARY KEY,
    content BYTEA NOT NULL,
    size_bytes BIGINT NOT NULL,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
