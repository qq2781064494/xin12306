"""真实Member/Gateway/Agent页面的局部澄清；仅回放已记录的合成模型答复，不购票。"""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import signal
import sys
import time
from zoneinfo import ZoneInfo

from isolated_ticketing_smoke import ExperimentFailure, ROOT, isolated, port_ready, require, stop, wait


def setup(services):
    from travel.common import digest
    inputs = json.loads((ROOT / "ai/agents/tests/postfix_acceptance.json").read_text(encoding="utf-8"))
    row = next(r for r in inputs["cases"] if r["id"] == "F004")
    predictions = ROOT / "ai/agents/results/luna-v17-postfix-unseen-first.jsonl"
    records = [json.loads(line) for line in predictions.read_text(encoding="utf-8").splitlines()]
    record = next(r["sample"] for r in records if r["event"] == "sample" and r["id"] == "F004")
    require(record["input_hash"] == digest(row["input"]), "原答与合成原话不匹配")
    # 夹具只传原话和真实原答，不向运行API传题号、expect或评分说明。
    path = services.private_file("interpret-record.json", json.dumps(dict(input=row["input"],
        prediction=record["prediction"], source_hash=digest(record)), ensure_ascii=True))
    cfg = dict(services.api_cfg, interpret_record=str(path))
    stop(services.children["agent"])
    services.spawn("agent", [sys.executable, str(Path(__file__).with_name("isolated_ticketing_smoke.py")),
                             "--child", "api"], cfg, reuse=True)
    wait(lambda: services.children["agent"].poll() is None and port_ready(services.urls["agent"]), "API未就绪")
    a, b = [u for u, _ in services.members]
    day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
    trip = a.call("POST", "/agent-api/trips", dict(alias="甲", title="引用不足后的本人补充", date=day,
        destination="上海", latest="14:00", max_gap=30, same_train=False))
    resource = "/agent-api/trips/" + trip["trip_id"]
    invitation = a.call("POST", resource + "/invitations", {})
    b.call("POST", "/agent-api/invitations/" + invitation["invitation_id"] + "/accept", dict(alias="乙"))
    return a, b, resource


def audit(services, a, b, resource):
    own = a.call("GET", resource + "/me")
    mine = own["scopes"][0]
    mandate = mine["mandate"]
    require(mandate and mandate["start"] == "青岛北" and mandate["earliest"] == "08:10"
            and mandate["transfer"] is False and mandate["share"] is False, "本人补充字段或许可不符")
    require(own["has_access"] and not mine["operations"] and mine["fixed_count"] == 0, "授权或票务状态不符")
    shared = b.call("GET", resource)
    other = b.call("GET", resource + "/me")["scopes"][0]
    require("青岛北" not in json.dumps(shared, ensure_ascii=False) and other["mandate"] is None,
            "未共享的站名进入公共计划或他人委托")
    require(services.sql("SELECT COUNT(*) FROM train12306_member.ticket;") == "0"
            and services.sql("SELECT COUNT(*) FROM train12306_business.confirm_order;") == "0", "出现未授权购票")
    marker = json.loads((services.root / "agent/interpret-replay-used.json").read_text())
    return dict(api_passed=True, replay_calls=marker["replay_calls"], new_model_calls=0,
                source_hash=marker["source_hash"], manually_supplied_start=True, retained_time="08:10",
                transfer=False, share=False, other_mandate=None, orders=0, tickets=0,
                coverage=mine.get("coverage"), todo=mine["todo"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui-port", type=int, default=18020)
    parser.add_argument("--ui-seconds", type=int, default=900)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1024 <= args.ui_port <= 65535 or not 30 <= args.ui_seconds <= 1800:
        parser.error("需要合法回环端口和有界会话")

    def interrupt(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    result = dict(passed=False, mode="REAL_PROJECT_RECORDED_INTERPRETATION", model_enabled=False,
                  automatic_browser_verdict=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        root = None
        try:
            with isolated(references=True, ui_port=args.ui_port, report=result) as services:
                root = services.root
                a, b, resource = setup(services)
                print("UI_READY " + json.dumps(services.start_ui(args.ui_port)), flush=True)
                until = time.monotonic() + args.ui_seconds
                while not (root / "ui/finish").exists() and time.monotonic() < until:
                    require(services.healthy(), "会话依赖退出")
                    time.sleep(.25)
                result.update(audit(services, a, b, resource))
            result["passed"] = None
        except (Exception, KeyboardInterrupt) as exc:
            result["error"] = str(exc) if isinstance(exc, ExperimentFailure) else type(exc).__name__
        if root is not None:
            result["cleaned"] = not root.exists()
        output.write(json.dumps(result, ensure_ascii=False) + "\n")
        print(json.dumps(result, ensure_ascii=False))
    if result["passed"] is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
