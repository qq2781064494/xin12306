#!/usr/bin/env python3
"""Verify CSA filters and measure warm HTTP latency against the local simulated ticketing stack."""

import argparse
import datetime as dt
import json
from pathlib import Path
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from railway_smoke import seed_challenge

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8008")
    parser.add_argument("--iterations", type=int, default=80)
    parser.add_argument("--book-hard-seat", action="store_true",
                        help="Reserve one simulated K90001 hard seat using the dedicated local test account")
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
            raise ValueError(f"{path}: {result.get('message')}")
        return result["content"]

    # 本项目开发验证码固定，调用本地测试账户，不接入短信服务，也不打印认证凭据。
    request("/member/member/send-code", dict(mobile="19900001206"))
    login = request("/member/member/login", dict(mobile="19900001206", code="8888"))
    token = login["token"]
    day = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date() + dt.timedelta(days=1)
    base = dict(date=day.isoformat(), start="北京", end="上海", passengers=1, limit=20)

    def search(category="ALL", policy="SEATED_ONLY", **extra):
        return request("/business/journey/query", query=dict(base, trainCategory=category, seatPolicy=policy, **extra))

    conventional = search("CONVENTIONAL")
    assert conventional["items"], "Import sql/journey-demo-data.sql and generate daily trains first"
    assert any(item["transferCount"] == 1 for item in conventional["items"]), "Missing conventional transfer"
    for item in conventional["items"]:
        for leg in item["legs"]:
            assert leg["trainType"] not in ("G", "D", "C")
            assert all(offer["code"] != "WZ" and offer["remaining"] > 0 for offer in leg["offers"])

    standing = search("CONVENTIONAL", "STANDING_ONLY")
    assert standing["items"]
    assert all(offer["code"] == "WZ" and offer["remaining"] > 0
               for item in standing["items"] for leg in item["legs"] for offer in leg["offers"])
    allowed = search("CONVENTIONAL", "ALLOW_STANDING")
    assert allowed["items"]
    assert any(offer["code"] == "WZ" for item in allowed["items"] for leg in item["legs"] for offer in leg["offers"])
    high_speed = request("/business/journey/query", query=dict(
        base, start="北京南", end="上海虹桥", trainCategory="HIGH_SPEED", seatPolicy="SEATED_ONLY"))
    assert high_speed["items"]
    assert all(leg["trainType"] in ("G", "D", "C") for item in high_speed["items"] for leg in item["legs"])
    overnight = request("/business/journey/query", query=dict(
        base, start="武昌", end="长沙", trainCategory="HIGH_SPEED", seatPolicy="SEATED_ONLY"))
    assert any(leg["trainCode"] == "D1" and leg["runDate"] < leg["departureDate"]
               for item in overnight["items"] for leg in item["legs"]), "Run and boarding dates were conflated"

    booking = None
    if args.book_hard_seat:
        # 仅对本脚本的虚构 K90001 车次做一次端到端预订，不消耗官方冻结模板的模拟席位。
        leg = next(leg for item in conventional["items"] for leg in item["legs"] if leg["trainCode"] == "K90001")
        before = next(offer["remaining"] for offer in leg["offers"] if offer["code"] == "5")
        passengers = request("/member/passenger/query-mine")
        passenger = next((p for p in passengers if p["idCard"] == "110101199001011234"), None)
        if passenger is None:
            request("/member/passenger/save", dict(name="中转验收", idCard="110101199001011234", type="1"))
            passenger = next(p for p in request("/member/passenger/query-mine") if p["idCard"] == "110101199001011234")
        challenge = "journey-smoke-" + uuid.uuid4().hex
        seed_challenge(challenge)
        order_id = request("/business/confirm-order/do", dict(
            dailyTrainTicketId=leg["ticketId"], date=leg["runDate"], trainCode=leg["trainCode"],
            start=leg["start"], end=leg["end"], imageCodeToken=challenge, imageCode="1234", lineNumber=0,
            tickets=[dict(passengerId=passenger["id"], passengerName=passenger["name"], seatTypeCode="5")]))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = request("/business/confirm-order/query-line-count/" + str(order_id))
            if status == -1:
                break
            if status in (-2, -3):
                raise ValueError(f"Hard-seat booking failed with status {status}")
            time.sleep(.2)
        else:
            raise ValueError("Hard-seat booking timed out")
        after = request("/business/daily-train-ticket/query-list", query=dict(
            date=day.isoformat(), start="北京", end="天津", trainCode="K90001", page=1, size=10))["list"][0]
        assert after["yz"] == before - 1, (before, after["yz"])
        legacy = {key: value for key, value in after.items() if key not in ("yz", "yzPrice")}
        # 模拟旧管理端回传既有字段，新增硬座库存不应因字段缺失被清零。
        request("/business/admin/daily-train-ticket/save", legacy)
        preserved = request("/business/daily-train-ticket/query-list", query=dict(
            date=day.isoformat(), start="北京", end="天津", trainCode="K90001", page=1, size=10))["list"][0]
        assert preserved["yz"] == after["yz"] and preserved["yzPrice"] == after["yzPrice"]
        booking = dict(train="K90001", seat_type="5", inventory_before=before, inventory_after=after["yz"],
                       issued=True, legacy_admin_preserved_hard_seat_stock=True)

    for extra in (dict(trainCategory="INVALID"), dict(passengers=6), dict(date=(day - dt.timedelta(days=2)).isoformat())):
        try:
            request("/business/journey/query", query=dict(base, **extra))
            raise AssertionError(f"Invalid input accepted: {extra}")
        except urllib.error.HTTPError as failure:
            assert failure.code == 400, failure.code

    for _ in range(5):
        search()
    durations, server_times = [], []
    for _ in range(args.iterations):
        start = time.perf_counter()
        result = search()
        durations.append((time.perf_counter() - start) * 1000)
        server_times.append(result["elapsedMillis"])
        assert result["items"]

    def percentiles(values):
        ordered = sorted(values)
        return dict(p50_ms=round(statistics.median(ordered), 3),
                    p95_ms=round(ordered[min(len(ordered) - 1, int(len(ordered) * .95))], 3),
                    max_ms=round(max(ordered), 3))

    summary = dict(
        tested_at=dt.datetime.now(dt.timezone.utc).isoformat(), iterations=args.iterations,
        filters=["HIGH_SPEED", "CONVENTIONAL", "SEATED_ONLY", "ALLOW_STANDING", "STANDING_ONLY"],
        conventional_plans=len(conventional["items"]), standing_plans=len(standing["items"]),
        cross_day_identity_verified=True, invalid_input_rejected=True,
        hard_seat_booking=booking,
        http=percentiles(durations), service=percentiles(server_times),
    )
    output = ROOT / "log" / "railway-local" / "journey-smoke-result.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
