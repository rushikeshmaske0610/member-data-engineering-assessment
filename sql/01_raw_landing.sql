-- =====================================================================
-- 01  RAW / LANDING LAYER  (Snowflake)
-- Principle: land data exactly as received. Everything is STRING, nothing is
-- rejected at this layer, so a bad row can never block a billion-row load and
-- can always be replayed.
-- =====================================================================
CREATE DATABASE IF NOT EXISTS SKYPOINTS;
CREATE SCHEMA   IF NOT EXISTS SKYPOINTS.RAW;
CREATE SCHEMA   IF NOT EXISTS SKYPOINTS.STG;
CREATE SCHEMA   IF NOT EXISTS SKYPOINTS.CORE;
CREATE SCHEMA   IF NOT EXISTS SKYPOINTS.DQ;
USE SCHEMA SKYPOINTS.RAW;

CREATE FILE FORMAT IF NOT EXISTS FF_MEMBER_PIPE
  TYPE = CSV FIELD_DELIMITER = '|' SKIP_HEADER = 0
  FIELD_OPTIONALLY_ENCLOSED_BY = NONE TRIM_SPACE = TRUE
  ERROR_ON_COLUMN_COUNT_MISMATCH = FALSE      -- never fail the load; DQ layer decides
  EMPTY_FIELD_AS_NULL = TRUE;

CREATE FILE FORMAT IF NOT EXISTS FF_JSON TYPE = JSON STRIP_OUTER_ARRAY = FALSE;

CREATE STAGE IF NOT EXISTS STG_MEMBER_FILES      FILE_FORMAT = FF_MEMBER_PIPE;
CREATE STAGE IF NOT EXISTS STG_REDEMPTION_FILES  FILE_FORMAT = FF_JSON;

-- Flat file: leading '|' => column 1 is empty, column 2 is record type (H/D).
CREATE TABLE IF NOT EXISTS RAW_MEMBER_FILE (
    record_type   STRING,
    c01 STRING, c02 STRING, c03 STRING, c04 STRING, c05 STRING,
    c06 STRING, c07 STRING, c08 STRING, c09 STRING, c10 STRING, c11 STRING,
    -- lineage metadata (added by COPY INTO, never by the source)
    _file_name    STRING,
    _file_row_no  NUMBER,
    _file_date    DATE,
    _loaded_at    TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
)
CLUSTER BY (_file_date);

-- JSON feed: keep the document whole in a VARIANT; flatten later.
CREATE TABLE IF NOT EXISTS RAW_REDEMPTION_FEED (
    payload       VARIANT,
    _file_name    STRING,
    _file_row_no  NUMBER,
    _loaded_at    TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
)
CLUSTER BY (TO_DATE(payload:feed_date::STRING, 'YYYYMMDD'));

-- Idempotent loads: COPY INTO skips already-loaded files for 64 days; for
-- reruns beyond that, check this control table first.
CREATE TABLE IF NOT EXISTS DQ.FILE_LOAD_LOG (
    file_name STRING PRIMARY KEY, feed_type STRING, file_date DATE,
    rows_loaded NUMBER, status STRING, loaded_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

-- Example loads (run by Snowpipe / Task for continuous ingestion at scale):
-- COPY INTO RAW_MEMBER_FILE (record_type,c01,c02,c03,c04,c05,c06,c07,c08,c09,c10,c11,
--                            _file_name,_file_row_no,_file_date)
-- FROM (SELECT $2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,
--              METADATA$FILENAME, METADATA$FILE_ROW_NUMBER,
--              TO_DATE(REGEXP_SUBSTR(METADATA$FILENAME,'[0-9]{8}'),'YYYYMMDD')
--       FROM @STG_MEMBER_FILES)
-- PATTERN = '.*members_[0-9]{8}\\.txt' ON_ERROR = CONTINUE;
--
-- COPY INTO RAW_REDEMPTION_FEED (payload,_file_name,_file_row_no)
-- FROM (SELECT $1, METADATA$FILENAME, METADATA$FILE_ROW_NUMBER FROM @STG_REDEMPTION_FILES)
-- PATTERN = '.*redemptions_[0-9]{8}\\.json' ON_ERROR = CONTINUE;
