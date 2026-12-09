import tempfile
import unittest
from datetime import date
from pathlib import Path

from skypoints.countries import normalise_country, target_table
from skypoints.dq_report import DQBatchFailed
from skypoints.models import ERROR, WARN
from skypoints.parsing import parse_member_file, parse_redemption_feed
from skypoints.pipeline import run_members, run_redemptions
from skypoints.transform import compute_age, is_stale, latest_record_wins
from skypoints.validation import DQConfig, validate_member, validate_redemption_doc
from skypoints.warehouse import Warehouse

HDR = "|H|Member_Name|Member_Id|Enrollment_Date|Last_Flight_Date|Tier_Code|Agent_Name|State|Country|DOB|Is_Active\n"
FD = date(2024, 1, 15)


def write(tmp, name, text):
    p = Path(tmp) / name
    p.write_text(text)
    return str(p)


def one(line, cfg=None):
    with tempfile.TemporaryDirectory() as t:
        _, recs, _ = parse_member_file(write(t, "members_20240115.txt", HDR + line + "\n"))
    return validate_member(recs[0], FD, cfg or DQConfig())


class TestDerived(unittest.TestCase):
    def test_age_before_and_after_birthday(self):
        self.assertEqual(compute_age(date(1985, 5, 3), date(2024, 5, 2)), 38)
        self.assertEqual(compute_age(date(1985, 5, 3), date(2024, 5, 3)), 39)

    def test_stale_boundary_is_strictly_greater_than_90(self):
        self.assertFalse(is_stale(date(2023, 10, 17), date(2010, 1, 1), FD))  # exactly 90 days
        self.assertTrue(is_stale(date(2023, 10, 16), date(2010, 1, 1), FD))   # 91 days

    def test_never_flown_uses_enrollment(self):
        self.assertFalse(is_stale(None, date(2024, 1, 1), FD))
        self.assertTrue(is_stale(None, date(2020, 1, 1), FD))


class TestParsing(unittest.TestCase):
    def test_wrapped_header_from_design_doc_is_joined(self):
        text = ("|H|Member_Name|Member_Id|Enrollment_Date|Last_Flight_Date|Tier_Code|Agent_Name|State|Country\n"
                "|DOB|Is_Active\n|D|Elena|223457|20101012|20121013|GLD|Sam|CA|USA|03051985|A\n")
        with tempfile.TemporaryDirectory() as t:
            cols, recs, issues = parse_member_file(write(t, "members_20240115.txt", text))
        self.assertEqual(len(cols), 10)
        self.assertEqual(recs[0].fields["country"], "USA")

    def test_column_count_mismatch_is_flagged(self):
        m, issues = one("|D|Elena|223457|20101012")
        self.assertIsNone(m)
        self.assertEqual(issues[0].rule, "column_count_mismatch")

    def test_redemption_formats(self):
        with tempfile.TemporaryDirectory() as t:
            nd = write(t, "a.json", '{"member_id":"1"}\n{"member_id":"2"}\nnot json\n')
            self.assertEqual([d is None for _, d, _ in parse_redemption_feed(nd)], [False, False, True])
            arr = write(t, "b.json", '[{"member_id":"1"},{"member_id":"2"}]')
            self.assertEqual(len(list(parse_redemption_feed(arr))), 2)


