"""单人规划回放：真实 PersonalAgent 决策图，离线复刻只读查票契约，不调用模型。

输入行格式为 [车次, 起点, 终点, 发时, 到时, 分价, 余票, 席别, 始发日]。发到时可用当日
HH:mm 或带时区的完整 ISO 时间。每个候选是由一到两行组成的完整未购后缀。
"""

from travel.common import epoch, on_day
from travel.negotiation import option
from travel.personal import PersonalAgent


def _legs(day, rows):
    def stamp(value):
        return value if "T" in value else on_day(day, value).isoformat()

    return [dict(train=train, start=start, end=end, departure=stamp(dep), arrival=stamp(arr),
                 price=price, stock=stock, seat=seat, run_date=run, ticket_id=train + ":" + run + ":" + start)
            for train, start, end, dep, arr, price, stock, seat, run in rows]


class _ReadOnlyRail:
    """对齐现有 TicketingClient.search 的工具拆分，额外保留合成故障行供领域层防御。"""

    def __init__(self, data):
        self.data = data
        self.calls = []

    async def search(self, token, *, date, start, end, seat_type, transfer, train_code=None):
        self.calls.append(["search_direct", start, end, date, seat_type, train_code])
        rows = self.data.get("recheck", []) if train_code else self.data["candidates"]
        coverage = "SEARCHED_PAGES_ONLY"
        if transfer and not train_code:
            self.calls.append(["search_journeys", start, end, date, "SEATED_ONLY", None])
            coverage += "+RECOMMENDATIONS_ONLY"
        return dict(options=[{"legs": _legs(self.data["date"], row)} for row in rows
                             if len(row) == 1 or transfer and not train_code],
                    observed_at=self.data["now"], coverage=coverage,
                    truncated=self.data.get("truncated", False) and not train_code)


async def replay(payload: dict) -> dict:
    """仅接收业务输入，不读取标准答案。记录真实选择顺序、票价和查询范围供独立判分。"""
    rail = _ReadOnlyRail(payload)
    day = payload["date"]
    fixed = _legs(day, payload.get("fixed", []))
    scope = dict(date=day, destination=payload["end"], latest=payload["latest"],
                 mandates={"self": payload["mandate"]}, fixed={"self": fixed})
    if payload.get("prior"):
        scope["active"] = {"paths": [option("self", _legs(day, payload["prior"]))]}
    result = await PersonalAgent(rail).run(scope, "self", "offline", epoch(payload["now"]))
    routes = []
    for path in result["options"]:
        legs = path["legs"]
        # 已购段计入总预算，不计入需要核验的余票下限。
        routes.append(dict(trains=[leg["train"] for leg in legs], runs=[leg["run_date"] for leg in legs],
                           cents=sum(leg["price"] for leg in legs),
                           available=min((leg["stock"] for leg in legs[len(fixed):]), default=None)))
    return dict(routes=routes, action=result["action"], coverage=result["coverage"], truncated=result["truncated"],
                queries=rail.calls, mcp_calls=len(rail.calls), model_calls=0, steps=len(rail.calls) + 1)
