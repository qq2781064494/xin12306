#!/usr/bin/env python3
"""Exercise next-day boarding, local simulated issuance, and repeat-generation safety."""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import shutil
import time
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]


def seed_challenge(challenge, container="redis"):
    """在本机或容器中写入短时验收验证码，口令只通过环境传递。"""
    env = os.environ.copy()
    if env.get("REDIS_PASSWORD"):
        env["REDISCLI_AUTH"] = env["REDIS_PASSWORD"]
    command = ["redis-cli"]
    if not shutil.which("redis-cli"):
        command = ["docker", "exec", "-e", "REDISCLI_AUTH", container, "redis-cli"]
    subprocess.check_call(
        command + ["-h", "127.0.0.1", "-p", "6379", "-n", "6", "SET", challenge, "1234", "EX", "60"],
        env=env, stdout=subprocess.DEVNULL,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8008")
    parser.add_argument("--redis-container", default="redis")
    args = parser.parse_args()
    token = None

    def request(path, data=None, query=None):
        url = args.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["token"] = token
        body = None if data is None else json.dumps(data).encode()
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=30) as response:
            result = json.load(response)
        if not result.get("success"):
            raise ValueError(f"{path}: {result}")
        return result.get("content")

    # The repository's local member service stores a fixed development code; no SMS provider is called.
    mobile = "19900001206"
    request("/member/member/send-code", dict(mobile=mobile))
    login = request("/member/member/login", dict(mobile=mobile, code="8888"))
    token = login["token"]
    passenger_name = "跨天验收"
    passengers = request("/member/passenger/query-mine")
    if not any(p["idCard"] == "110101199001011234" for p in passengers):
        request("/member/passenger/save", dict(name=passenger_name, idCard="110101199001011234", type="1"))
        passengers = request("/member/passenger/query-mine")
    passenger = next(p for p in passengers if p["idCard"] == "110101199001011234")
    if passenger["name"] != passenger_name:
        # Repair only this script's own fixture after an earlier failed development run.
        request("/member/passenger/save", dict(id=passenger["id"], name=passenger_name,
                                              idCard=passenger["idCard"], type="1"))
        passenger = next(p for p in request("/member/passenger/query-mine") if p["id"] == passenger["id"])
    assert passenger["name"] == passenger_name, "Member connection did not preserve UTF-8"
    run_day = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    boarding_day = run_day + dt.timedelta(days=1)

    def route(day):
        result = request("/business/daily-train-ticket/query-list",
                         query=dict(page=1, size=100, trainCode="D1", start="武昌", end="长沙", date=day.isoformat()))
        if len(result["list"]) != 1:
            raise ValueError(f"Expected one D1 run boarding on {day}, received {result}")
        return result["list"][0]

    original = route(boarding_day)
    assert original["date"] == run_day.isoformat(), original
    assert original["departureDate"] == boarding_day.isoformat(), original
    following = route(boarding_day + dt.timedelta(days=1))
    assert following["date"] == boarding_day.isoformat(), following
    print(f"Validated boarding {boarding_day} uses D1 run {run_day}", flush=True)
    challenge = "railway-smoke-" + uuid.uuid4().hex
    seed_challenge(challenge, args.redis_container)
    order_id = request("/business/confirm-order/do", dict(
        dailyTrainTicketId=original["id"], date=original["date"], trainCode="D1",
        start="武昌", end="长沙", imageCodeToken=challenge, imageCode="1234", lineNumber=0,
        tickets=[dict(passengerId=passenger["id"], passengerName=passenger["name"], seatTypeCode="2")],
    ))
    print(f"Submitted simulated order {order_id}", flush=True)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        result = request("/business/confirm-order/query-line-count/" + str(order_id))
        if result == -1:
            break
        if result in (-2, -3):
            raise ValueError(f"Order failed with terminal result {result}")
        time.sleep(0.5)
    else:
        raise ValueError("Timed out waiting for simulated issuance")
    after = route(boarding_day)
    assert after["edz"] == original["edz"] - 1, (original, after)
    assert route(boarding_day + dt.timedelta(days=1))["edz"] == following["edz"], "Stock leaked into the following run"
    request("/business/admin/daily-train/gen-daily/" + run_day.isoformat())
    regenerated = route(boarding_day)
    assert regenerated["id"] == after["id"] and regenerated["edz"] == after["edz"], "Generation reset reserved stock"
    tickets = request("/member/ticket/query-list", query=dict(page=1, size=100))["list"]
    issued = next(t for t in tickets if t["trainCode"] == "D1" and t["trainDate"] == run_day.isoformat())
    assert issued["departureDate"] == boarding_day.isoformat(), issued
    assert issued["arrivalDate"] == boarding_day.isoformat(), issued
    summary = dict(train="D1", run_date=original["date"], boarding_date=after["departureDate"],
                   arrival_date=issued["arrivalDate"], order_id=str(order_id), inventory_before=original["edz"],
                   inventory_after=after["edz"], following_run_unchanged=True,
                   repeated_generation_preserved_ids_and_stock=True)
    target = ROOT / "log" / "railway-local"
    target.mkdir(parents=True, exist_ok=True)
    (target / "smoke-result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    # Local browser verification can reuse this login; do not print credentials in tool output.
    (target / "browser-session.json").write_text(json.dumps(dict(member=login, params=dict(
        date=boarding_day.isoformat(), start="武昌", end="长沙")), ensure_ascii=False))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
