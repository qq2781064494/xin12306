---
{
  "id": "K-CHILD-FREE-SEAT",
  "type": "concept",
  "version": 1,
  "status": "draft",
  "scope": "ordinary_domestic_rail",
  "provides": ["child.separate_seat.ticket_type"],
  "facts": [{"key": "child.separate_seat.ticket_type", "text": "符合免费携带条件的儿童单独使用席位时，应购买儿童优惠票。", "when": {"eligible_for_free_travel": true, "separate_seat": true}, "faq_id": "FAQ-CHILDREN-02", "quote": "免费乘车的儿童单独使用席位时应购买儿童优惠票。"}],
  "expansion_terms": ["儿童优惠票"],
  "evidence": [{"faq_id": "FAQ-CHILDREN-02", "quote": "免费乘车的儿童单独使用席位时应购买儿童优惠票。"}],
  "relations": [{"type": "requires", "target": "K-CHILD-IDENTITY"}, {"type": "related", "target": "K-CHILD-AGE"}],
  "effective_from": null,
  "effective_to": null
}
---
# 免费携带条件与单独使用席位

## 结论

一名持票成年人可免费携带一名未满 6 周岁且不单独占用席位的儿童。原本符合免费乘车条件的儿童需要单独使用席位时，应购买儿童优惠票。

## 适用边界

要先确认乘车时年龄、同行持票成年人及儿童人数、是否单独占座。“儿童优惠票”是购票类型，不能推断具体车次的实际价格。
购票后续还需确认 [儿童优惠票的证件要求](K-CHILD-IDENTITY.md)。

## 待核实事项

没有完整上下文时先澄清。跨境票和特殊席别优惠需单独规则。
