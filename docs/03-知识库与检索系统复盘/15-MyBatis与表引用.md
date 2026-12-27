# 15 · 订单查询能解析，为什么扣库存的 XML 查不到

从表名追踪业务时，最容易忽略的是：MyBatis XML 是能在运行时生成 SQL 的模板，不一定是一条现成的 SQL。本章用当前仓库一次可复查的小实验，观察这个区别怎样影响检索结果。

## 先看能解析的例子

[ConfirmOrderMapper.xml](../../backend/business/src/main/resources/mapper/ConfirmOrderMapper.xml) 的 `selectPendingWork` 从 `confirm_order` 选择指定日期、车次、状态为 I 的订单，排除 `order_retry` 中下一次重试时间未到的记录，最后按订单 ID 排序并限制 64 条。语句外层和子查询各有一张表。

[mapper_facts](../../ai/knowledge-base/scripts/kb_code_extract.py) 的工作顺序：

1. 使用 XML 解析器读取 Mapper，收集同文件 `sql` 片段。每个 `select/insert/update/delete` 分别处理。遇到 `include` 尝试按片段 ID 展开，已走过的片段不再递归。
2. 拼接节点中的文字、子节点内容及尾部文字。把 `#{date}` 这类绑定参数替换为问号；直接文本替换的占位符用动态标记占位，该标记不能被登记成真实表。
3. 让 SQLGlot 按 MySQL 方言解析，在语法树内寻找表节点，包括嵌套查询。对每张表记录命名空间、语句 ID、操作标签和有限的动态标记。
4. SQL 未能解析时记录该语句的警告，并继续处理其他语句。整份 XML 也可能在更外层失败；[build_index](../../ai/knowledge-base/scripts/kb_sources.py) 分别累计 XML 与 SQL 警告。

因此一条 `selectPendingWork` 会生成两条映射。`operation` 来自 XML 的操作标签，并不是逐表的读写流向分析；一条复杂写语句引用的其他表也可能只是读取来源。

## 再看无法解析的例子

[DailyTrainTicketMapperCust.xml](../../backend/business/src/main/resources/mapper/cust/DailyTrainTicketMapperCust.xml) 的 `lockAffected` 用 choose 根据席别选择要锁定和读取的库存列。`updateCountBySell` 则按席别条件只生成一个列的减一表达式。运行时参数确定后它们可以各自产生一条 SQL；静态提取器却没有执行 OGNL 条件的上下文。

例如原本应只出现 `edz = edz - 1` 的位置，静态拼接会出现多个互斥席别分支的文本。把这些文字送给 SQL 解析器，不能保证得到合法的语法树。此时不能随意选择某一类席别来把索引“补齐”。

```mermaid
flowchart TD
    A["抽取 Mapper 语句文本"] --> B["selectPendingWork"]
    A --> C["updateCountBySell"]
    B --> D["解析主查询和子查询"]
    D --> F["写入两条表引用"]
    C --> E["多个席别分支同时出现"]
    E --> G["解析警告，无该语句映射"]
    G --> H["回到 XML 和调用参数复核"]
```

## 可复现实验：直接使用工程解析器

在根目录执行，仅读两个 Mapper，不连接数据库，也不创建代码源或变更发布。

```bash
.venv/bin/python -B -c 'import sys
from pathlib import Path
sys.path.insert(0, "ai/knowledge-base/scripts")
from kb_code_extract import mapper_facts
folder = Path("backend/business/src/main/resources/mapper")
wanted = {"selectPendingWork", "lockAffected", "updateCountBySell"}
for name in ("ConfirmOrderMapper.xml", "cust/DailyTrainTicketMapperCust.xml"):
    result = mapper_facts((folder / name).read_text(encoding="utf-8"))
    print(name, [(r["statement"], r["table"]) for r in result["tables"] if r["statement"] in wanted])
    print([w for w in result["warnings"] if w.split(": ")[-1] in wanted])'
```

本次编写时核对的结果如下，只列三个目标语句：

| 语句 | 提取出的表 | 警告 |
| --- | --- | --- |
| `selectPendingWork` | `confirm_order`、`order_retry` | 该语句无警告 |
| `lockAffected` | 无结构化表记录 | `Unresolved dynamic SQL` |
| `updateCountBySell` | 无结构化表记录 | `Unresolved dynamic SQL` |

**结论边界**：这是当前源码在现有静态提取器下的表现；既不是运行时 SQL 执行失败，也不是说 `daily_train_ticket` 在整个索引里一条记录都没有。其他文件可能仍成功解析这张表。`dynamic` 字段只能描述已经产出记录的有限标签识别，不能把“解析失败”自动变为 `dynamic=true` 的完整映射。

## 怎样继续找证据

结构化查询没有看到预期语句时，全文定位 `updateCountBySell`，再使用 `code_read` 看 XML、[Mapper 接口](../../backend/business/src/main/java/com/wei/xin12306/business/mapper/cust/DailyTrainTicketMapperCust.java) 和调用方。若要证明某个特定席别真的生成了正确的扣减语句，需要使用绑定参数后的运行日志、受控集成测试和独立库存对账。第 17 章会把这条证据链与历史事故串起来。

**自测：** 动态表名未能解析时，能否直接把查询结果记成“此表没有写入者”？

**参考答案：** 不能。最多报告当前版本已索引的静态引用以及未覆盖范围。可以补做全文检索、读模板和调用参数，按业务路径检查运行证据。若改进检测器，也应把无法确认的关系保留为候选，而非确证。

---

[上一章：Java语法树与接口](14-Java语法树与接口.md) · [本卷目录](README.md) · [下一章：代码索引与查询](16-代码索引与查询.md)
