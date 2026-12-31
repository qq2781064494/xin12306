# 14 · 从 Java 语法树还原一个排队接口

先打开 [QueuedAdmissionController](../../backend/business/src/main/java/com/wei/xin12306/business/controller/QueuedAdmissionController.java)。如果只搜索 `@PostMapping`，看到的方法注解本身没有路径。要知道路由，必须回到类上的 `@RequestMapping`。同名注解还可能出现在其他控制器和注释里，单条正则很难维护这种作用域。

## 把源码看成嵌套结构

[java_facts](../../ai/knowledge-base/scripts/kb_code_extract.py) 使用 tree-sitter Java 解析源文件。下面省略不影响本例的语法节点：

```text
program
  package_declaration
  class_declaration: QueuedAdmissionController
    modifiers: RestController、RequestMapping、ConditionalOnProperty
    body
      constructor_declaration: QueuedAdmissionController
      method_declaration: enqueue
        modifiers: PostMapping
        parameters: ConfirmOrderDoReq、HttpServletRequest
      method_declaration: status
        modifiers: GetMapping("/{requestId}")
        parameters: String
```

原始源码编码为字节后交给解析器。节点的 `start_byte/end_byte` 对应字节区间，如果直接拿来切有中文注释的 Python 字符串，后面名称可能错位。实现先从字节序列切片再解码，而行号取零基行号加一。方法起始行可以是注解所在行，不一定是 `public` 那一行。

## 一次遍历得到两类产物

1. `visit` 维护包名和嵌套类型路径。类、接口、枚举、record 都作为 `kind=class` 存入，真实声明种类在 metadata 中。方法与构造器用类型限定名、方法名和参数类型组成签名。示例中 `find(Long)` 和 `find(String)` 就不会互相覆盖。这不是完整 Java 编译器的重载解析。
2. `annotations` 从修饰节点收集注解，支持常见的 `value`、`path` 和字符串字面量。只有识别成 `Controller` 或 `RestController` 的类型才组合端点。`GetMapping` 等提供固定方法；普通 `RequestMapping` 未声明方法时可标成 ANY。
3. 拼接类级与方法级路径，去掉连接处多余的斜杠。类映射 `/confirm-order/requests` 加无路径的 POST 仍是这个地址，加 GET 的 `/{requestId}` 得到状态查询。

**为什么 Mapper 里的 SQL 会影响控制器索引？** 旧扫描器把注解里的字符串都交给 JSON 解码，遇到 [TicketMapper 的多行文本块](../../backend/member/src/main/java/com/wei/xin12306/member/mapper/TicketMapper.java)就可能中止整次发布。现只解码路由注解参数，无法解码的路由字面量记录警告，不猜 URL。`@Insert` 本身不会生成 Web 端点。可运行[多行 SQL 回归](../../ai/knowledge-base/scripts/test_code_sources.py)验证同批控制器仍可查。

## 当前源码实读

本次编写时直接用根目录虚拟环境调用 `java_facts` 读取上述控制器，得到 1 个类型、1 个构造器、2 个业务方法、2 条端点，解析警告为空。

| 方法 | Controller 相对路径 | 绑定的符号尾部 |
| --- | --- | --- |
| POST | `/confirm-order/requests` | `enqueue(ConfirmOrderDoReq,HttpServletRequest)` |
| GET | `/confirm-order/requests/{requestId}` | `status(String)` |

这一步只运行现有静态提取函数，没有启动 Java 或调用线上接口。注意类还有 `@ConditionalOnProperty`，是否启用取决于 `orders.queue.enabled`。返回的 `path_scope=controller_relative` 也没有包含服务上下文、网关路由和鉴权要求。把上表直接当作任何环境的完整 URL，可能得到错误结论。

```mermaid
flowchart TD
    A["类级路径 /confirm-order/requests"] --> B["enqueue：PostMapping"]
    A --> C["status：GetMapping"]
    B --> D["方法无附加路径"]
    C --> E["拼上 /{requestId}"]
    D --> F["生成 POST 相对路由"]
    E --> G["生成 GET 相对路由"]
    F --> H["仍需核对开关和网关前缀"]
    G --> H
```

## 为什么有时没有警告也不代表解析完整

树能解析合法 Java，并不表示项目实现了所有 Spring 语义。常量表达式、运行时配置占位符、继承来的接口映射、自定义组合注解都需要额外解析。当前逻辑按选定的语法结构收集字段，不能将未解析的表达式当作已求值的路径。即使源语法完全正确，也可能缺少某种业务映射。

## 实验与自测

```bash
# 仅读取仓库中的一份 Java 文件；输出静态相对映射
.venv/bin/python -B -c 'import sys
from pathlib import Path
sys.path.insert(0, "ai/knowledge-base/scripts")
from kb_code_extract import java_facts
source = Path("backend/business/src/main/java/com/wei/xin12306/business/controller/QueuedAdmissionController.java")
facts = java_facts(source.read_text(encoding="utf-8"))
for endpoint in facts["endpoints"]:
    print(endpoint["method"], endpoint["path"], endpoint["symbol"])'
```

再看[重载回归](../../ai/knowledge-base/scripts/test_code_sources.py) `test_ast_endpoints_overloads_tables_and_secret_redaction`。**预期**：`demo.Orders.find(Long)` 和 `demo.Orders.find(String)` 都有符号记录，但只有带映射注解的方法生成 GET 端点。

**自测：** 能否通过 `query_class("enqueue")` 找到这个方法？

**参考答案：** 不能把类型查询当作方法查询。当前 `query_class` 限定 `kind='class'`。可用端点的符号片段查找或按文件全文定位，最后在固定版本中读上下文。

---

[上一章：代码源与版本快照](13-代码源与版本快照.md) · [本卷目录](README.md) · [下一章：MyBatis与表引用](15-MyBatis与表引用.md)
