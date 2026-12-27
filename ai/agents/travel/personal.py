"""单个会员的有界决策图。每次只接收自己的授权、约束及公共目标。"""

import asyncio
from contextvars import ContextVar
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .advisor import Advisor
from .common import epoch, iso, on_day
from .negotiation import arrival, eligible, evaluate, fingerprint
from .planning import instance, rank_paths
from .replanning import ready


class Turn(TypedDict, total=False):
    member: str
    mandate: dict
    goal: dict
    fixed: list
    prior: dict | None
    now: int
    result: dict
    options: list
    action: str


def can_keep_agreement(scope, now):
    """只核验已有约定，不替用户选择新方案；失效路径、未决承诺和显式改约都不能跳过协商。"""
    active = scope.get("active")
    if not active or scope.get("choices") or scope["blocked"]:
        return False
    if {p["member_id"] for p in active["paths"]} != set(scope["participants"]):
        return False
    paths = []
    for old in active["paths"]:
        mid = old["member_id"]
        fixed = scope["fixed"].get(mid, [])
        complete = fixed and fixed[-1]["end"] == scope["destination"] and len(fixed) == len(old["legs"])
        actual = old if complete else next((p for p in scope["options"].get(mid, []) if p["id"] == old["id"]), None)
        if not actual or not eligible(scope, scope["mandates"][mid], actual["legs"], fixed, now):
            return False
        paths.append(actual)
    checked, _ = evaluate(scope, paths)
    return bool(checked and all(c["accepted"] for c in checked["conditions"])
                and fingerprint(checked) == active["digest"])


