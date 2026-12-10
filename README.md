# SkyPoints Loyalty ETL + Data-Quality Framework

Splits the daily **member flat file** into per-country tables (latest record wins), flattens the partner
**JSON redemption feed**, and gates every load behind a data-quality layer.

```
 flat file / JSON ─► RAW (all strings, lineage) ─► STG (typed + Age, Stale) ─► DQ rules ─┬─► CORE.MEMBER_CURRENT ─► TABLE_<COUNTRY>
                                                                                         ├─► DQ_REJECT (quarantine + reason)
                                                                                         └─► DQ_RUN_SUMMARY (circuit breaker)
 JSON ─► RAW (VARIANT) ─► LATERAL FLATTEN ─► FACT_REDEMPTION ─► VW_REDEMPTION_MEMBER (LEFT JOIN on member_id)
```

## Quick start (stdlib only, Python 3.10+)
```bash
make test     # 22 tests
make demo     # runs the sample files, writes out/dq_report_*.json and out/rejects_*.csv
```

## Deliverables map
| # | Deliverable | Where |
|---|---|---|
| 1 | DDL: raw, staging, country tables | `sql/01_raw_landing.sql`, `sql/02_staging.sql`, `sql/03_country_split.sql` |
| 2 | Age + Stale_Member (>90 days) | `sql/02_staging.sql`, `src/skypoints/transform.py` |
| 3 | Country split, latest record wins | `sql/03_country_split.sql`, `transform.py`, `warehouse.py` |
| 4 | JSON flatten + join to members | `sql/04_redemptions_json.sql`, `parsing.py`, `warehouse.py` |
| 5 | Validations | `sql/05_data_quality.sql`, `validation.py`, `dq_report.py` |

## Data-quality design
1. **Land raw, judge later** – RAW is all-string; a bad row can never fail a billion-row load.
2. **Rules are data, not code paths** – each rule has a stable id, severity (`ERROR` quarantines, `WARN` loads + reports), and the offending value.
3. **Nothing disappears** – raw = loaded + rejected, reconcilable per file. Rejects keep file name + row number for replay.
4. **Circuit breaker** – reject rate above `max_reject_rate` (default 5%) blocks promotion of the whole file.
5. **Idempotent + replay-safe** – MERGE on business keys; a late older file never overwrites newer data.
6. **Repairs are explicit** – e.g. a DOB that lost its leading zero is fixed *and* reported.

### Issues the rules catch in the provided sample
| Observation | Rule |
|---|---|
| Header has 10 columns, spec lists 11 (Post Code) | `schema_drift_post_code` (WARN); header-driven mapping |
| Header wrapped over two lines in the doc | parser joins header lines |
| Country is `USA`/`IND`/`PHIL`/`CAN`/`AU` – mixed alpha-2/3/free text | `country_code_normalised`, `unknown_country` |
| Member IDs `22345`, `2256` vs 6-digit | `member_id_length_outlier` (WARN) |
| DOB `3051985` in staging lost its leading zero | `dob_leading_zero_repaired` |
| Staging column `County` (typo of Country) | header alias map |
| Spec marks *Member Name* as the key column | `shared_member_name` – Member ID is the real key |
| Agent Name blank in most staging rows | optional per spec, so not rejected |
| Post Code typed INT in spec | `invalid_post_code`; INT would drop leading zeros in many countries – prefer STRING in a v2 |

## Assumptions (please confirm with the business)
* DOB format is **DDMMYYYY** (`03051985` = 3 May 1985); configurable in `DQConfig.dob_format`.
* "Latest" = newest file date → newest last-flight date → last row in file.
* Member who never flew: staleness measured from enrollment date.
* Member ID (not name) is the business key.
* Unknown country ⇒ reject (no table to route to); unknown tier ⇒ warning.

## Scaling to billions of rows/day
* Ingest with Snowpipe/`COPY INTO` from external stage; files split ~100–250 MB compressed for parallel load.
* Every step is **set-based SQL on one `_file_date` partition** – no row loops; only the country fan-out loops over ≈200 countries.
* Cluster RAW/STG by `_file_date`, CORE by `country_code`; use a larger warehouse only for the MERGE step.
* Incremental by design: yesterday's data is never re-scanned. Orchestrate with Snowflake Tasks/Airflow: `COPY → SP_RUN_MEMBER_DQ → (gate) → SP_LOAD_MEMBERS → SP_SPLIT_BY_COUNTRY → SP_LOAD_REDEMPTIONS`.
* Single golden table (`MEMBER_CURRENT`) + country tables as derived, rebuildable projections (or secure views if separate physical copies aren't needed).

## Honest limits
The Python pipeline is the executable reference and is fully tested. The Snowflake SQL follows the same logic but was **not executed against a live Snowflake account** in this build – run it in a trial account before the demo and fix any dialect nits.

## Push to GitHub
```bash
git remote add origin git@github.com:<you>/skypoints-dq.git && git push -u origin main
```

## AI usage note
Built with Claude: AI drafted structure, SQL and rules; every rule is covered by a test, and the sample-data anomalies were reviewed manually.
