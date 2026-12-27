"""JUnit 仅连接随机回环端口的受控 Java MCP；会员、挑战及票务回执全部是虚构测试值。"""

import asyncio
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ai" / "agents"))
from travel.booking_client import BookingClient


async def exercise():
    client = BookingClient(f"http://127.0.0.1:{int(sys.argv[1])}/mcp")
    buy, undo = os.environ["TEST_PURCHASE"], os.environ["TEST_CANCEL"]
    op = {"id": "a" * 32, "type": "PURCHASE", "slot_id": "d" * 32}
    await client.authorize(buy, "1", op, False)
    journey = await client.search(buy, date="2090-01-01", start="武昌", end="长沙", seat_type="2", transfer=False)
    leg = journey["options"][0]["legs"][0]
    assert leg["run_date"] == "2089-12-31" and leg["price"] == 12345
    assert await client.capacity(buy, [leg["capacity_ref"]]) == "FEASIBLE_AT_CHECK"
    op["leg"] = leg
    passenger = (await client.passengers(buy))[0]
    ready = await client.prepare(buy, op, passenger["passenger_ref"])
    assert ready["businessState"] == "AWAITING_CONFIRMATION"
    op["intent_ref"] = ready["intentRef"]
    sent = await client.submit(buy, op, "bcf_" + "t" * 43, 2)
    assert sent["businessState"] == "WAITING" and not sent["safeToRebook"]
    assert "orderId" not in sent and "passengerNames" not in sent
    cancel = {"id": "b" * 32, "type": "CANCEL", "original_id": op["id"]}
    await client.authorize(undo, "1", cancel, False)
    ready = await client.prepare(undo, cancel)
    cancel["intent_ref"] = ready["intentRef"]
    done = await client.submit(undo, cancel, "bcf_" + "s" * 43, 2)
    assert done["operationType"] == "CANCEL" and done["businessState"] == "CANCELED"
    print("BOOKING_PROTOCOL_OK")


if __name__ == "__main__":
    asyncio.run(exercise())