class PersonalAgent:
    def __init__(self, tickets, model=None):
        self.tickets = tickets
        self.advisor = Advisor(model) if model else None
        self._grant = ContextVar("rail_grant")
        graph = StateGraph(Turn)
        graph.add_node("search", self.search)
        graph.add_node("decide", self.decide)
        graph.add_edge(START, "search")
        graph.add_edge("search", "decide")
        graph.add_edge("decide", END)
        self.graph = graph.compile()

    async def negotiate(self, trip, scope, now, max_rounds):
        """先各自建议；仅向改约发起人转交与本人冲突相关的反提，绝不转发私人理由。"""
        people = scope["participants"]
        if (not self.advisor or len(people) < 2 or not all(ready(trip, scope, m) for m in people)
                or scope["pending"] or any(op["status"] in ("SUBMITTING", "UNKNOWN", "QUEUED", "ACCEPTED")
                                            for op in scope["operations"].values())):
            return {}
        if can_keep_agreement(scope, now):
            # 只是刷新库存或补记已出票事实时，保留约定由程序完成，不让模型重新猜一次偏好。
            return {}
        # 已出票至终点者只提供固定时间，不能通过重新提示模型改掉票务事实。
        moving = [m for m in people if not scope["fixed"].get(m)
                  or scope["fixed"][m][-1]["end"] != scope["destination"]]
        answers = await asyncio.gather(*(self.advisor.advise(scope, mid, now) for mid in moving))
        decisions = dict(zip(moving, answers))
        counters = {m: d["option"] for m, d in decisions.items() if d["action"] == "COUNTER"
                    and d["option"] and m not in scope["choices"]}
        if max_rounds < 2:
            return decisions
        # 临时交换已获准公开的个人建议。只唤醒等待负担变化的人，不写回本人显式选择。
        proposals = dict(counters)
        targets = {m for m in scope["choices"] if counters and decisions.get(m, {}).get("action") == "ASK_USER"}
        for m, advice in decisions.items():
            if (advice["action"] == "ASK_COMMITMENT" and advice.get("option")
                    and advice.get("available_providers") and not advice.get("condition_review")):
                # 旧版已生效或同伴已出票也可能产生新义务。回到受益人选择收件人，不替模型补目标。
                proposals[m] = advice["option"]
                targets.add(m)
        if not scope["active"]:
            paths = {}
            for m in people:
                ref = scope["choices"].get(m) or decisions.get(m, {}).get("option")
                selected = next((p for p in scope["options"].get(m, []) if p["id"] == ref), None)
                if selected and scope["mandates"][m]["share"]:
                    paths[m] = selected
                    proposals[m] = selected["id"]
            if len(paths) == len(people):
                last = max(map(arrival, paths.values()))
                for m in moving:
                    if last - arrival(paths[m]) > 60 * scope["mandates"][m]["solo_wait"]:
                        targets.add(m)
        if targets:
            response = dict(scope, round_proposals=proposals)
            for m in sorted(targets):
                previous = decisions[m]
                if previous["status"] != "FALLBACK":
                    reply = await self.advisor.advise(response, m, now)
                    decisions[m] = dict(reply, previous_action=previous["action"],
                                        attempts=previous["attempts"] + reply["attempts"],
                                        elapsed_ms=previous["elapsed_ms"] + reply["elapsed_ms"])
        return decisions

    async def search(self, state):
        mandate, goal, fixed = state["mandate"], state["goal"], state["fixed"]
        start, date = mandate["start"], goal["date"]
        if fixed:
            # 已出第一程后，只向票务端请求尚未购买的后缀。
            start = fixed[-1]["end"]
            if start == goal["destination"]:
                return {"result": {"options": [{"legs": []}], "observed_at": iso(state["now"]),
                                   "coverage": "ISSUED", "truncated": False}}
            earliest = epoch(fixed[-1]["arrival"]) + mandate["min_transfer"] * 60
            cutoff = on_day(date, min(goal["latest"], mandate["latest"])).timestamp()
            # 当前议题只授权当日到达；午夜后的接续不能暗中变成次日扩大检索。
            if len(fixed) >= 2 or not mandate["transfer"] or max(earliest, state["now"]) >= cutoff:
                return {"result": {"options": [], "observed_at": iso(state["now"]),
                                   "coverage": "OUTSIDE_MANDATE", "truncated": False}}
        query = dict(date=date, start=start, end=goal["destination"], seat_type=mandate["seat_type"])
        result = await self.tickets.search(self._grant.get(), **query, transfer=mandate["transfer"] and not fixed)
        prior = state.get("prior")
        # 列表可能只覆盖第一页。只对原方案唯一未购段按原车复查一次，不能把未覆盖当成失票。
        if (result["truncated"] and prior and len(prior["legs"]) == len(fixed) + 1
                and eligible(goal, mandate, prior["legs"], fixed, state["now"])):
            last = prior["legs"][-1]
            present = any(len(p["legs"]) == 1 and instance(p["legs"][0]) == instance(last)
                          for p in result["options"])
            if not present:
                exact = await self.tickets.search(self._grant.get(), **query, transfer=False, train_code=last["train"])
                matches = [p for p in exact["options"] if len(p["legs"]) == 1
                           and instance(p["legs"][0]) == instance(last)]
                result = dict(result, options=result["options"] + matches,
                              observed_at=min(result["observed_at"], exact["observed_at"], key=epoch),
                              coverage=result["coverage"] + "+RECHECKED")
        return {"result": result}

    @staticmethod
    def decide(state):
        mandate = state["mandate"]
        paths = [item["legs"] for item in state["result"]["options"]]
        ordered = rank_paths(state["member"], state["goal"], mandate, state["fixed"], state["now"], paths)
        action = "PROPOSE" if mandate["share"] else "ASK_USER"
        if state["result"].get("coverage") == "OUTSIDE_MANDATE":
            return {"options": [], "action": "ASK_USER"}
        return {"options": ordered, "action": action if ordered else "WAIT"}

    async def run(self, scope, mid, token, now):
        # 凭据只供工具调用，不带入对外消息、模型提示或持久化图检查点。
        handle = self._grant.set(token)
        try:
            baseline = scope.get("active") or scope.get("pending") or {}
            prior = next((p for p in baseline.get("paths", []) if p["member_id"] == mid), None)
            state = await self.graph.ainvoke(dict(member=mid, now=now, prior=prior,
                goal={k: scope[k] for k in ("date", "destination", "latest")},
                mandate=scope["mandates"][mid], fixed=scope["fixed"].get(mid, [])))
        finally:
            self._grant.reset(handle)
        result = state["result"]
        return {k: result[k] for k in ("observed_at", "coverage", "truncated", "next_check") if k in result} | {
            "options": state["options"], "action": state["action"]}