class TestMemberValidation(unittest.TestCase):
    def test_sample_row_is_valid_with_warnings(self):
        m, issues = one("|D|Elena|223457|20101012|20121013|GLD|Sam|CA|USA|03051985|A")
        self.assertIsNotNone(m)
        self.assertEqual(m.country_code, "US")
        self.assertTrue(all(i.severity == WARN for i in issues))

    def test_short_member_id_from_sample_is_warned_not_rejected(self):
        m, issues = one("|D|Jacob|2256|20101012|20121013|SLV|Sam|VIC|AU|03051985|A")
        self.assertIsNotNone(m)
        self.assertIn("member_id_length_outlier", [i.rule for i in issues])

    def test_mandatory_fields(self):
        for line, rule in [("|D||1|20101012|||||USA||A", "mandatory_member_name"),
                           ("|D|X||20101012|||||USA||A", "mandatory_member_id"),
                           ("|D|X|1||||||USA||A", "mandatory_enrollment_date"),
                           ("|D|X|1|20101012|||||||A", "mandatory_country")]:
            m, issues = one(line)
            self.assertIsNone(m, line)
            self.assertIn(rule, [i.rule for i in issues])

    def test_bad_values_rejected(self):
        cases = {
            "|D|X|12ab|20101012|||||USA||A": "member_id_not_numeric",
            "|D|X|1|20101399|||||USA||A": "invalid_enrollment_date",
            "|D|X|1|20301012|||||USA||A": "enrollment_in_future",
            "|D|X|1|20101012|||||MARS||A": "unknown_country",
            "|D|X|1|20101012|||||USA||Z": "invalid_active_flag",
            "|D|X|1|20101012|||||USA|31021985|A": "invalid_dob",
            "|D|X|1|20101012|||||USA|01012030|A": "dob_in_future",
            "|D|X|1|20101012|||||USA|01011850|A": "dob_implausible_age",
            "|D|" + "N" * 256 + "|1|20101012|||||USA||A": "max_length_member_name",
        }
        for line, rule in cases.items():
            m, issues = one(line)
            self.assertIsNone(m, rule)
            self.assertIn(rule, [i.rule for i in issues], rule)

    def test_dob_leading_zero_repair_is_reported(self):
        m, issues = one("|D|X|223457|20101012|||||USA|3051985|A")
        self.assertEqual(m.dob, date(1985, 5, 3))
        self.assertIn("dob_leading_zero_repaired", [i.rule for i in issues])

    def test_unknown_tier_is_warning(self):
        m, issues = one("|D|X|223457|20101012||ZZZ|||USA||A")
        self.assertIsNotNone(m)
        self.assertIn("unknown_tier_code", [i.rule for i in issues])


class TestRedemptionValidation(unittest.TestCase):
    good = {"member_id": "1", "feed_date": "20240115", "redemptions": [
        {"txn_id": "A", "txn_date": "20240110", "partner": "P", "miles_redeemed": 100, "status": "COMPLETED"}]}

    def test_valid(self):
        rows, issues = validate_redemption_doc(1, self.good, DQConfig())
        self.assertEqual(len(rows), 1)
        self.assertEqual(issues, [])

    def test_bad_redemption_rejected_but_siblings_load(self):
        doc = dict(self.good)
        doc["redemptions"] = self.good["redemptions"] + [
            {"txn_id": "B", "txn_date": "20240110", "partner": "P", "miles_redeemed": -5, "status": "COMPLETED"},
            {"txn_id": "C", "txn_date": "20240110", "partner": "P", "miles_redeemed": "9", "status": "WAT"}]
        rows, issues = validate_redemption_doc(1, doc, DQConfig())
        self.assertEqual([r.txn_id for r in rows], ["A"])
        self.assertEqual({i.rule for i in issues}, {"invalid_miles", "invalid_txn_status"})

    def test_non_object_and_missing_member(self):
        self.assertEqual(validate_redemption_doc(1, None, DQConfig())[1][0].rule, "invalid_json")
        self.assertEqual(validate_redemption_doc(1, {"feed_date": "20240115"}, DQConfig())[1][0].rule,
                         "mandatory_member_id")


