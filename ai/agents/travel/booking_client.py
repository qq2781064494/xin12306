"""确定性执行器独占的票务连接器。私人模型和查票委托无法取得本类的写入能力。"""

from datetime import datetime, timezone

from .mcp_clients import TicketingClient, ToolError, _checked_data, _instant, _require, _text


class BookingClient(TicketingClient):
    writes = {"prepare_booking", "submit_booking", "prepare_queue_cancel", "cancel_queue"}
    allowed = TicketingClient.allowed | writes | {"list_my_passengers", "get_booking_status"}

    def _check_tool(self, name, hints):
        if name in self.writes:
            _require(hints and hints.readOnlyHint is False and hints.idempotentHint is True)
        else:
            super()._check_tool(name, hints)

    async def authorize(self, token, subject, op, read_only):
        async with self._http(token) as http:
            response = await http.get(self.url.copy_with(path="/auth/delegations/current"))
            response.raise_for_status()
            grant = response.json()
            scopes = {"rail:read", "booking:read"}
            ids = {op["id"]}
            if op["type"] == "CANCEL":
                ids.add(op["original_id"])
                if not read_only:
                    scopes.add("booking:cancel")
            elif not read_only:
                scopes.update(("passengers:read", "booking:write"))
            _require(grant["memberId"] == subject and set(grant["scopes"]) == scopes
                     and set(grant.get("operationIds", [])) == ids, "AUTH")
            expiry = _instant(grant["expiresAt"])
            _require(expiry > datetime.now(timezone.utc), "AUTH")
            return expiry.isoformat()

    async def passengers(self, token):
        async with self._session(token) as call:
            result = await call("list_my_passengers", {"page": 1, "size": 50})
            if result["status"] == "NO_MATCHES":
                return []
            rows = _checked_data(result)["items"]
            _require(isinstance(rows, list) and len(rows) <= 50)
            return [dict(passenger_ref=_text(r["passengerRef"], 2048), label=_text(r["label"])) for r in rows]

    async def _operation(self, token, name, oid, **args):
        async with self._session(token) as call:
            result = _checked_data(await call(name, dict(operationId=oid, **args)))
            _require(result["operationId"] == oid and type(result["version"]) is int)
            _require(result["operationType"] in ("PURCHASE", "CANCEL"))
            _require(isinstance(result["businessState"], str))
            for field in ("operationTerminal", "orderTerminal", "cancelEligible", "safeToRebook"):
                _require(type(result[field]) is bool)
            for field in ("intentRef", "intentId", "slotId"):
                _text(result[field], 2048)
            for field in ("expiresAt", "departureDateTime", "arrivalDateTime"):
                _instant(result[field])
            _require(type(result["quantity"]) is int and result["quantity"] == 1
                     and type(result["unitPriceCents"]) is int and result["unitPriceCents"] > 0
                     and result["unitPriceCents"] == result["totalCents"])
            return result

    async def status(self, token, oid):
        return await self._operation(token, "get_booking_status", oid)

    async def prepare(self, token, op, passenger_ref=None):
        if op["type"] == "CANCEL":
            try:
                original = await self.status(token, op["original_id"])
            except ToolError as exc:
                raise ToolError("BEFORE_WRITE") from exc
            _require(original["operationType"] == "PURCHASE" and original["cancelEligible"] is True, "CHANGED")
            return await self._operation(token, "prepare_queue_cancel", op["id"],
                                         orderRef=_text(original["orderRef"], 2048))
        # 重新查询原车次与个人报价：过期的行程页面、换码或换授权都不能改变原始价格。
        from .negotiation import terms
        leg = op["leg"]
        try:
            observed = await self.search(token, date=leg["departure"][:10], start=leg["start"],
                                         end=leg["end"], seat_type=leg["seat"], transfer=False, train_code=leg["train"])
        except ToolError as exc:
            raise ToolError("BEFORE_WRITE") from exc
        actual = next((p["legs"][0] for p in observed["options"] if terms(p["legs"][0]) == terms(leg)), None)
        if not actual or "offer_ref" not in actual:
            raise ToolError("CHANGED")
        try:
            quote = await self.quote(token, actual)
        except ToolError as exc:
            raise ToolError("BEFORE_WRITE") from exc
        _require(quote is not None, "CHANGED")
        return await self._operation(token, "prepare_booking", op["id"], slotId=op["slot_id"],
                                     quoteRef=quote["quote_ref"], passengerRef=passenger_ref)

    async def submit(self, token, op, proof, version):
        tool = "submit_booking" if op["type"] == "PURCHASE" else "cancel_queue"
        return await self._operation(token, tool, op["id"], intentRef=op["intent_ref"],
                                     confirmationRef=proof, version=version)
