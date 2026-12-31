ALTER TABLE events ADD COLUMN source_line INTEGER
    CHECK (source_line IS NULL OR source_line >= 1);
