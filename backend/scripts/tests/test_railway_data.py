"""Check frozen source fidelity, overnight normalization and stable import identities offline."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from railway_data import DEFAULT_DATA, catalog_entries, expansion_candidate, import_sql, load_snapshot, normalize_train, parse_stations


class RailwayDataTest(unittest.TestCase):
    def test_full_directory_preserves_identities_and_skips_unsupported_station_references(self):
        directory = dict(status=True, data=[
            dict(station_train_code="G1(A-B)", train_no="T1"),
            dict(station_train_code="G1(A-B)", train_no="T1"),
            dict(station_train_code="D2(B-C)", train_no="T2"),
            dict(station_train_code="C3(C-UNKNOWN)", train_no="T3"),
        ])
        entries = catalog_entries(directory, {"A", "B", "C"})
        self.assertEqual(["G1", "D2"], [e["station_train_code"] for e in entries])
        self.assertEqual("T1", entries[0]["train_no"])

    def test_expansion_prefers_new_cities_and_does_not_duplicate_an_existing_run_alias(self):
        existing = [dict(code="G1", type="G", source_train_no="T1", stops=[dict(name="A"), dict(name="B")])]
        entries = [
            dict(station_train_code="G11", train_no="T1", from_station="C", to_station="D"),
            dict(station_train_code="G2", train_no="T2", from_station="C", to_station="D"),
            dict(station_train_code="G3", train_no="T3", from_station="A", to_station="B"),
        ]
        chosen = expansion_candidate(entries, existing, dict(A="A", B="B", C="C", D="D"), {"G"}, 500)
        self.assertEqual("G2", chosen["station_train_code"])

    def test_frozen_snapshot_matches_saved_official_responses(self):
        snapshot = load_snapshot(DEFAULT_DATA / "snapshot.json")
        raw_stations = (DEFAULT_DATA / "raw" / "station_name.js").read_text(encoding="utf-8")
        self.assertEqual(snapshot["stations"], parse_stations(raw_stations))
        names = {s["name"] for s in snapshot["stations"]}
        for train in snapshot["trains"]:
            raw = json.loads((DEFAULT_DATA / "raw" / f"timetable-{train['code']}.json").read_text(encoding="utf-8"))
            identity = dict(train_no=train["source_train_no"], from_station=train["stops"][0]["name"],
                            to_station=train["stops"][-1]["name"])
            self.assertEqual(train, normalize_train(train["code"], identity, raw["data"]["data"], names))

    def test_midnight_stop_and_second_day_use_explicit_offsets(self):
        rows = [
            dict(station_no="01", station_name="A", arrive_day_diff="0", arrive_time="----", start_time="23:00"),
            dict(station_no="02", station_name="B", arrive_day_diff="1", arrive_time="23:55", start_time="00:10"),
            dict(station_no="03", station_name="C", arrive_day_diff="2", arrive_time="08:00", start_time="08:00"),
        ]
        identity = dict(train_no="0000D10", from_station="A", to_station="C")
        train = normalize_train("D1", identity, rows, {"A", "B", "C"})
        self.assertEqual(2, train["stops"][1]["departure_day_offset"])
        self.assertEqual("00:15:00", train["stops"][1]["stop_time"])
        self.assertIsNone(train["stops"][1]["km"])
        self.assertIsNone(train["stops"][-1]["out_time"])
        rows[2]["arrive_day_diff"] = "0"
        with self.assertRaises(ValueError):
            normalize_train("D1", identity, rows, {"A", "B", "C"})

    def test_import_keys_survive_reordering_and_daily_tables_are_untouched(self):
        snapshot = load_snapshot(DEFAULT_DATA / "snapshot.json")
        reordered = copy.deepcopy(snapshot)
        reordered["trains"].reverse()
        reordered["stations"].reverse()
        self.assertEqual(sorted(import_sql(snapshot).splitlines()), sorted(import_sql(reordered).splitlines()))
        sql = import_sql(snapshot)
        self.assertNotIn("DELETE FROM daily_", sql)
        self.assertNotIn("DELETE FROM confirm_order", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertIn("WHERE NOT EXISTS", sql)


if __name__ == "__main__":
    unittest.main()
