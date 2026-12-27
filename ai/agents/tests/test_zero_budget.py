"""零预算保留本人硬上限，不代表免票资格，也不能从零等待时间推断。"""

import unittest

from benchmark.fixtures import slot_reply
from travel.advisor import InvalidSuggestion
from travel.interpret import validate_mandate


class ZeroBudget(unittest.TestCase):
    def test_literal_zero_fare_cap_preserves_other_fields(self):
        text = "我仅允许票钱0元，二等座。"
        raw = slot_reply(dict(items=[dict(field="budget", value="0", quote="票钱0元"),
                                    dict(field="seat_type", value="2", quote="二等座")], unclear=[]), text)
        self.assertEqual(validate_mandate(text, raw), dict(fields=dict(budget=0, seat_type="2"), questions=[]))

    def test_zero_minutes_do_not_supply_a_zero_fare_cap(self):
        text = "我可以等0分钟。"
        raw = slot_reply(dict(items=[dict(field="budget", value="0", quote="等0分钟")], unclear=[]), text)
        with self.assertRaises(InvalidSuggestion):
            validate_mandate(text, raw)
