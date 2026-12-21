#!/usr/bin/env python3
"""Freeze official railway responses and import repeatable timetable templates.

Run from backend/ or any directory; data paths are relative to this script.
Only collection accesses 12306. Import and daily operation use local snapshots.
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import shutil
import tempfile
import time
import urllib.parse
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data" / "railway"
STATION_URL = "https://kyfw.12306.cn/otn/resources/js/framework/station_name.js"
SEARCH_URL = "https://search.12306.cn/search/v1/train/search"
TIMETABLE_URL = "https://kyfw.12306.cn/otn/queryTrainInfo/query"
CATALOG_URL = "https://kyfw.12306.cn/otn/queryTrainInfo/getTrainName"
DEFAULT_CODES = (
    "G1,G2,G3,G4,G5,G6,G7,G8,G101,G102,G103,G104,G105,G106,"
    "D1,D2,D3,D4,D9,D10,D11,D12,D15,D16,D17,D18,D19,D20,D101,D102"
)


def fetch(url):
    # curl uses the workstation's configured certificates/proxy; never disable TLS.
    return subprocess.check_output(
        ["curl", "-fLsS", "--max-time", "30", url], text=True
    )


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_stations(raw):
    # Parse the JS string as data, never execute code from a remote response.
    match = re.fullmatch(r"\s*var\s+station_names\s*=\s*'([^']*)';?\s*", raw)
    if not match:
        raise ValueError("Unexpected official station dictionary format")
    stations = []
    for record in match.group(1).split("@"):
        if not record:
            continue
        fields = record.split("|")
        if len(fields) < 5 or not re.fullmatch(r"[A-Z]{3}", fields[2]):
            raise ValueError(f"Invalid station record: {record}")
        stations.append(dict(name=fields[1], telecode=fields[2],
                             name_pinyin=fields[3], name_py=fields[4].upper()))
    for key in ("name", "telecode"):
        if len({s[key] for s in stations}) != len(stations):
            raise ValueError(f"Duplicate station {key}")
    if not stations:
        raise ValueError("Empty station dictionary")
    return stations


def clock(value):
    if not value or value in ("----", "--:--", "终到站", "始发站"):
        return None
    return dt.datetime.strptime(value, "%H:%M").time()


def normalize_train(code, identity, rows, station_names):
    if not 2 <= len(rows) <= 512:
        raise ValueError(f"{code}: timetable requires 2 to 512 stops")
    rows = sorted(rows, key=lambda r: int(r["station_no"]))
    stops = []
    previous_departure = -1
    for index, row in enumerate(rows, 1):
        name = row["station_name"]
        if name not in station_names:
            raise ValueError(f"{code}: station absent from dictionary: {name}")
        arrival = None if index == 1 else clock(row.get("arrive_time"))
        departure = None if index == len(rows) else clock(row.get("start_time"))
        if (index > 1 and arrival is None) or (index < len(rows) and departure is None):
            raise ValueError(f"{code}: missing arrival/departure at {name}")
        # Official day offsets disambiguate journeys longer than 24 hours.
        day = int(row["arrive_day_diff"])
        arrival_minutes = None if arrival is None else day * 1440 + arrival.hour * 60 + arrival.minute
        departure_day = day
        if arrival and departure and departure < arrival:
            departure_day += 1
        departure_minutes = None if departure is None else departure_day * 1440 + departure.hour * 60 + departure.minute
        first_event = arrival_minutes if arrival_minutes is not None else departure_minutes
        if first_event < previous_departure or day < 0 or departure_day > 14:
            raise ValueError(f"{code}: nonmonotonic timetable at {name}")
        previous_departure = departure_minutes if departure_minutes is not None else arrival_minutes
        stop_minutes = 0 if arrival is None or departure is None else departure_minutes - arrival_minutes
        stops.append(dict(
            index=index, name=name,
            in_time=arrival.isoformat() if arrival else None,
            out_time=departure.isoformat() if departure else None,
            arrival_day_offset=day, departure_day_offset=departure_day,
            stop_time=f"{stop_minutes // 60:02d}:{stop_minutes % 60:02d}:00",
            # The official response has no mileage; unknown is not zero.
            km=0 if index == 1 else None,
        ))
    if len({s["name"] for s in stops}) != len(stops):
        raise ValueError(f"{code}: repeated stations are unsupported by the current route key")
    if stops[0]["departure_day_offset"] != 0:
        raise ValueError(f"{code}: first departure is not on day zero")
    if stops[0]["name"] != identity["from_station"] or stops[-1]["name"] != identity["to_station"]:
        raise ValueError(f"{code}: incomplete timetable endpoints")
    return dict(code=code, type=code[0] if code[0].isalpha() else "P",
                source_train_no=identity["train_no"], stops=stops)


def collect(args):
    data_dir = args.data_dir
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_stations = fetch(STATION_URL)
    stations = parse_stations(raw_stations)
    (raw_dir / "station_name.js").write_text(raw_stations, encoding="utf-8")
    identities = {}
    trains = []
    missing = []
    codes = list(dict.fromkeys(args.codes.split(",")))
    if not all(re.fullmatch(r"(?:[GDCKTZ]\d{1,6}|\d{1,6})", code) for code in codes):
        raise ValueError("Codes must be G/D/C/K/T/Z services or numeric conventional services")
    for code in codes:
        # Prefix searches are cached locally: G1 also returns G101, G103, etc.
        if code not in identities:
            url = SEARCH_URL + "?" + urllib.parse.urlencode(dict(keyword=code, date=args.date.replace("-", "")))
            result = json.loads(fetch(url))
            write_json(raw_dir / f"search-{code}.json", result)
            if result.get("status") is not True:
                raise ValueError(f"{code}: official search rejected the request")
            identities.update({r["station_train_code"]: r for r in result.get("data", [])})
        identity = identities.get(code)
        if identity is None:
            missing.append(code)
            print(f"{code}: not running in source search, skipped", flush=True)
            continue
        query = {"leftTicketDTO.train_no": identity["train_no"],
                 "leftTicketDTO.train_date": args.date, "rand_code": ""}
        result = json.loads(fetch(TIMETABLE_URL + "?" + urllib.parse.urlencode(query)))
        write_json(raw_dir / f"timetable-{code}.json", result)
        if result.get("status") is not True:
            raise ValueError(f"{code}: official timetable rejected the request; stop collection")
        train = normalize_train(code, identity, result.get("data", {}).get("data", []),
                                {s["name"] for s in stations})
        trains.append(train)
        print(f"{code}: {len(train['stops'])} stops, arrival day +{train['stops'][-1]['arrival_day_offset']}", flush=True)
        time.sleep(args.interval)
    if not trains:
        raise ValueError("No usable real timetables; existing snapshot was not replaced")
    snapshot = dict(schema_version=1, source_date=args.date,
                    fetched_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    sources=dict(stations=STATION_URL, search=SEARCH_URL, timetable=TIMETABLE_URL),
                    missing_codes=missing, stations=stations, trains=trains)
    write_json(data_dir / "snapshot.json", snapshot)
    print(f"Frozen {len(stations)} stations and {len(trains)} trains into {data_dir / 'snapshot.json'}")


def catalog_entries(result, station_names):
    """Turn the official full directory into identities without the search endpoint's 200-row cap."""
    if result.get("status") is not True or not isinstance(result.get("data"), list):
        raise ValueError("Official full train directory rejected the request")
    entries = []
    seen = set()
    for row in result["data"]:
        match = re.fullmatch(r"([GDCKTZ]\d{1,6}|\d{1,6})\((.+)-(.+)\)", row.get("station_train_code", ""))
        if not match:
            continue
        code, start, end = match.groups()
        if start not in station_names or end not in station_names or start == end:
            continue
        identity = (code, row["train_no"], start, end)
        if identity in seen:
            continue
        seen.add(identity)
        entries.append(dict(station_train_code=code, train_no=row["train_no"],
                            from_station=start, to_station=end))
    return entries


