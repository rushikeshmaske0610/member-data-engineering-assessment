# Design notes
**Why Python + SQL?** SQL is the production path (pushdown, scale). Python is the executable specification: it runs offline, proves the logic with tests, and is the demo fallback.

**Latest record wins** – ordering `(file_date, last_flight_date, row_no)`; applied (1) within a file via window/dict, (2) across days via MERGE guarded by `src._file_date >= tgt._file_date`.
**Country moves** – upsert into the new country table, delete from the old one in the same transaction; audit row written to `MEMBER_COUNTRY_MOVE` (Python) – add the same in SQL if history is needed.
**Redemption join** – key `member_id`; join to the one-row-per-member golden table so it cannot fan out; LEFT JOIN keeps orphans visible (`is_orphan`).
**Future work** – SCD2 member history, Great Expectations/dbt tests in CI, alerting on `DQ_RUN_SUMMARY.status='FAILED'`, PII masking policy on DOB.
