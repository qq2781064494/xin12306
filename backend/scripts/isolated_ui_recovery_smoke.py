"""页面本人购买时真实终止隔离 API，再按原号恢复；仅本轮虚构会员与项目库存。"""

import argparse
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path, PurePosixPath
import signal
import sys
import tarfile
import time
from zoneinfo import ZoneInfo

from isolated_ticketing_smoke import ExperimentFailure, isolated, port_ready, require, stop, verify_api, wait


def archive_source(services):
    # 此演练只接受已封存并核验的v15产物，不加载请求指定的代码或私人配置。
    archive = Path(__file__).resolve().parents[2] / "ai/agents/results/candidate-v15-source.tar.gz"
    require(hashlib.sha256(archive.read_bytes()).hexdigest() ==
            "30d47b617aa88c5108d852fd24f392623d79df214f75335a87940d16c7a0c036", "归档包指纹不符")
    target = services.root / "archived-v15"
    target.mkdir(mode=0o700)
    with tarfile.open(archive, "r:gz") as package:
        members = package.getmembers()
        require(all((m.isfile() or m.isdir()) and not PurePosixPath(m.name).is_absolute()
                    and ".." not in PurePosixPath(m.name).parts and m.size < 2_000_000 for m in members),
                "归档成员不符合只读源码边界")
        # macOS tar 会附带 AppleDouble 的 ._*.py 二进制元数据；它不是Python源码或工作流输入。
        source_members = [m for m in members if not PurePosixPath(m.name).name.startswith("._")]
        package.extractall(target, members=source_members, filter="data")
    return dict(source=str(target), source_hash="3622982eee37be1935ed83d3ff3f1fb2d947b00a8772a414dac1476bc7f6a2ec")