def station_cities(raw):
    """The station dictionary's city field groups terminals such as Beijing South and Beijing West."""
    result = {}
    for record in raw.split("@")[1:]:
        fields = record.split("|")
        result[fields[1]] = fields[7] if len(fields) > 7 and fields[7] else fields[1]
    return result


def expansion_candidate(entries, trains, cities, families, limit):
    """Prefer new cities/routes, balancing families instead of taking the first Beijing-centric codes."""
    codes = {t["code"] for t in trains}
    runs = {t["source_train_no"] for t in trains}
    eligible = [e for e in entries if e["station_train_code"] not in codes and e["train_no"] not in runs
                and e["station_train_code"][0] in families]
    if not eligible:
        return None
    counts = Counter(t["type"] for t in trains)
    weights = {"G": 5, "D": 3, "C": 2, "K": 1, "T": 1, "Z": 1}
    available = {e["station_train_code"][0] for e in eligible}
    family = min(sorted(available), key=lambda f: counts[f] / weights[f])
    city_counts = Counter()
    routes = Counter()
    for train in trains:
        start = cities.get(train["stops"][0]["name"], train["stops"][0]["name"])
        end = cities.get(train["stops"][-1]["name"], train["stops"][-1]["name"])
        city_counts.update([start, end])
        routes[start, end] += 1

    def score(entry):
        start, end = cities[entry["from_station"]], cities[entry["to_station"]]
        # First cover new terminal cities, then new directions; avoid collecting many aliases of one run.
        new_cities = int(start not in city_counts) + int(end not in city_counts)
        return (new_cities, routes[start, end] == 0, -routes[start, end],
                -city_counts[start] - city_counts[end], -int(entry["station_train_code"][1:]))

    return max((e for e in eligible if e["station_train_code"][0] == family), key=score)


