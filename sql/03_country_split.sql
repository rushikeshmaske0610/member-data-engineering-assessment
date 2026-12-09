-- =====================================================================
-- 03  COUNTRY SPLIT with "latest record wins"            Deliverables #1, #3
-- =====================================================================
USE SCHEMA SKYPOINTS.CORE;

-- 3a. Golden table: exactly ONE current row per member (the source of truth).
CREATE TABLE IF NOT EXISTS MEMBER_CURRENT LIKE SKYPOINTS.STG.STG_MEMBER;
ALTER TABLE MEMBER_CURRENT ADD CONSTRAINT pk_member PRIMARY KEY (member_id);   -- informational in Snowflake; enforced by the MERGE + DQ checks
ALTER TABLE MEMBER_CURRENT CLUSTER BY (country_code);

-- 3b. Country-specific target tables are created from reference data (no hand-written DDL per country).
--     Same shape as MEMBER_CURRENT, so adding a country = one INSERT into REF_COUNTRY.
CREATE OR REPLACE PROCEDURE SP_ENSURE_COUNTRY_TABLES() RETURNS STRING LANGUAGE SQL AS
$$
DECLARE c CURSOR FOR SELECT DISTINCT target_table FROM SKYPOINTS.STG.REF_COUNTRY;
BEGIN
  FOR r IN c DO
    EXECUTE IMMEDIATE 'CREATE TABLE IF NOT EXISTS SKYPOINTS.CORE.' || r.target_table ||
                      ' LIKE SKYPOINTS.CORE.MEMBER_CURRENT';
  END FOR;
  RETURN 'ok';
END;
$$;

-- 3c. Latest-record-wins MERGE into the golden table (idempotent, incremental by file date).
--     Rank: newest file, then newest last-flight date, then last row in file (deterministic).
CREATE OR REPLACE PROCEDURE SP_LOAD_MEMBERS(P_FILE_DATE DATE) RETURNS STRING LANGUAGE SQL AS
$$
BEGIN
  -- only rows that passed DQ (see 05_data_quality.sql) are eligible
  MERGE INTO SKYPOINTS.CORE.MEMBER_CURRENT t
  USING (
      SELECT * FROM SKYPOINTS.STG.STG_MEMBER s
      WHERE s._file_date = :P_FILE_DATE
        AND s.country_code IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM SKYPOINTS.DQ.DQ_REJECT d
                        WHERE d.file_name = s._file_name AND d.file_row_no = s._file_row_no AND d.severity = 'ERROR')
      QUALIFY ROW_NUMBER() OVER (PARTITION BY s.member_id
                                 ORDER BY s._file_date DESC, s.last_flight_date DESC NULLS LAST, s._file_row_no DESC) = 1
  ) src
  ON t.member_id = src.member_id
  -- a late-arriving OLDER file must never overwrite newer data
  WHEN MATCHED AND src._file_date >= t._file_date THEN UPDATE SET
       t.member_name = src.member_name, t.enrollment_date = src.enrollment_date,
       t.last_flight_date = src.last_flight_date, t.tier_code = src.tier_code, t.agent_name = src.agent_name,
       t.state = src.state, t.country_raw = src.country_raw, t.country_code = src.country_code,
       t.post_code = src.post_code, t.dob = src.dob, t.is_active = src.is_active, t.age = src.age,
       t.stale_member = src.stale_member, t._file_name = src._file_name, t._file_row_no = src._file_row_no,
       t._file_date = src._file_date
  WHEN NOT MATCHED THEN INSERT
       (member_name, member_id, enrollment_date, last_flight_date, tier_code, agent_name, state, country_raw,
        country_code, post_code, dob, is_active, age, stale_member, _file_name, _file_row_no, _file_date)
       VALUES (src.member_name, src.member_id, src.enrollment_date, src.last_flight_date, src.tier_code,
        src.agent_name, src.state, src.country_raw, src.country_code, src.post_code, src.dob, src.is_active,
        src.age, src.stale_member, src._file_name, src._file_row_no, src._file_date);
  RETURN 'merged';
END;
$$;

-- 3d. Fan out to country tables. For each country: MERGE in the members whose CURRENT country is that
--     country, then DELETE members that no longer belong (they moved) -> a member is never in two tables.
CREATE OR REPLACE PROCEDURE SP_SPLIT_BY_COUNTRY() RETURNS STRING LANGUAGE SQL AS
$$
DECLARE c CURSOR FOR SELECT DISTINCT country_code, target_table FROM SKYPOINTS.STG.REF_COUNTRY;
BEGIN
  CALL SKYPOINTS.CORE.SP_ENSURE_COUNTRY_TABLES();
  FOR r IN c DO
    EXECUTE IMMEDIATE
      'MERGE INTO SKYPOINTS.CORE.' || r.target_table || ' t USING ' ||
      '(SELECT * FROM SKYPOINTS.CORE.MEMBER_CURRENT WHERE country_code = ''' || r.country_code || ''') s ' ||
      'ON t.member_id = s.member_id ' ||
      'WHEN MATCHED AND s._file_date >= t._file_date THEN UPDATE SET ' ||
      '  t.member_name=s.member_name, t.last_flight_date=s.last_flight_date, t.tier_code=s.tier_code, ' ||
      '  t.agent_name=s.agent_name, t.state=s.state, t.post_code=s.post_code, t.dob=s.dob, ' ||
      '  t.is_active=s.is_active, t.age=s.age, t.stale_member=s.stale_member, t._file_date=s._file_date ' ||
      'WHEN NOT MATCHED THEN INSERT VALUES (s.member_name, s.member_id, s.enrollment_date, s.last_flight_date, ' ||
      '  s.tier_code, s.agent_name, s.state, s.country_raw, s.country_code, s.post_code, s.dob, s.is_active, ' ||
      '  s.age, s.stale_member, s._file_name, s._file_row_no, s._file_date, s._loaded_at)';
    -- remove members who moved away from this country
    EXECUTE IMMEDIATE
      'DELETE FROM SKYPOINTS.CORE.' || r.target_table || ' t USING SKYPOINTS.CORE.MEMBER_CURRENT m ' ||
      'WHERE t.member_id = m.member_id AND m.country_code <> ''' || r.country_code || '''';
  END FOR;
  RETURN 'split complete';
END;
$$;

-- Cross-country convenience view
CREATE OR REPLACE VIEW VW_MEMBER_ALL AS
SELECT * FROM MEMBER_CURRENT;   -- single table is the union by construction
