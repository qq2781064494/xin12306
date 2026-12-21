#!/usr/bin/env python3
"""Verify the automatic daily batch, concurrent rerun reuse and inventory-preserving repeatability."""

import argparse
import datetime as dt
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8008")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()

    def request(path, post=False, params=None):
        if params:
            path += "?" + urllib.parse.urlencode(params)
        # This is the local anonymous admin API; no member login is involved in daily operation.
        req = urllib.request.Request(args.base + path, data=b"" if post else None)
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.load(response)
        if not result.get("success"):
            raise AssertionError(result)
        return result["content"]

    deadline = time.monotonic() + args.timeout
    while True:
        try:
            state = request("/business/admin/daily-train/batch/status")
            if state.get("lastRun"):
                break
        except (urllib.error.URLError, TimeoutError):
            pass
        if time.monotonic() >= deadline:
            raise AssertionError("Automatic startup batch never appeared")
        time.sleep(1)
    assert state["automaticEnabled"] and state["horizonDays"] == 15, state
    assert state["templateCount"] >= 500 and state["nextRunAt"], state
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()

    def sample():
        result = request("/business/admin/daily-train-ticket/query-list", params=dict(
            page=1, size=10, date=today.isoformat(), trainCode="D1", start="武昌", end="长沙"))
        assert len(result["list"]) == 1, result
        route = result["list"][0]
        return dict(id=route["id"], edz=route["edz"], departureDate=route["departureDate"])

    before = sample()
    first = state["lastRun"]["id"]
    if state["lastRun"]["status"] == "RUNNING":
        running = request("/business/admin/daily-train/batch/run", post=True)
        assert running["lastRun"]["id"] == first, "Concurrent click started a second full batch"

    def wait_done(run_id):
        last_print = 0
        while time.monotonic() < deadline:
            state = request("/business/admin/daily-train/batch/status")
            run = state["lastRun"]
            assert run["id"] == run_id, state
            if time.monotonic() - last_print > 10 or run["status"] != "RUNNING":
                print(json.dumps(dict(status=run["status"], completed=run["completedRuns"],
                                      total=run["totalRuns"], created=run["createdRuns"],
                                      skipped=run["skippedRuns"], failed=run["failedRuns"]), ensure_ascii=False), flush=True)
                last_print = time.monotonic()
            if run["status"] != "RUNNING":
                assert run["status"] == "SUCCESS", run
                assert run["completedRuns"] == run["totalRuns"] and run["failedRuns"] == 0, run
                return state
            time.sleep(1)
        raise AssertionError("Daily batch did not finish before timeout")

    initial = wait_done(first)
    assert sample() == before, "The automatic fill reset an existing ticket ID or sold inventory"
    repeated = request("/business/admin/daily-train/batch/run", post=True)
    final = wait_done(repeated["lastRun"]["id"])
    assert final["lastRun"]["createdRuns"] == 0, final
    assert final["lastRun"]["skippedRuns"] == final["lastRun"]["totalRuns"], final
    assert sample() == before, "A manual rerun reset inventory"
    for date in (today, today + dt.timedelta(days=14)):
        runs = request("/business/admin/daily-train/query-list", params=dict(page=1, size=1, date=date.isoformat()))
        assert runs["total"] >= 500, (date, runs["total"])
    result = dict(templates=final["templateCount"], horizon_days=final["horizonDays"],
                  initial_created=initial["lastRun"]["createdRuns"],
                  rerun_created=final["lastRun"]["createdRuns"],
                  rerun_skipped=final["lastRun"]["skippedRuns"],
                  inventory_preserved=before, next_run_at=final["nextRunAt"])
    output = Path(__file__).resolve().parents[1] / "log" / "railway-local" / "batch-smoke-result.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
