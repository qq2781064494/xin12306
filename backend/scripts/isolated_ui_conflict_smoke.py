"""复用临时项目栈重现已出票后的私人条件冲突，随后提供有界浏览器复查。"""

import argparse
import json
from pathlib import Path
import signal
import time

from isolated_ticketing_smoke import ExperimentFailure, isolated, require, smoke, wait


def scenario(services, report):
    # 沿用完整票务闭环生成一张实际项目车票，不向 Agent 库写入“已购”测试状态。
    report.update(smoke(services, "ordinary", report=report))
    a, b = [user for user, _ in services.members]
    trips = a.call("GET", "/agent-api/trips")["trips"]
    require(len(trips) == 1, "临时计划不唯一")
    path = "/agent-api/trips/" + trips[0]["id"]
    own = a.call("GET", path + "/me")["scopes"][0]
    require(own["fixed_count"] == 1 and len(own["operations"]) == 1
            and own["operations"][0]["status"] == "ISSUED", "原购票未核实")
    original = own["operations"][0]["id"]
    a.call("PUT", path + "/me/mandate", dict(own["mandate"], latest="11:00"))

    def ready():
        public = a.call("GET", path)["scopes"][0]
        private = a.call("GET", path + "/me")["scopes"][0]
        return public if ("已有行程与当前条件冲突" in public["reason"]
                          and "已出票行程与当前委托冲突" in private["todo"]) else None

    public = wait(ready, "未生成本人已购冲突待办")
    own = a.call("GET", path + "/me")["scopes"][0]
    require(public["status"] == "BLOCKED" and len(public["blocked"]) == 1
            and public["pending"] is None and own["fixed_count"] == 1
            and [(op["id"], op["status"]) for op in own["operations"]] == [(original, "ISSUED")],
            "条件变更丢失票项或产生新操作")
    other = b.call("GET", path + "/me")["scopes"][0]
    require("11:00" not in public["reason"] and "11:00" not in other["todo"]
            and "当前委托冲突" not in other["todo"], "私人冲突细节向其他成员披露")
    require(services.sql("SELECT COUNT(*) FROM train12306_member.ticket;") == "1"
            and services.sql("SELECT COUNT(*) FROM train12306_business.confirm_order;") == "1",
            "条件变更增加或删除订单")
    report["issued_conflict"] = dict(api_passed=True, private_todo=own["todo"], public_reason=public["reason"],
        status=public["status"], fixed_legs=1, orders_after_change=1, tickets_after_change=1,
        operations_after_change=1, other_member_private_detail=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui-port", type=int, default=18020)
    parser.add_argument("--ui-seconds", type=int, default=600)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1024 <= args.ui_port <= 65535 or not 30 <= args.ui_seconds <= 1800:
        parser.error("需要合法回环端口及30—1800秒有界会话")

    def interrupt(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    result = dict(passed=False, model_enabled=False, browser_automatic_verdict=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # 开始前即拒绝覆盖；异常仍保存本次结果，不输出包含凭据的上游异常正文。
    with args.output.open("x", encoding="utf-8") as output:
        root = None
        try:
            with isolated(booking=True, references=True, ui_port=args.ui_port, report=result) as services:
                root = services.root
                scenario(services, result)
                print("UI_READY " + json.dumps(services.start_ui(args.ui_port)), flush=True)
                until = time.monotonic() + args.ui_seconds
                while not (root / "ui/finish").exists() and time.monotonic() < until:
                    require(services.healthy(), "本轮子进程退出")
                    time.sleep(.25)
            # API 核验在 issued_conflict 内；会话结束不能替代人工查看页面。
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
