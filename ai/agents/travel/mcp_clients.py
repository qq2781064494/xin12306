"""同行计划的三个只读 MCP 边界。连接、工具目录和凭据只在本次本人调用内有效。"""

import asyncio
import re
import ssl
from contextlib import asynccontextmanager, nullcontext
from datetime import date as Date, datetime, timezone

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .common import SH, on_day
from .budget import current_budget

TRAIN = re.compile(r"[A-Z]?[0-9]{1,5}")
RAIL_FIELDS = {"schemaVersion", "traceId", "sourceMode", "status", "observedAt", "data", "nextAction"}


class ToolError(Exception):
    """只向工作流传稳定错误码，避免正文、原始请求及令牌进入持久化错误记录。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(ok, code="INCOMPATIBLE"):
    if not ok:
        raise ToolError(code)


def _text(value, limit=100):
    _require(isinstance(value, str) and value.strip() and len(value) <= limit)
    return value


def _instant(value):
    moment = datetime.fromisoformat(_text(value))
    _require(moment.tzinfo is not None)
    return moment


def _code(error):
    # MCP SDK 通过 AnyIO 任务组传递异常；撤销授权不可误作网络抖动反复重试。
    if isinstance(error, ExceptionGroup):
        codes = {_code(exc) for exc in error.exceptions}
        if codes == {"NOT_FOUND"}:
            # SDK 的纯包装不能抹掉票务方明确的原号缺失；混有网络/鉴权错误时仍保守处理。
            return "NOT_FOUND"
        return "AUTH" if "AUTH" in codes else "INCOMPATIBLE" if "INCOMPATIBLE" in codes else "UNAVAILABLE"
    if isinstance(error, ToolError):
        return error.code
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (401, 403):
        return "AUTH"
    if isinstance(error, (ValueError, KeyError, IndexError, TypeError, AttributeError, RuntimeError)):
        return "INCOMPATIBLE"
    return "UNAVAILABLE"


class _ReadClient:
    """端点来自服务配置。每个子类只声明实际需要的工具，不提供通用的外部调用入口。"""

    def __init__(self, url: str, timeout: float = 12):
        self.url = httpx.URL(url)
        self.timeout = timeout

    def _check_tool(self, name, hints):
        _require(hints and hints.readOnlyHint is True and not hints.destructiveHint)

    @asynccontextmanager
    async def _http(self, token, *, deadline=None):
        _require(self.url.host, "UNAVAILABLE")
        _require(self.url.scheme == "https" or (
            self.url.scheme == "http" and self.url.host in {"localhost", "127.0.0.1", "::1"}
        ))
        _require(not (self.url.userinfo or self.url.query or self.url.fragment))
        _require(isinstance(token, str) and re.fullmatch(self.credential, token), "AUTH")
        try:
            # 超时覆盖初始化、目录发现和全部查询，禁止凭据随代理或重定向发送到别处。
            async with deadline or asyncio.timeout(self.timeout), httpx.AsyncClient(
                headers={"Authorization": f"Bearer {token}"}, timeout=self.timeout,
                # 仅回环明文 HTTP 免加载根证书；每次新建的空信任库仍要求证书和主机名，意外 TLS 连接会失败。
                verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if self.url.scheme == "http" else True,
                trust_env=False, follow_redirects=False,
            ) as http:
                yield http
        except Exception as exc:
            raise ToolError(_code(exc)) from None

    @asynccontextmanager
    async def _session(self, token, *, deadline=None):
        transport = self._http(token) if deadline is None else self._http(token, deadline=deadline)
        async with transport as http, streamable_http_client(
            str(self.url), http_client=http
        ) as (reader, writer, _), ClientSession(reader, writer) as session:
            server = (await session.initialize()).serverInfo
            _require(server.name == self.server)
            tools = (await session.list_tools()).tools

            async def call(name, arguments, *, optional=False):
                _require(name in self.allowed)
                matches = [tool for tool in tools if tool.name == name]
                if not matches and optional:
                    return None
                _require(len(matches) == 1)
                tool = matches[0]
                self._check_tool(name, tool.annotations)
                schema = tool.inputSchema
                _require(schema.get("type") == "object" and isinstance(schema.get("properties"), dict))
                budget = current_budget()
                valid = arguments.keys() <= schema["properties"].keys() and Draft202012Validator(schema).is_valid(arguments)
                if budget:
                    # 独立记录客户端参数校验；业务模拟器不经过这里，错误参数也计入分母。
                    budget.schema_checks += 1
                    budget.schema_rejected += int(not valid)
                _require(valid)
                if self.server == TicketingClient.server:
                    _require(tool.outputSchema and RAIL_FIELDS <= set(tool.outputSchema["required"]))
                _require(not budget or budget.reserve_tool(name), "BUDGET")
                try:
                    result = await session.call_tool(name, arguments)
                except (TimeoutError, httpx.TimeoutException):
                    if budget:
                        budget.tool_timeouts += 1
                    raise
                except Exception:
                    if budget:
                        budget.tool_errors += 1
                    raise
                value = result.structuredContent
                if result.isError:
                    if budget:
                        budget.tool_errors += 1
                    if isinstance(value, dict) and value.get("nextAction") == "REAUTHORIZE":
                        raise ToolError("AUTH")
                    if name == "get_booking_status" and isinstance(value, dict) and (
                            value.get("data", {}).get("code") == "BOOKING_NOT_FOUND"):
                        raise ToolError("NOT_FOUND")
                    raise ToolError("UNAVAILABLE")
                _require(isinstance(value, dict))
                return value

            yield call


def _leg(row, seat, *, direct, inventory_at=None):
    # CSA 的默认推荐可能是另一种席别；必须从每一程的可选报价读取本人选定的价格。
    key = "seatType" if direct else "code"
    offers = [offer for offer in row["offers"] if offer[key] == seat]
    if not offers:
        return None
    _require(len(offers) == 1)
    offer = offers[0]
    _require(offer["currency"] == "CNY")
    stock, price = offer["remaining"], offer["unitPriceCents"]
    if stock is None or price is None:
        return None
    _require(type(stock) is int and type(price) is int and stock >= 0 and price >= 0)
    if not stock or not price:
        return None
    if direct:
        if offer["canAccommodate"] is not True or offer["quotable"] is not True or not row["arrivalDateTime"]:
            return None
        departure = _instant(row["departureDateTime"]).astimezone(SH)
        arrival = _instant(row["arrivalDateTime"]).astimezone(SH)
    else:
        if offer["bookingSupported"] is not True:
            return None
        # 中转段的日期和钟点按上海时间分别返回，跨夜到达不能套用运行日。
        departure = on_day(row["departureDate"], row["startTime"])
        arrival = on_day(row["arrivalDate"], row["endTime"])
    run_date = Date.fromisoformat(row["runDate"])
    _require(run_date <= departure.date() and departure < arrival)
    _require(TRAIN.fullmatch(row["trainCode"]) and row["start"] != row["end"])
    refs = {}
    if offer.get("offerRef") is not None or offer.get("capacityRef") is not None:
        # 引用仅保存在本人的受控执行状态；terms() 白名单不会转发给同伴或模型。
        refs = dict(offer_ref=_text(offer["offerRef"], 2048), capacity_ref=_text(offer["capacityRef"], 2048))
    return {
        **refs,
        "ticket_id": _text(row["ticketId"]), "run_date": run_date.isoformat(), "train": row["trainCode"],
        "start": _text(row["start"], 20), "end": _text(row["end"], 20),
        "departure": departure.isoformat(), "arrival": arrival.isoformat(),
        "seat": seat, "price": price, "stock": stock,
        # 直达没有库存快照时间，不能拿 MCP 的 observedAt 充当来源时间。
        "inventory_updated_at": _instant(inventory_at).isoformat() if inventory_at is not None else None,
    }


def _rail_result(result, *, direct):
    _require(RAIL_FIELDS <= result.keys() and result["schemaVersion"] == "1.0")
    _require(result["sourceMode"] == "PROJECT_SIMULATED")
    data = result["data"]
    _require(data["coverage"] == ("SEARCHED_PAGES_ONLY" if direct else "RECOMMENDATIONS_ONLY"))
    _require(isinstance(data["items"], list) and len(data["items"]) <= 50 and type(data["hasMore"]) is bool)
    _require(result["status"] == ("OK" if data["items"] else "NO_MATCHES"))
    if not direct:
        _require(data["jointReservation"] is False)
    return data, _instant(result["observedAt"])


def _checked_data(result):
    _require(RAIL_FIELDS <= result.keys() and result["schemaVersion"] == "1.0"
             and result["sourceMode"] == "PROJECT_SIMULATED" and result["status"] == "OK")
    _instant(result["observedAt"])
    _require(isinstance(result["data"], dict))
    return result["data"]


class TicketingClient(_ReadClient):
    server = "xin12306-ticketing"
    allowed = {"search_direct", "search_journeys", "check_offer", "check_group_capacity", "get_search_window"}
    credential = r"tmcp_[A-Za-z0-9_-]{43}"

    async def validate_access(self, token: str, member_id: str) -> str:
        """仅用于登记时证明委托属于当前登录人。认证桥固定同源，不属于工具清单。"""
        async with self._http(token) as http:
            response = await http.get(self.url.copy_with(path="/auth/delegations/current"))
            response.raise_for_status()
            grant = response.json()
            _require(grant["memberId"] == member_id and grant["scopes"] == ["rail:read"], "AUTH")
            expiry = _instant(grant["expiresAt"])
            _require(expiry > datetime.now(timezone.utc), "AUTH")
            return expiry.isoformat()

    async def search(self, token: str, *, date: str, start: str, end: str, seat_type: str,
                     transfer: bool, train_code: str | None = None) -> dict:
        args = self._query(date, start, end, seat_type, train_code)
        async with self._session(token) as call:
            return await self._search(call, *args, transfer=transfer)

    @staticmethod
    def _query(date, start, end, seat_type, train_code):
        _require(seat_type in {"1", "2", "3", "4", "5"} and start != end)
        _require(train_code is None or TRAIN.fullmatch(train_code))
        query = {"date": date, "start": _text(start, 20), "end": _text(end, 20), "passengers": 1}
        direct_args = {**query, "seatType": seat_type, "page": 1, "size": 50}
        if train_code:
            direct_args["trainCode"] = train_code
        return query, direct_args

    @staticmethod
    async def _search(call, query, direct_args, *, transfer):
        date, start, end = query["date"], query["start"], query["end"]
        seat_type, train_code = direct_args["seatType"], direct_args.get("trainCode")
        options = []
        _require(Date.fromisoformat(date).isoformat() == date)
        if not train_code:
            # 无直达模板不等于无中转。允许中转时只查日期覆盖，不能按直达区间提前判空。
            bounds = {"date": date} if transfer else {"date": date, "start": start, "end": end}
            window = await call("get_search_window", bounds, optional=True)
            if window:
                span = _checked_data(window)
                _require(span["status"] in ("READY", "OUTSIDE_WINDOW", "PENDING_GENERATION",
                                            "NOT_COVERED", "UNKNOWN"))
                if span["status"] in ("OUTSIDE_WINDOW", "PENDING_GENERATION", "NOT_COVERED"):
                    when = span.get("nextCheckAt")
                    return dict(options=[], observed_at=window["observedAt"], coverage=span["status"],
                                truncated=False, next_check=_instant(when).isoformat() if when else None)
        data, observed = _rail_result(await call("search_direct", direct_args), direct=True)
        coverage, truncated = data["coverage"], data["hasMore"]
        for row in data["items"]:
            leg = _leg(row, seat_type, direct=True, inventory_at=row.get("inventoryUpdatedAt"))
            if leg:
                _require(leg["start"] == start and leg["end"] == end and leg["departure"][:10] == date)
                _require(not train_code or leg["train"] == train_code)
                options.append({"legs": [leg]})

        # 复核按原车、原段查询；中转推荐不能替代原车，也不代表已核验联合容量。
        if transfer and not train_code:
            journeys, when = _rail_result(await call("search_journeys", {
                **query, "seatPolicy": "SEATED_ONLY", "limit": 50,
            }), direct=False)
            coverage += "+" + journeys["coverage"]
            truncated |= journeys["hasMore"]
            observed = min(observed, when)
            for journey in journeys["items"]:
                if journey["transferCount"] != 1:
                    continue
                _require(len(journey["legs"]) == 2)
                first, last = (
                    _leg(row, seat_type, direct=False, inventory_at=journeys.get("inventoryUpdatedAt"))
                    for row in journey["legs"]
                )
                if not first or not last or first["end"] != last["start"] or first["arrival"] >= last["departure"]:
                    continue
                _require(first["start"] == start and last["end"] == end and first["departure"][:10] == date)
                options.append({"legs": [first, last]})
        return {"options": options, "observed_at": observed.isoformat(),
                "coverage": coverage, "truncated": truncated}

    async def quote(self, token, leg):
        async with self._session(token) as call:
            return await self._quote(call, leg)

    @staticmethod
    async def _quote(call, leg):
        result = _checked_data(await call("check_offer", {"offerRef": _text(leg["offer_ref"], 2048)}))
        state = result["status"]
        _require(state in ("AVAILABLE", "INSUFFICIENT", "PRICE_CHANGED", "SCHEDULE_CHANGED",
                           "EXPIRED", "QUERY_ONLY", "UNKNOWN"))
        if state in ("UNKNOWN", "EXPIRED"):
            raise ToolError("UNAVAILABLE")
        if state != "AVAILABLE":
            return None
        _require(type(result["quantity"]) is int and result["quantity"] == 1
                 and result["unitPriceCents"] == leg["price"] == result["totalPriceCents"])
        return dict(quote_ref=_text(result["quoteRef"], 2048),
                    quote_until=_instant(result["expiresAt"]).isoformat())

    async def capacity(self, token, references):
        # 同一段的双人需求不能去重。只有匿名、不可购票的 capacityRef 进入联合核验。
        _require(1 <= len(references) <= 10)
        demands = [dict(demandRef=f"d{i}", capacityRef=_text(ref, 2048)) for i, ref in enumerate(references)]
        async with self._session(token) as call:
            result = await call("check_group_capacity",
                                {"combinations": [dict(combinationId="selected", demands=demands)]})
            items = _checked_data(result)["items"]
            _require(len(items) == 1 and items[0]["combinationId"] == "selected"
                     and items[0]["demandCount"] == len(references))
            status = items[0]["status"]
            _require(status in ("FEASIBLE_AT_CHECK", "INFEASIBLE", "UNVERIFIED"))
            return status


async def recheck_leg(client, token, leg, *, require_capacity=False, current_token=None):
    """同一成员的一段只读复核共用会话。不同成员、下一段和后续写入重新建立会话。"""
    from .negotiation import terms

    query = dict(date=leg["departure"][:10], start=leg["start"], end=leg["end"],
                 seat_type=leg["seat"], train_code=leg["train"])
    # 离线回放连接器只提供 search 和 quote，和正式路径共用原条款匹配。
    session = nullcontext()
    if isinstance(client, TicketingClient):
        args = client._query(**query)
        deadline = asyncio.timeout(client.timeout)
        session = client._session(token, deadline=deadline)
    async with session as call:
        result = (await client._search(call, *args, transfer=False) if call else
                  await client.search(token, **query, transfer=False))
        actual = next((p["legs"][0] for p in result["options"]
                       if len(p["legs"]) == 1 and terms(p["legs"][0]) == terms(leg)), None)
        if not actual or "offer_ref" not in actual or (require_capacity and not actual.get("capacity_ref")):
            return actual, None
        if current_token:
            _require(current_token() == token, "AUTH")
        if call:
            # 第二次调用仍独立核价、验参和计费；维持原报价超时窗口。
            deadline.reschedule(asyncio.get_running_loop().time() + client.timeout)
            return actual, await client._quote(call, actual)
        return actual, await client.quote(token, actual)


class MemoClient(_ReadClient):
    server = "memo"
    allowed = {"memo_memory_search"}
    credential = r"memo_[a-zA-Z0-9_-]{16,256}"

    def __init__(self, url: str, timeout: float = 12, *, subject_bound: bool = False):
        super().__init__(url, timeout)
        # 现有本地 Memo 按参数 user_id 查询。只有部署方提供逐请求主体校验后才能启用。
        self.subject_bound = subject_bound

    async def search(self, token: str, *, member_id: str, session_id: str, query: str) -> list[dict]:
        _require(self.subject_bound is True, "UNAVAILABLE")
        async with self._session(token) as call:
            result = await call("memo_memory_search", {
                "user_id": _text(member_id), "session_id": _text(session_id),
                "query": _text(query, 1000), "limit": 5,
            })
            _require(result["tool"] == "memo_memory_search")
            _require(result["user_id"] == member_id and result["session_id"] == session_id, "AUTH")
            _require(isinstance(result["items"], list) and len(result["items"]) <= 5)
            memories = []
            for item in result["items"]:
                _require(item["user_id"] == member_id and item["session_id"] == session_id, "AUTH")
                _require(type(item["memory_id"]) is int and item["memory_id"] > 0)
                memories.append({"memory_id": str(item["memory_id"]), "content": _text(item["content"], 4000)})
            return memories


class KnowledgeClient(_ReadClient):
    server = "xin12306-knowledge"
    allowed = {"kb_identity", "kb_ask"}
    credential = r"kb_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}"

    async def ask(self, token: str, *, member_id: str, space: str, question: str) -> dict:
        async with self._session(token) as call:
            # 身份由 KB 根据当前凭据投影，不能以用户输入或上次会话的空间授权代替。
            identity = await call("kb_identity", {"space": _text(space)})
            _require(identity["status"] == "ok" and identity["data"]["member_id"] == member_id
                     and identity["data"]["space"] == space, "AUTH")
            result = await call("kb_ask", {"space": _text(space), "question": _text(question, 2000)})
            _require(result["status"] == "ok" and result["execution"]["degraded"] is False, "UNAVAILABLE")
            data, grounding = result["data"], result["grounding"]
            _require(data["space"] == space and grounding["searched_scope"]["space"] == space, "AUTH")
            _require(data["question"] == question and isinstance(data["citations"], list))
            # 只传本次授权空间内可回溯的原文，保留未核实状态。无引文不可推断规则成立。
            release = data["release_id"]
            if release is not None:
                _text(release)
            citations = []
            if data["citations"]:
                _require(release and data["action"] == "evidence_only")
                anchors = grounding["evidence_anchors"]
                _require(isinstance(anchors, list) and all(isinstance(a, str) and a for a in anchors)
                         and len(anchors) == len(set(anchors)))
                seen = set()
                for citation in data["citations"]:
                    ref = {key: _text(citation[key]) for key in ("document_id", "version_id", "evidence_id")}
                    _require(ref["evidence_id"] in anchors and ref["evidence_id"] not in seen)
                    seen.add(ref["evidence_id"])
                    _require(isinstance(citation["sources"], list) and citation["sources"])
                    source = citation["sources"][0]
                    _require(source["source_id"] == ref["version_id"])
                    citations.append({**ref, "quote": _text(source["quote"], 65536)})
            return {"coverage": "unverified", "release_id": release, "citations": citations}
