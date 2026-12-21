---
{
  "id": "K-CHANGE-REFUND",
  "type": "concept",
  "version": 1,
  "status": "draft",
  "scope": "ordinary_domestic_rail",
  "provides": ["changed_ticket.refund.eligibility"],
  "facts": [
    {"key": "changed_ticket.refund.eligibility", "text": "开车前办理过改签，后来取消行程的，可按规定退票；具体费用需另行核实。", "when": {"changed_before_original_departure": true}, "faq_id": "FAQ-CHANGE-05", "quote": "车票改签后，旅客取消旅行的，可以按规定退票"},
    {"key": "changed_ticket.refund.eligibility", "text": "开车后改签的车票不能退票。", "when": {"changed_before_original_departure": false}, "faq_id": "FAQ-CHANGE-05", "quote": "开车后改签的车票不能退票。", "terminal": true}
  ],
  "expansion_terms": ["退票"],
  "evidence": [
    {"faq_id": "FAQ-CHANGE-05", "quote": "车票改签后，旅客取消旅行的，可以按规定退票"},
    {"faq_id": "FAQ-CHANGE-05", "quote": "开车后改签的车票不能退票。"}
  ],
  "relations": [{"type": "requires", "target": "K-REFUND-CHANNEL"}],
  "effective_from": null,
  "effective_to": null
}
---
# 改签后取消行程的退票边界

## 结论

来源允许车票改签后取消旅行时按规定退票，同时明确开车后改签的车票不能退票。

## 适用边界

必须区分“何时办理过改签”和“当前是否开车”。不明确时先澄清，不能把“改签后可退”写成无条件承诺。
满足条件后，再查询 [退票办理渠道](K-REFUND-CHANNEL.md)。

## 待核实事项

退票费、特殊退票政策及订单实际状态不在本条内。
