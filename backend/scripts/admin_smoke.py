#!/usr/bin/env python3
"""Verify local admin pages' APIs without login and remove only this test's temporary train."""

import argparse
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8008")
    args = parser.parse_args()

    def request(path, data=None, method=None):
        # No token, cookies, member session or internal service credentials are supplied.
        body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        req = urllib.request.Request(args.base + path, data=body, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as response:
            result = json.load(response)
        if not result.get("success"):
            raise AssertionError(f"{path}: {result}")
        return result.get("content")

    checked = []
    for endpoint in [
        "station", "train", "train-station", "train-carriage", "train-seat",
        "daily-train", "daily-train-station", "daily-train-carriage", "daily-train-seat",
        "daily-train-ticket", "sk-token", "confirm-order",
    ]:
        path = f"/business/admin/{endpoint}/query-list?page=1&size=10"
        content = request(path)
        assert isinstance(content["list"], list), path
        checked.append(path)
    for path in ["/business/admin/station/query-all", "/business/admin/train/query-all",
                 "/member/admin/ticket/query-list?page=1&size=10"]:
        request(path)
        checked.append(path)
    print(f"Validated {len(checked)} anonymous admin queries", flush=True)

    code = "ADM" + uuid.uuid4().hex[:10].upper()
    train = dict(code=code, type="G", start="北京南", startPinyin="beijingnan",
                 startTime="08:00:00", end="上海虹桥", endPinyin="shanghaihongqiao", endTime="12:00:00")
    train_id = None
    try:
        request("/business/admin/train/save", train)
        created = next(t for t in request("/business/admin/train/query-all") if t["code"] == code)
        train_id = created["id"]
        assert created["start"] == train["start"] and created["end"] == train["end"]
        request("/business/admin/train/save", dict(train, id=train_id, startTime="08:30:00"))
        updated = next(t for t in request("/business/admin/train/query-all") if t["code"] == code)
        assert updated["startTime"] == "08:30:00", updated
    finally:
        # Delete only the row created by this invocation; real timetables and inventory are untouched.
        if train_id is not None:
            request("/business/admin/train/delete/" + str(train_id), method="DELETE")
    assert not any(t["code"] == code for t in request("/business/admin/train/query-all"))

    for path in ["/member/passenger/query-mine", "/member/ticket/query-list?page=1&size=10",
                 "/business/confirm-order/query-line-count/1"]:
        try:
            request(path)
        except urllib.error.HTTPError as error:
            assert error.code == 401, (path, error.code)
        else:
            raise AssertionError(f"Unexpected anonymous access outside admin: {path}")

    result = dict(anonymous_admin_queries=len(checked), train_create_edit_delete=True,
                  temporary_train_removed=True, member_requests_still_authenticated=True)
    output = Path(__file__).resolve().parents[1] / "log" / "railway-local" / "admin-smoke-result.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
