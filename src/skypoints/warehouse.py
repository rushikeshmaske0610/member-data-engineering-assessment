"""Local SQLite stand-in for Snowflake so the whole flow can be run and tested
anywhere. The SQL in /sql is the production equivalent (MERGE + dynamic tables)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .countries import all_country_codes, target_table
from .models import Member, Redemption

MEMBER_COLS = ("member_id, member_name, enrollment_date, last_flight_date, tier_code, agent_name, state, "
               "country_code, post_code, dob, is_active, age, stale_member, source_file_date")


class Warehouse:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self._create()

    def _create(self) -> None:
        for cc in all_country_codes():           # country tables are created dynamically from reference data
            self.db.execute(f"""CREATE TABLE IF NOT EXISTS {target_table(cc)} (
                member_id TEXT PRIMARY KEY, member_name TEXT NOT NULL, enrollment_date TEXT NOT NULL,
                last_flight_date TEXT, tier_code TEXT, agent_name TEXT, state TEXT, country_code TEXT NOT NULL,
                post_code INTEGER, dob TEXT, is_active TEXT, age INTEGER, stale_member INTEGER,
                source_file_date TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS FACT_REDEMPTION (
            txn_id TEXT PRIMARY KEY, member_id TEXT NOT NULL, txn_date TEXT NOT NULL, partner TEXT NOT NULL,
            miles_redeemed INTEGER NOT NULL, status TEXT NOT NULL, feed_date TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS MEMBER_COUNTRY_MOVE (
            member_id TEXT, from_country TEXT, to_country TEXT, moved_on TEXT)""")
        self.db.commit()

    def current_country(self, member_id: str) -> str | None:
        for cc in all_country_codes():
            if self.db.execute(f"SELECT 1 FROM {target_table(cc)} WHERE member_id=?", (member_id,)).fetchone():
                return cc
        return None

    def upsert_members(self, members: list[Member]) -> dict:
        """Idempotent. A member that moved country is DELETED from the old country
        table and UPSERTED into the new one in the same transaction, so a member
        never appears in two country tables."""
        stats = {"inserted": 0, "updated": 0, "moved": 0, "ignored_stale": 0}
        with self.db:
            for m in members:
                old = self.current_country(m.member_id)
                if old is not None:
                    prev = self.db.execute(
                        f"SELECT source_file_date FROM {target_table(old)} WHERE member_id=?", (m.member_id,)
                    ).fetchone()[0]
                    if prev > m.file_date.isoformat():      # an older file replayed late must not overwrite newer data
                        stats["ignored_stale"] += 1
                        continue
                    if old != m.country_code:
                        self.db.execute(f"DELETE FROM {target_table(old)} WHERE member_id=?", (m.member_id,))
                        self.db.execute("INSERT INTO MEMBER_COUNTRY_MOVE VALUES (?,?,?,?)",
                                        (m.member_id, old, m.country_code, m.file_date.isoformat()))
                        stats["moved"] += 1
                    else:
                        stats["updated"] += 1
                else:
                    stats["inserted"] += 1
                self.db.execute(
                    f"""INSERT INTO {target_table(m.country_code)} ({MEMBER_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(member_id) DO UPDATE SET
                          member_name=excluded.member_name, enrollment_date=excluded.enrollment_date,
                          last_flight_date=excluded.last_flight_date, tier_code=excluded.tier_code,
                          agent_name=excluded.agent_name, state=excluded.state, country_code=excluded.country_code,
                          post_code=excluded.post_code, dob=excluded.dob, is_active=excluded.is_active,
                          age=excluded.age, stale_member=excluded.stale_member,
                          source_file_date=excluded.source_file_date""",
                    (m.member_id, m.member_name, m.enrollment_date.isoformat(),
                     m.last_flight_date.isoformat() if m.last_flight_date else None, m.tier_code, m.agent_name,
                     m.state, m.country_code, m.post_code, m.dob.isoformat() if m.dob else None, m.is_active,
                     m.age, None if m.stale_member is None else int(m.stale_member), m.file_date.isoformat()))
        return stats

    def upsert_redemptions(self, rows: list[Redemption]) -> int:
        """Keyed on txn_id; the newest feed wins so PENDING -> COMPLETED updates flow through."""
        with self.db:
            for r in rows:
                self.db.execute(
                    """INSERT INTO FACT_REDEMPTION VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(txn_id) DO UPDATE SET status=excluded.status,
                         miles_redeemed=excluded.miles_redeemed, feed_date=excluded.feed_date
                       WHERE excluded.feed_date >= FACT_REDEMPTION.feed_date""",
                    (r.txn_id, r.member_id, r.txn_date.isoformat(), r.partner, r.miles_redeemed,
                     r.status, r.feed_date.isoformat()))
        return len(rows)

    def all_member_ids(self) -> set[str]:
        ids: set[str] = set()
        for cc in all_country_codes():
            ids |= {r[0] for r in self.db.execute(f"SELECT member_id FROM {target_table(cc)}")}
        return ids

    def create_member_view(self) -> None:
        """Union view over all country tables: the join target for redemptions."""
        union = " UNION ALL ".join(f"SELECT * FROM {target_table(cc)}" for cc in all_country_codes())
        self.db.execute("DROP VIEW IF EXISTS VW_MEMBER_ALL")
        self.db.execute(f"CREATE VIEW VW_MEMBER_ALL AS {union}")
        self.db.execute("DROP VIEW IF EXISTS VW_REDEMPTION_MEMBER")
        self.db.execute("""CREATE VIEW VW_REDEMPTION_MEMBER AS
            SELECT r.txn_id, r.txn_date, r.partner, r.miles_redeemed, r.status, r.feed_date,
                   r.member_id, m.member_name, m.tier_code, m.country_code, m.stale_member,
                   CASE WHEN m.member_id IS NULL THEN 1 ELSE 0 END AS is_orphan
            FROM FACT_REDEMPTION r LEFT JOIN VW_MEMBER_ALL m USING (member_id)""")
        self.db.commit()
