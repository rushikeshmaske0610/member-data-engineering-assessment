-- =====================================================================
-- 04  JSON REDEMPTIONS: flatten + join back to members     Deliverable #4
-- =====================================================================
USE SCHEMA SKYPOINTS.CORE;

-- One row per redemption transaction. txn_id is the key; the NEWEST feed wins
-- so PENDING -> COMPLETED updates flow through without duplicates.
CREATE TABLE IF NOT EXISTS FACT_REDEMPTION (
    txn_id          VARCHAR(30)  NOT NULL,
    member_id       VARCHAR(18)  NOT NULL,
    txn_date        DATE         NOT NULL,
    partner         VARCHAR(100) NOT NULL,
    miles_redeemed  NUMBER(12,0) NOT NULL,
    status          VARCHAR(20)  NOT NULL,
    feed_date       DATE         NOT NULL,
    _file_name      STRING,
    _loaded_at      TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
)
CLUSTER BY (txn_date);

-- Flatten with LATERAL FLATTEN (one array element -> one row). TRY_ casts + QUALIFY keep it
-- set-based; at billions of rows this is one scan of the day's partition.
CREATE OR REPLACE PROCEDURE SP_LOAD_REDEMPTIONS(P_FEED_DATE DATE) RETURNS STRING LANGUAGE SQL AS
$$
BEGIN
  MERGE INTO SKYPOINTS.CORE.FACT_REDEMPTION t
  USING (
    SELECT  f.value:txn_id::STRING                              AS txn_id,
            r.payload:member_id::STRING                         AS member_id,
            TRY_TO_DATE(f.value:txn_date::STRING, 'YYYYMMDD')   AS txn_date,
            f.value:partner::STRING                             AS partner,
            TRY_TO_NUMBER(f.value:miles_redeemed::STRING)       AS miles_redeemed,
            UPPER(f.value:status::STRING)                       AS status,
            TRY_TO_DATE(r.payload:feed_date::STRING,'YYYYMMDD') AS feed_date,
            r._file_name                                        AS _file_name
    FROM SKYPOINTS.RAW.RAW_REDEMPTION_FEED r,
         LATERAL FLATTEN(input => r.payload:redemptions) f
    WHERE TRY_TO_DATE(r.payload:feed_date::STRING,'YYYYMMDD') = :P_FEED_DATE
      -- same guards as the Python rules (full rule list lives in 05_data_quality.sql)
      AND f.value:txn_id IS NOT NULL AND r.payload:member_id IS NOT NULL
      AND TRY_TO_DATE(f.value:txn_date::STRING,'YYYYMMDD') IS NOT NULL
      AND TRY_TO_NUMBER(f.value:miles_redeemed::STRING) > 0
      AND UPPER(f.value:status::STRING) IN ('COMPLETED','PENDING','CANCELLED','REVERSED')
    QUALIFY ROW_NUMBER() OVER (PARTITION BY f.value:txn_id::STRING ORDER BY r._loaded_at DESC) = 1
  ) s
  ON t.txn_id = s.txn_id
  WHEN MATCHED AND s.feed_date >= t.feed_date THEN UPDATE SET
       t.status = s.status, t.miles_redeemed = s.miles_redeemed, t.feed_date = s.feed_date
  WHEN NOT MATCHED THEN INSERT (txn_id, member_id, txn_date, partner, miles_redeemed, status, feed_date, _file_name)
       VALUES (s.txn_id, s.member_id, s.txn_date, s.partner, s.miles_redeemed, s.status, s.feed_date, s._file_name);
  RETURN 'merged';
END;
$$;

-- ---------------------------------------------------------------------
-- JOIN BACK TO MEMBER PROFILE
-- Join key: member_id  (NOT name; names are not unique).
-- Use MEMBER_CURRENT (one row per member) so the join can never fan out.
-- LEFT JOIN so redemptions for unknown members (orphans) are kept and surfaced, not lost.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW VW_REDEMPTION_MEMBER AS
SELECT  r.txn_id, r.txn_date, r.partner, r.miles_redeemed, r.status, r.feed_date,
        r.member_id, m.member_name, m.tier_code, m.country_code, m.stale_member,
        (m.member_id IS NULL) AS is_orphan
FROM FACT_REDEMPTION r
LEFT JOIN MEMBER_CURRENT m ON m.member_id = r.member_id;

-- Example: completed miles by country and tier, last 30 days
-- SELECT country_code, tier_code, SUM(miles_redeemed) AS miles
-- FROM VW_REDEMPTION_MEMBER WHERE status='COMPLETED' AND txn_date >= DATEADD(day,-30,CURRENT_DATE)
-- GROUP BY 1,2 ORDER BY miles DESC;
