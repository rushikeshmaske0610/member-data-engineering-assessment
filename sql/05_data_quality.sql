-- =====================================================================
-- 05  DATA QUALITY (set-based, scales to billions)         Deliverable #5
-- Every rule is one INSERT ... SELECT into DQ_REJECT, so cost = one scan per rule
-- per file-date partition. Rule ids match the Python framework (src/skypoints/validation.py).
-- ERROR rows are excluded from CORE loads (see SP_LOAD_MEMBERS); WARN rows load but are reported.
-- =====================================================================
USE SCHEMA SKYPOINTS.DQ;

CREATE TABLE IF NOT EXISTS DQ_REJECT (
    file_name STRING, file_row_no NUMBER, feed STRING, rule STRING, severity STRING,
    member_id STRING, bad_value STRING, detected_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);
CREATE TABLE IF NOT EXISTS DQ_RUN_SUMMARY (
    file_name STRING, feed STRING, rows_read NUMBER, rows_error NUMBER, rows_warn NUMBER,
    reject_rate FLOAT, status STRING, run_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

CREATE OR REPLACE PROCEDURE SP_RUN_MEMBER_DQ(P_FILE_DATE DATE, P_MAX_REJECT_RATE FLOAT) RETURNS STRING LANGUAGE SQL AS
$$
DECLARE v_total NUMBER; v_err NUMBER; v_warn NUMBER; v_rate FLOAT; v_status STRING;
BEGIN
  DELETE FROM SKYPOINTS.DQ.DQ_REJECT WHERE feed='members' AND file_name IN
         (SELECT DISTINCT _file_name FROM SKYPOINTS.RAW.RAW_MEMBER_FILE WHERE _file_date = :P_FILE_DATE);  -- rerun-safe

  INSERT INTO SKYPOINTS.DQ.DQ_REJECT (file_name,file_row_no,feed,rule,severity,member_id,bad_value)
  WITH r AS (SELECT * FROM SKYPOINTS.RAW.VW_RAW_MEMBER_NORMALISED WHERE record_type='D' AND _file_date = :P_FILE_DATE)
  -- ---- mandatory fields (spec: name, id, enrollment date) ----
  SELECT _file_name,_file_row_no,'members','mandatory_member_name','ERROR',c02,NULL FROM r WHERE NULLIF(TRIM(c01),'') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','mandatory_member_id','ERROR',c02,NULL FROM r WHERE NULLIF(TRIM(c02),'') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','mandatory_enrollment_date','ERROR',c02,NULL FROM r WHERE NULLIF(TRIM(c03),'') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','mandatory_country','ERROR',c02,NULL FROM r WHERE NULLIF(TRIM(c08),'') IS NULL
  -- ---- shape / length ----
  UNION ALL SELECT _file_name,_file_row_no,'members','member_id_not_numeric','ERROR',c02,c02 FROM r WHERE c02 IS NOT NULL AND NOT REGEXP_LIKE(TRIM(c02),'[0-9]+')
  UNION ALL SELECT _file_name,_file_row_no,'members','member_id_length_outlier','WARN',c02,c02 FROM r WHERE REGEXP_LIKE(TRIM(c02),'[0-9]+') AND LENGTH(TRIM(c02)) <> 6
  UNION ALL SELECT _file_name,_file_row_no,'members','max_length_member_name','ERROR',c02,LEFT(c01,30) FROM r WHERE LENGTH(c01) > 255
  -- ---- dates ----
  UNION ALL SELECT _file_name,_file_row_no,'members','invalid_enrollment_date','ERROR',c02,c03 FROM r WHERE c03 IS NOT NULL AND TRY_TO_DATE(c03,'YYYYMMDD') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','invalid_last_flight_date','ERROR',c02,c04 FROM r WHERE c04 IS NOT NULL AND TRY_TO_DATE(c04,'YYYYMMDD') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','enrollment_in_future','ERROR',c02,c03 FROM r WHERE TRY_TO_DATE(c03,'YYYYMMDD') > _file_date
  UNION ALL SELECT _file_name,_file_row_no,'members','last_flight_in_future','ERROR',c02,c04 FROM r WHERE TRY_TO_DATE(c04,'YYYYMMDD') > _file_date
  UNION ALL SELECT _file_name,_file_row_no,'members','flight_before_enrollment','WARN',c02,c04 FROM r WHERE TRY_TO_DATE(c04,'YYYYMMDD') < TRY_TO_DATE(c03,'YYYYMMDD')
  -- ---- DOB: 7-digit values lost a leading zero (sample: 3051985) ----
  UNION ALL SELECT _file_name,_file_row_no,'members','dob_leading_zero_repaired','WARN',c02,c10 FROM r WHERE LENGTH(c10) = 7
  UNION ALL SELECT _file_name,_file_row_no,'members','invalid_dob','ERROR',c02,c10 FROM r WHERE c10 IS NOT NULL AND TRY_TO_DATE(LPAD(c10,8,'0'),'DDMMYYYY') IS NULL
  UNION ALL SELECT _file_name,_file_row_no,'members','dob_in_future','ERROR',c02,c10 FROM r WHERE TRY_TO_DATE(LPAD(c10,8,'0'),'DDMMYYYY') >= _file_date
  UNION ALL SELECT _file_name,_file_row_no,'members','dob_implausible_age','ERROR',c02,c10 FROM r WHERE DATEDIFF('year',TRY_TO_DATE(LPAD(c10,8,'0'),'DDMMYYYY'),_file_date) > 120
  -- ---- enumerations / reference data ----
  UNION ALL SELECT _file_name,_file_row_no,'members','invalid_active_flag','ERROR',c02,c11 FROM r WHERE c11 IS NOT NULL AND UPPER(c11) NOT IN ('A','I')
  UNION ALL SELECT _file_name,_file_row_no,'members','unknown_tier_code','WARN',c02,c05 FROM r WHERE c05 IS NOT NULL AND UPPER(c05) NOT IN ('GLD','SLV','PLT','BRZ')
  UNION ALL SELECT r._file_name,r._file_row_no,'members','unknown_country','ERROR',r.c02,r.c08 FROM r
            LEFT JOIN SKYPOINTS.STG.REF_COUNTRY c ON c.source_code = UPPER(TRIM(r.c08)) WHERE r.c08 IS NOT NULL AND c.source_code IS NULL
  UNION ALL SELECT r._file_name,r._file_row_no,'members','country_code_normalised','WARN',r.c02,r.c08 FROM r
            JOIN SKYPOINTS.STG.REF_COUNTRY c ON c.source_code = UPPER(TRIM(r.c08)) WHERE c.source_code <> c.country_code
  -- ---- key-column uniqueness: duplicates within the file (spec key is Member Name; true business key is Member ID) ----
  UNION ALL SELECT _file_name,_file_row_no,'members','duplicate_member_id','WARN',c02,c02
            FROM r QUALIFY COUNT(*) OVER (PARTITION BY c02) > 1
  UNION ALL SELECT _file_name,_file_row_no,'members','shared_member_name','WARN',c02,c01
            FROM r QUALIFY COUNT(DISTINCT c02) OVER (PARTITION BY LOWER(c01)) > 1;

  -- ---- file-level circuit breaker ----
  SELECT COUNT(*) INTO :v_total FROM SKYPOINTS.RAW.RAW_MEMBER_FILE WHERE record_type='D' AND _file_date = :P_FILE_DATE;
  SELECT COUNT(DISTINCT file_row_no) INTO :v_err FROM SKYPOINTS.DQ.DQ_REJECT d
    WHERE feed='members' AND severity='ERROR' AND file_name IN
          (SELECT DISTINCT _file_name FROM SKYPOINTS.RAW.RAW_MEMBER_FILE WHERE _file_date = :P_FILE_DATE);
  SELECT COUNT(DISTINCT file_row_no) INTO :v_warn FROM SKYPOINTS.DQ.DQ_REJECT
    WHERE feed='members' AND severity='WARN' AND file_name IN
          (SELECT DISTINCT _file_name FROM SKYPOINTS.RAW.RAW_MEMBER_FILE WHERE _file_date = :P_FILE_DATE);
  v_rate := IFF(v_total = 0, 0, v_err / v_total);
  v_status := IFF(v_rate > :P_MAX_REJECT_RATE, 'FAILED', 'PASSED');
  INSERT INTO SKYPOINTS.DQ.DQ_RUN_SUMMARY (file_name,feed,rows_read,rows_error,rows_warn,reject_rate,status)
    VALUES ('date=' || :P_FILE_DATE::STRING, 'members', :v_total, :v_err, :v_warn, :v_rate, :v_status);
  -- the orchestrator must stop here on FAILED and NOT call SP_LOAD_MEMBERS
  RETURN v_status;
END;
$$;

-- Monitoring: trend of reject rate and top failing rules (feeds a dashboard / alert)
CREATE OR REPLACE VIEW VW_DQ_TOP_RULES AS
SELECT DATE_TRUNC('day', detected_at) AS day, feed, rule, severity, COUNT(*) AS n
FROM DQ_REJECT GROUP BY 1,2,3,4 ORDER BY day DESC, n DESC;

-- Reconciliation: raw detail rows = loaded + rejected (nothing silently lost)
-- SELECT (SELECT COUNT(*) FROM RAW.RAW_MEMBER_FILE WHERE record_type='D' AND _file_date=:d)
--      = (SELECT COUNT(*) FROM STG.STG_MEMBER WHERE _file_date=:d) AS staging_matches_raw;