def restart_submitted_api(services, user, resource, *, disable_new=False, archived=False):
    own = user.call("GET", resource + "/me")["scopes"][0]
    require(len(own["operations"]) == 1, "浏览器没有唯一原购票操作")
    op = own["operations"][0]
    require(op["status"] == "SUBMITTING", "提交阶段未持久化")
    old_pid = services.children["agent"].pid
    services.children["agent"].kill()
    services.children["agent"].wait(5)
    require(services.children["agent"].returncode < 0, "API 未真实崩溃")
    # 上游已经处理，旧连接不伪造成功响应；释放代理的持有后仍断开原连接。
    services.private_file("ticketing-proxy/release", "")
    if disable_new:
        # 只改本轮新进程的公开业务开关，沿用原库、Vault和票务地址；不删除未决状态。
        services.api_cfg = dict(services.api_cfg, booking=False)
        services.worker_cfg = dict(services.worker_cfg, booking=False)
    if archived:
        selected = archive_source(services)
        services.api_cfg.update(selected)
        services.worker_cfg.update(selected)
    entry = str(Path(__file__).with_name("isolated_ticketing_smoke.py").resolve())
    services.spawn("agent", [sys.executable, entry, "--child", "api"], services.api_cfg, reuse=True)
    wait(lambda: services.children["agent"].poll() is None and port_ready(services.urls["agent"]), "API 恢复超时")
    recovered = user.call("GET", "/agent-api/booking-intents/" + op["id"])
    require(services.children["agent"].pid != old_pid and recovered["status"] in ("SUBMITTING", "UNKNOWN"),
            "API 未恢复原提交阶段")
    if archived:
        loaded = json.loads((services.root / "agent/source-version.json").read_text())
        require(loaded["workflow_hash"] == services.api_cfg["source_hash"] and loaded["archived_modules"],
                "API 未实际回退源码")
    return op["id"], dict(api_crashes=1, api_restarts=1, same_operation=True,
                          recovered_status=recovered["status"], new_booking_disabled=disable_new,
                          archived_code=archived)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui-port", type=int, default=18020)
    parser.add_argument("--ui-seconds", type=int, default=600)
    parser.add_argument("--disable-new-on-restart", action="store_true", help="重启后关闭Agent新写，保留原号核单")
    parser.add_argument("--rollback-v15", action="store_true", help="在新写关闭后用已封存v15代码核对原单")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1024 <= args.ui_port <= 65535 or not 120 <= args.ui_seconds <= 1800:
        parser.error("需要合法回环端口及120—1800秒有界会话")
    if args.rollback_v15 and not args.disable_new_on_restart:
        parser.error("归档代码演练必须关闭新写")

    def interrupt(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    result = dict(passed=False, model_enabled=False, browser_automatic_verdict=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        root = None
        try:
            with isolated(booking=True, references=True, crash_submit=True, ui_port=args.ui_port,
                          report=result) as services:
                root = services.root
                day = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()
                wait(lambda: services.sql("SELECT status FROM train12306_business.timetable_batch_run "
                    "WHERE status='SUCCESS' LIMIT 1;"), "运行图未生成")
                # 浏览器会话可超过默认10分钟；两位合成会员各自签发合法1小时只读委托，再正常登记。
                for user, _ in services.members:
                    user.grant = user.call("POST", "/ticketing-auth/delegations", dict(
                        scopes=["rail:read"], orderIds=[], requestIds=[], ttlSeconds=3600))["accessToken"]
                result["read_authorization_seconds"] = 3600
                trip, _, result["plan"] = verify_api(services.members, day)
                a, b = [user for user, _ in services.members]
                a.call("POST", "/member/passenger/save", dict(name="恢复乘客", idCard="000000000000000003", type="1"))
                resource = "/agent-api/trips/" + trip["trip_id"]
                # 故意暂停本轮 Worker，让浏览器可观测持久化的待核状态，不改任何业务状态。
                stop(services.children["worker"])
                print("UI_READY " + json.dumps(services.start_ui(args.ui_port)), flush=True)
                until, resume_at, oid = time.monotonic() + args.ui_seconds, None, None
                marker = root / "ticketing-proxy/metrics.json"
                while not (root / "ui/finish").exists() and time.monotonic() < until:
                    # Worker 的暂停是实验步骤；其他进程必须始终存活。
                    require(all(child.poll() is None for name, child in services.children.items() if name != "worker"),
                            "非预期子进程退出")
                    if oid is None and marker.exists() and json.loads(marker.read_text())["held_submit_replies"] == 1:
                        oid, result["process_fault"] = restart_submitted_api(
                            services, a, resource, disable_new=args.disable_new_on_restart, archived=args.rollback_v15)
                        resume_at = time.monotonic() + 60
                        print("API_RESTARTED: original submission restored; worker resumes in 60 seconds", flush=True)
                    elif resume_at and time.monotonic() >= resume_at:
                        entry = str(Path(__file__).with_name("isolated_ticketing_smoke.py").resolve())
                        services.spawn("worker", [sys.executable, entry, "--child", "worker"], services.worker_cfg, reuse=True)
                        resume_at = None
                        result["process_fault"]["worker_restarts"] = 1
                        print("WORKER_RESUMED: reconciling original operation", flush=True)
                    time.sleep(.25)
                require(oid and result["process_fault"].get("worker_restarts") == 1, "浏览器未完成故障与核单阶段")
                if args.rollback_v15:
                    loaded = json.loads((root / "worker/source-version.json").read_text())
                    require(loaded["archived_modules"] and loaded["workflow_hash"] == services.worker_cfg["source_hash"],
                            "Worker 未实际回退源码")
                    result["rollback_workflow_hash"] = loaded["workflow_hash"]
                original = a.call("GET", "/agent-api/booking-intents/" + oid)
                own = a.call("GET", resource + "/me")["scopes"][0]
                other = b.call("GET", resource + "/me")["scopes"][0]
                if args.disable_new_on_restart:
                    # 关闭时启动入口不注册写路由，故为404；核单成功不应依赖重新开写。
                    active_plan = b.call("GET", resource)["scopes"][0]["active"]
                    b.call("POST", "/agent-api/scopes/" + trip["scope_id"] + "/booking-intents",
                           dict(plan_id=active_plan["id"], slot=0), status=404)
                    require(b.call("GET", resource + "/me")["mode"] == "PLANNING_ONLY", "新购票未关闭")
                    result["new_purchase_denied"] = True
                transport = json.loads(marker.read_text())
                require(original["status"] == "ISSUED" and own["fixed_count"] == 1
                        and len(own["operations"]) == 1 and not other["operations"], "原操作尚未核实或他人被下单")
                require(transport["calls"]["submit_booking"] == 1 and transport["checked_original"], "未按原号恢复")
                require(services.sql("SELECT COUNT(*) FROM train12306_business.confirm_order;") == "1"
                        and services.sql("SELECT COUNT(*) FROM train12306_member.ticket;") == "1"
                        and services.sql("SELECT COUNT(*) FROM train12306_business.booking_operation;") == "1",
                        "重复订单或出票数异常")
                result.update(api_passed=True, transport_fault=transport, final="ISSUED", fixed_legs=1,
                              orders=1, tickets=1, operations=1, other_member_operations=0)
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
