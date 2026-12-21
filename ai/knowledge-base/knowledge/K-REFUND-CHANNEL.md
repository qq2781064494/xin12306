---
{
  "id": "K-REFUND-CHANNEL",
  "type": "concept",
  "version": 1,
  "status": "draft",
  "scope": "ordinary_domestic_rail",
  "provides": ["ticket.refund.channels"],
  "facts": [{"key": "ticket.refund.channels", "text": "网站购买、未检票且尚未开车的车票，可通过12306网站或车站指定窗口办理退票。", "when": {"before_current_departure": true, "unused": true, "purchased_on_12306": true}, "faq_id": "FAQ-REFUND-01", "quote": "均可在开车前通过12306.cn网站或车站指定窗口办理退票手续。"}],
  "evidence": [{"faq_id": "FAQ-REFUND-01", "quote": "均可在开车前通过12306.cn网站或车站指定窗口办理退票手续。"}],
  "relations": [],
  "effective_from": null,
  "effective_to": null
}
---
# 网站购票的普通退票渠道

## 结论

在 12306.cn 网站购买且未检票使用的车票，来源说明可在开车前通过网站或车站指定窗口办理退票。

## 适用边界

前提是网站购票、未检票使用、开车前。仅描述办理渠道，不证明某笔订单已完成退款，也不计算退票费。

## 待核实事项

支付、报销凭证、误购、停运等特殊情形应另查有效规则。当前语料未完整覆盖。
