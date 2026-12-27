"""各入口共用的时钟和稳定业务标识。"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")


def uid():
    return uuid.uuid4().hex


def digest(value):
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def iso(ts):
    return datetime.fromtimestamp(ts, SH).isoformat(timespec="seconds")


def epoch(value):
    return int(datetime.fromisoformat(value).timestamp())


def on_day(date, clock="00:00"):
    return datetime.fromisoformat(date + "T" + clock).replace(tzinfo=SH)


def deadline(date):
    # 日界线取上海时区；到达当天仍可完成会合，不能再选择已发车的车次。
    return int((on_day(date) + timedelta(days=1)).timestamp())


class Problem(Exception):
    def __init__(self, detail, status=409):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def require(test, detail="未找到记录", status=404):
    if not test:
        raise Problem(detail, status)
