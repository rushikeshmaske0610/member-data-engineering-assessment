-- =====================================================================
-- 02  STAGING LAYER  (typed + derived columns)      Deliverables #1 and #2
-- =====================================================================
USE SCHEMA SKYPOINTS.STG;

CREATE TABLE IF NOT EXISTS STG_MEMBER (
    member_name        VARCHAR(255),        -- nullable here: DQ rules (not DDL) decide pass/reject
    member_id          VARCHAR(18),
    enrollment_date    DATE,
    last_flight_date   DATE,
    tier_code          CHAR(5),
    agent_name         VARCHAR(255),
    state              VARCHAR(5),
    country_raw        VARCHAR(5),          -- as received (USA / AU / PHIL ...)
    country_code       CHAR(2),             -- normalised ISO-3166 alpha-2
    post_code          NUMBER(5,0),
    dob                DATE,
    is_active          CHAR(1),
    -- derived columns (deliverable #2)
    age                NUMBER(3,0),         -- full years as of _file_date
    stale_member       BOOLEAN,             -- days since last flight > 90
    -- lineage
    _file_name         STRING,
    _file_row_no       NUMBER,
    _file_date         DATE,
    _loaded_at         TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
)
CLUSTER BY (_file_date);

-- Country reference (single source of truth for routing + table names)
CREATE TABLE IF NOT EXISTS REF_COUNTRY (
    source_code   VARCHAR(5) PRIMARY KEY,   -- every spelling the source sends
    country_code  CHAR(2)    NOT NULL,
    country_name  VARCHAR(60) NOT NULL,
    target_table  VARCHAR(80) NOT NULL
);
INSERT INTO REF_COUNTRY
SELECT * FROM VALUES
 ('USA','US','United States','TABLE_UNITED_STATES'),('US','US','United States','TABLE_UNITED_STATES'),
 ('IND','IN','India','TABLE_INDIA'),('IN','IN','India','TABLE_INDIA'),
 ('PHIL','PH','Philippines','TABLE_PHILIPPINES'),('PHL','PH','Philippines','TABLE_PHILIPPINES'),('PH','PH','Philippines','TABLE_PHILIPPINES'),
 ('CAN','CA','Canada','TABLE_CANADA'),('CA','CA','Canada','TABLE_CANADA'),
 ('AU','AU','Australia','TABLE_AUSTRALIA'),('AUS','AU','Australia','TABLE_AUSTRALIA')
 AS v(source_code,country_code,country_name,target_table)
WHERE NOT EXISTS (SELECT 1 FROM REF_COUNTRY);

-- ---------------------------------------------------------------------
-- Load staging from raw.  Uses TRY_ casts so a malformed value becomes NULL
-- (and is caught by the DQ rules in 05_data_quality.sql) instead of failing
-- the whole billion-row statement.
-- Assumptions (documented in docs/design.md):
--   * DOB is DDMMYYYY; staging sample "3051985" lost its leading zero -> LPAD.
--   * Stale: no flight (or enrolment if never flown) within 90 days of file date.
-- Parameter: :file_date  (run one file-date partition at a time = incremental)
-- ---------------------------------------------------------------------
INSERT INTO STG_MEMBER
SELECT
    TRIM(r.c01)                                         AS member_name,
    TRIM(r.c02)                                         AS member_id,
    TRY_TO_DATE(r.c03, 'YYYYMMDD')                      AS enrollment_date,
    TRY_TO_DATE(r.c04, 'YYYYMMDD')                      AS last_flight_date,
    UPPER(TRIM(r.c05))                                  AS tier_code,
    TRIM(r.c06)                                         AS agent_name,
    UPPER(TRIM(r.c07))                                  AS state,
    UPPER(TRIM(r.c08))                                  AS country_raw,
    c.country_code                                      AS country_code,
    TRY_TO_NUMBER(r.c09)                                AS post_code,   -- c09 only if header carries Post_Code
    TRY_TO_DATE(LPAD(r.c10, 8, '0'), 'DDMMYYYY')        AS dob,
    UPPER(TRIM(r.c11))                                  AS is_active,
    DATEDIFF('year', TRY_TO_DATE(LPAD(r.c10, 8, '0'), 'DDMMYYYY'), r._file_date)
      - IFF(TO_CHAR(r._file_date,'MMDD') < TO_CHAR(TRY_TO_DATE(LPAD(r.c10, 8, '0'), 'DDMMYYYY'),'MMDD'), 1, 0)
                                                        AS age,
    DATEDIFF('day',
             COALESCE(TRY_TO_DATE(r.c04,'YYYYMMDD'), TRY_TO_DATE(r.c03,'YYYYMMDD')),
             r._file_date) > 90                         AS stale_member,
    r._file_name, r._file_row_no, r._file_date, CURRENT_TIMESTAMP()
FROM SKYPOINTS.RAW.RAW_MEMBER_FILE r
LEFT JOIN REF_COUNTRY c ON c.source_code = UPPER(TRIM(r.c08))
WHERE r.record_type = 'D'
  AND r._file_date  = :file_date;
-- NOTE: the column positions above assume the 11-column layout (with Post Code).
-- The sample file has a 10-column header (no Post Code); the Python reference
-- pipeline resolves columns BY HEADER NAME, which is the safer production choice.
-- In Snowflake, generate this SELECT from the header row (see docs/design.md).