def expand(args):
    destination = args.data_dir
    original = load_snapshot(destination / "snapshot.json")
    if args.date != original["source_date"]:
        raise ValueError("Expand the frozen source date; use a separate --data-dir to collect another date")
    if not len(original["trains"]) <= args.limit <= 2000:
        raise ValueError("Expansion limit must preserve existing services and be at most 2000")
    families = set(args.types.split(","))
    if not families or not families.issubset(set("GDCKTZ")):
        raise ValueError("Unsupported train families")
    if len(original["trains"]) == args.limit:
        print(f"Snapshot already contains {args.limit} services; no official requests needed")
        return
    raw_stations = (destination / "raw" / "station_name.js").read_text(encoding="utf-8")
    cities = station_cities(raw_stations)
    names = {s["name"] for s in original["stations"]}
    cache = destination / ".collection-cache" / args.date
    cache.mkdir(parents=True, exist_ok=True)
    catalog_path = cache / "catalog.json"
    if catalog_path.exists():
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    else:
        catalog = json.loads(fetch(CATALOG_URL + "?" + urllib.parse.urlencode(dict(date=args.date))))
        write_json(catalog_path, catalog)
    entries = catalog_entries(catalog, names)
    trains = list(original["trains"])
    rejected = []
    accepted_raw = {}
    print(f"Directory contains {len(entries)} supported identities; expanding {len(trains)} -> {args.limit}", flush=True)
    while len(trains) < args.limit:
        identity = expansion_candidate(entries, trains, cities, families, args.limit)
        if identity is None:
            raise ValueError(f"Only {len(trains)} valid services available; original snapshot remains published")
        entries.remove(identity)
        code = identity["station_train_code"]
        if not re.fullmatch(r"[A-Za-z0-9]{1,20}", identity["train_no"]):
            raise ValueError("Unexpected internal train identity")
        raw_path = cache / f"timetable-{code}-{identity['train_no']}.json"
        if raw_path.exists():
            response = json.loads(raw_path.read_text(encoding="utf-8"))
        else:
            query = {"leftTicketDTO.train_no": identity["train_no"],
                     "leftTicketDTO.train_date": args.date, "rand_code": ""}
            response = json.loads(fetch(TIMETABLE_URL + "?" + urllib.parse.urlencode(query)))
            if response.get("status") is not True:
                raise ValueError(f"{code}: official timetable rejected request; collection stopped")
            write_json(raw_path, response)
            time.sleep(args.interval)
        try:
            train = normalize_train(code, identity, response.get("data", {}).get("data", []), names)
        except (ValueError, KeyError, TypeError) as error:
            # Invalid/incomplete source rows are recorded and skipped, never repaired with invented times.
            rejected.append(dict(code=code, reason=str(error)))
            print(f"Skip {code}: {error}", flush=True)
            continue
        trains.append(train)
        accepted_raw[code] = raw_path
        if len(trains) % 10 == 0 or len(trains) == args.limit:
            served = {s["name"] for t in trains for s in t["stops"]}
            print(f"Collected {len(trains)}/{args.limit} services, {len(served)} served stations", flush=True)
    snapshot = dict(original, trains=trains, fetched_at=dt.datetime.now(dt.timezone.utc).isoformat())
    snapshot["sources"] = dict(original["sources"], catalog=CATALOG_URL)
    snapshot["expansion"] = dict(target=args.limit, types=sorted(families), skipped=rejected)
    # Validate everything in staging before replacing the published input; the cache supports resumable retries.
    with tempfile.TemporaryDirectory(prefix="railway-expand-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "snapshot.json"
        write_json(staged, snapshot)
        load_snapshot(staged)
        for code, path in accepted_raw.items():
            shutil.copy2(path, destination / "raw" / f"timetable-{code}.json")
        shutil.copy2(catalog_path, destination / "raw" / "catalog.json")
        shutil.copy2(staged, destination / "snapshot.json.pending")
        (destination / "snapshot.json.pending").replace(destination / "snapshot.json")
    print(f"Published {len(trains)} real service templates", flush=True)


def sql_value(value):
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    # Hex literals avoid quoting ambiguities and preserve UTF-8 under any mysql client locale.
    return f"CONVERT(0x{str(value).encode('utf-8').hex()} USING utf8mb4)"


def import_sql(snapshot):
    stations = {s["name"]: s for s in snapshot["stations"]}
    statements = ["SET NAMES utf8mb4;", "START TRANSACTION;"]
    for station in snapshot["stations"]:
        station_key = int.from_bytes(station["telecode"].encode("ascii"), "big")
        values = [920000000000000000 + station_key, station["name"], station["name_pinyin"],
                  station["name_py"], station["telecode"]]
        statements.append(
            "INSERT INTO station(id,name,name_pinyin,name_py,telecode,create_time,update_time) VALUES("
            + ",".join(map(sql_value, values)) + ",NOW(3),NOW(3)) "
            "ON DUPLICATE KEY UPDATE name_pinyin=VALUES(name_pinyin),name_py=VALUES(name_py),"
            "telecode=VALUES(telecode),update_time=NOW(3);")
    for train in snapshot["trains"]:
        code, stops = train["code"], train["stops"]
        # Stable keys do not depend on collection order or on which services were available.
        # 保留原 G/D/K 稳定键，新增车种使用新的前缀区间，避免重导时覆盖既有主键。
        family = code[0] if code[0].isalpha() else "P"
        train_index = {"G": 1, "D": 2, "K": 3, "C": 4, "T": 5, "Z": 6, "P": 7}[family] * 1000000 \
            + int(code[1:] if code[0].isalpha() else code)
        start, end = stops[0], stops[-1]
        values = [921000000000000000 + train_index, code, train["type"], start["name"],
                  stations[start["name"]]["name_pinyin"], start["out_time"], end["name"],
                  stations[end["name"]]["name_pinyin"], end["in_time"],
                  train["source_train_no"], snapshot["source_date"]]
        # Preserve existing primary keys; a frozen template never replaces daily inventory.
        statements.append(
            "INSERT INTO train(id,code,type,start,start_pinyin,start_time,end,end_pinyin,end_time,"
            "source_train_no,source_date,create_time,update_time) VALUES("
            + ",".join(map(sql_value, values)) + ",NOW(3),NOW(3)) "
            "ON DUPLICATE KEY UPDATE type=VALUES(type),start=VALUES(start),start_pinyin=VALUES(start_pinyin),"
            "start_time=VALUES(start_time),end=VALUES(end),end_pinyin=VALUES(end_pinyin),end_time=VALUES(end_time),"
            "source_train_no=VALUES(source_train_no),source_date=VALUES(source_date),update_time=NOW(3);")
        statements.append(f"DELETE FROM train_station WHERE train_code={sql_value(code)};")
        for stop in stops:
            values = [922000000000000000 + train_index * 1000 + stop["index"], code,
                      stop["index"], stop["name"], stations[stop["name"]]["name_pinyin"],
                      stop["in_time"], stop["out_time"], stop["stop_time"], stop["km"],
                      stop["arrival_day_offset"], stop["departure_day_offset"]]
            statements.append(
                "INSERT INTO train_station(id,train_code,`index`,name,name_pinyin,in_time,out_time,"
                "stop_time,km,arrival_day_offset,departure_day_offset,create_time,update_time) VALUES("
                + ",".join(map(sql_value, values)) + ",NOW(3),NOW(3));")
        # Deliberately small simulated consists keep local daily inventory manageable.
        # Use the application's supported seat layouts, including on overnight examples.
        carriages = [("2", 8, "ABCDF"), ("1", 4, "ACDF")] if family in ("G", "D", "C") \
            else [("5", 8, "ABCDF")]
        # Only fill an absent consist, retaining any user-configured carriage/seat layout.
        for carriage_index, (seat_type, row_count, columns) in enumerate(carriages, 1):
            values = [923000000000000000 + train_index * 100 + carriage_index,
                      code, carriage_index, seat_type, row_count * len(columns), row_count, len(columns)]
            statements.append(
                "INSERT INTO train_carriage(id,train_code,`index`,seat_type,seat_count,row_count,col_count,create_time,update_time) SELECT "
                + ",".join(map(sql_value, values)) + ",NOW(3),NOW(3) WHERE NOT EXISTS "
                f"(SELECT 1 FROM (SELECT train_code,`index` FROM train_carriage) existing WHERE train_code={sql_value(code)} AND `index`={carriage_index});")
    statements.append("COMMIT;")
    return "\n".join(statements) + "\n"


def mysql(args, query=None, stdin=None):
    command = ["mysql", "--protocol=TCP", f"--host={args.host}", f"--port={args.port}",
               f"--user={args.user}", "--default-character-set=utf8mb4", "--batch", "--skip-column-names", args.database]
    if query:
        command.extend(["--execute", query])
    env = dict(os.environ)
    env["MYSQL_PWD"] = args.password
    return subprocess.check_output(command, input=stdin, text=True, env=env)


def load_snapshot(path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if snapshot.get("schema_version") != 1 or not snapshot.get("stations") or not snapshot.get("trains"):
        raise ValueError("Invalid snapshot")
    stations = {s["name"]: s for s in snapshot["stations"]}
    if len(stations) != len(snapshot["stations"]):
        raise ValueError("Duplicate station names")
    if len({s["telecode"] for s in snapshot["stations"]}) != len(stations):
        raise ValueError("Duplicate station telecodes")
    dt.date.fromisoformat(snapshot["source_date"])
    codes = set()
    for train in snapshot["trains"]:
        if not re.fullmatch(r"(?:[GDCKTZ]\d{1,6}|\d{1,6})", train["code"]) or train["code"] in codes:
            raise ValueError("Invalid or duplicate train code")
        codes.add(train["code"])
        family = train["code"][0] if train["code"][0].isalpha() else "P"
        if train["type"] != family or not 2 <= len(train["stops"]) <= 512:
            raise ValueError("Invalid train template")
        for index, stop in enumerate(train["stops"], 1):
            if stop["index"] != index or stop["name"] not in stations:
                raise ValueError("Invalid station ordering/reference")
        # Revalidate edited snapshots before opening an import transaction.
        rows = [dict(station_no=str(s["index"]), station_name=s["name"],
                     arrive_time=s["in_time"][:5] if s["in_time"] else "----",
                     start_time=s["out_time"][:5] if s["out_time"] else "----",
                     arrive_day_diff=str(s["arrival_day_offset"])) for s in train["stops"]]
        identity = dict(train_no=train["source_train_no"], from_station=train["stops"][0]["name"],
                        to_station=train["stops"][-1]["name"])
        checked = normalize_train(train["code"], identity, rows, set(stations))
        for actual, expected in zip(train["stops"], checked["stops"]):
            if actual["departure_day_offset"] != expected["departure_day_offset"]:
                raise ValueError("Departure day does not agree with the timetable")
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["collect", "expand", "preview", "import"])
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--date")
    parser.add_argument("--codes", default=DEFAULT_CODES)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--types", default="G,D,C")
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=3306, type=int)
    parser.add_argument("--user", default="root")
    parser.add_argument("--password", default=os.environ.get("MYSQL_PWD", ""))
    parser.add_argument("--database", default="train12306_business")
    args = parser.parse_args()
    if args.date is None:
        args.date = load_snapshot(args.data_dir / "snapshot.json")["source_date"] if args.action == "expand" else dt.date.today().isoformat()
    dt.date.fromisoformat(args.date)
    if args.action == "expand":
        expand(args)
        return
    if args.action == "collect":
        destination = args.data_dir
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Failed requests must not mix new raw responses with a previously frozen snapshot.
        with tempfile.TemporaryDirectory(prefix="railway-collect-", dir=destination.parent) as temporary:
            args.data_dir = Path(temporary)
            collect(args)
            load_snapshot(args.data_dir / "snapshot.json")
            shutil.copytree(args.data_dir / "raw", destination / "raw", dirs_exist_ok=True)
            shutil.copy2(args.data_dir / "snapshot.json", destination / "snapshot.json.pending")
            (destination / "snapshot.json.pending").replace(destination / "snapshot.json")
        print(f"Published complete local snapshot: {destination / 'snapshot.json'}")
        return
    snapshot = load_snapshot(args.data_dir / "snapshot.json")
    summary = dict(source_date=snapshot["source_date"], stations=len(snapshot["stations"]),
                   trains=len(snapshot["trains"]), overnight_trains=sum(
                       t["stops"][-1]["arrival_day_offset"] > 0 for t in snapshot["trains"]),
                   max_day_offset=max(t["stops"][-1]["arrival_day_offset"] for t in snapshot["trains"]))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.action == "import":
        # Keep the exact import batch for reproducibility; mysql errors abort the open transaction.
        script = import_sql(snapshot)
        (args.data_dir / "import.sql").write_text(script, encoding="utf-8")
        mysql(args, stdin=script)
        print("Imported templates; existing daily runs and orders were preserved.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as error:
        print(f"Railway import failed: {error}", file=sys.stderr)
        sys.exit(1)