class TestLatestWinsAndMoves(unittest.TestCase):
    def _load(self, wh, date_str, lines):
        with tempfile.TemporaryDirectory() as t:
            p = write(t, f"members_{date_str}.txt", HDR + "\n".join(lines) + "\n")
            return run_members(p, wh, Path(t) / "out", None, DQConfig(max_reject_rate=1.0))

    def test_latest_record_wins_within_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = write(t, "members_20240115.txt", HDR +
                      "|D|Old|100001|20100101|20200101|SLV|S|X|IND|01011990|A\n"
                      "|D|New|100001|20100101|20230101|GLD|S|X|USA|01011990|A\n")
            wh = Warehouse()
            r = run_members(p, wh, Path(t), None, DQConfig())
        self.assertEqual(r["load"]["inserted"], 1)
        self.assertEqual(wh.current_country("100001"), "US")
        self.assertEqual(wh.db.execute("SELECT COUNT(*) FROM TABLE_INDIA").fetchone()[0], 0)

    def test_member_moving_country_across_days_leaves_old_table(self):
        wh = Warehouse()
        self._load(wh, "20240115", ["|D|Ravi|223458|20101012|20231201|SLV|S|TN|IND|03051985|A"])
        r = self._load(wh, "20240116", ["|D|Ravi|223458|20101012|20240110|SLV|S|ON|CAN|03051985|A"])
        self.assertEqual(r["load"]["moved"], 1)
        self.assertEqual(wh.current_country("223458"), "CA")
        self.assertEqual(wh.db.execute("SELECT COUNT(*) FROM TABLE_INDIA").fetchone()[0], 0)
        self.assertEqual(wh.db.execute("SELECT COUNT(*) FROM MEMBER_COUNTRY_MOVE").fetchone()[0], 1)

    def test_replayed_older_file_does_not_overwrite_newer_data(self):
        wh = Warehouse()
        self._load(wh, "20240116", ["|D|Ravi|223458|20101012|20240110|SLV|S|ON|CAN|03051985|A"])
        r = self._load(wh, "20240115", ["|D|Ravi|223458|20101012|20231201|SLV|S|TN|IND|03051985|A"])
        self.assertEqual(r["load"]["ignored_stale"], 1)
        self.assertEqual(wh.current_country("223458"), "CA")

    def test_reload_same_file_is_idempotent(self):
        wh = Warehouse()
        line = ["|D|Ravi|223458|20101012|20231201|SLV|S|TN|IND|03051985|A"]
        self._load(wh, "20240115", line)
        r = self._load(wh, "20240115", line)
        self.assertEqual(r["load"]["updated"], 1)
        self.assertEqual(wh.db.execute("SELECT COUNT(*) FROM TABLE_INDIA").fetchone()[0], 1)


class TestCircuitBreakerAndJoin(unittest.TestCase):
    def test_dirty_file_is_blocked_and_nothing_loaded(self):
        wh = Warehouse()
        with tempfile.TemporaryDirectory() as t:
            p = write(t, "members_20240115.txt", HDR +
                      "|D|A|1|20101012|||||USA||A\n|D|B|x|20101012|||||USA||A\n")
            with self.assertRaises(DQBatchFailed):
                run_members(p, wh, Path(t), None, DQConfig(max_reject_rate=0.2))
            self.assertTrue((Path(t) / "rejects_members.csv").exists())   # reject file still written
        self.assertEqual(wh.all_member_ids(), set())

    def test_redemption_join_and_orphans(self):
        wh = Warehouse()
        with tempfile.TemporaryDirectory() as t:
            m = write(t, "members_20240115.txt", HDR + "|D|Elena|223457|20101012|20121013|GLD|S|CA|USA|03051985|A\n")
            run_members(m, wh, Path(t), None, DQConfig())
            r = write(t, "r.json",
                      '{"member_id":"223457","feed_date":"20240115","redemptions":[{"txn_id":"T1","txn_date":"20240110","partner":"P","miles_redeemed":10,"status":"PENDING"}]}\n'
                      '{"member_id":"999999","feed_date":"20240115","redemptions":[{"txn_id":"T2","txn_date":"20240110","partner":"P","miles_redeemed":10,"status":"COMPLETED"}]}\n')
            rep = run_redemptions(r, wh, Path(t), DQConfig())
            self.assertEqual(rep["by_rule"]["orphan_redemption"], {"WARN": 1})
            # PENDING -> COMPLETED next day updates in place (txn_id key, newest feed wins)
            r2 = write(t, "r2.json",
                       '{"member_id":"223457","feed_date":"20240116","redemptions":[{"txn_id":"T1","txn_date":"20240110","partner":"P","miles_redeemed":10,"status":"COMPLETED"}]}\n')
            run_redemptions(r2, wh, Path(t), DQConfig())
        wh.create_member_view()
        rows = {r["txn_id"]: dict(r) for r in wh.db.execute("SELECT * FROM VW_REDEMPTION_MEMBER")}
        self.assertEqual(rows["T1"]["status"], "COMPLETED")
        self.assertEqual(rows["T1"]["country_code"], "US")
        self.assertEqual(rows["T2"]["is_orphan"], 1)


class TestCountries(unittest.TestCase):
    def test_all_sample_spellings(self):
        self.assertEqual([normalise_country(c) for c in ("USA", "IND", "PHIL", "CAN", "AU")],
                         ["US", "IN", "PH", "CA", "AU"])
        self.assertEqual(target_table("IN"), "TABLE_INDIA")


if __name__ == "__main__":
    unittest.main()
