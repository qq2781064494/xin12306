package com.wei.xin12306.ticketingmcp.tool;

import com.wei.xin12306.ticketingmcp.TicketingMcpProperties;
import com.wei.xin12306.ticketingmcp.ToolFailure;
import com.wei.xin12306.ticketingmcp.security.Delegation;
import io.modelcontextprotocol.json.McpJsonDefaults;
import io.modelcontextprotocol.spec.McpSchema;
import org.springframework.stereotype.Component;

import java.util.*;

/** 显式白名单，匿名容量与个人报价均需当前会员的查票委托。 */
@Component
public class ToolCatalog {
    public record Definition(McpSchema.Tool tool, String scope, Map<String, Object> schema) { }
    private final Map<String, Definition> tools = new LinkedHashMap<>();
    private final TicketingMcpProperties properties;
    public ToolCatalog(TicketingMcpProperties properties) {
        this.properties = properties;
        var page = Map.<String, Object>of("page", integer(1, 10000, 1), "size", integer(1, 50, 10));
        add("resolve_station", "匹配项目内车站名称、拼音和简拼；城市名不自动合并为上车站。", "rail:read",
                Map.of("query", string(1, 40), "limit", integer(1, 20, 10)), "query");
        add("lookup_train", "按完整车次查基础线路；不表示所选日期已经开行。", "rail:read", Map.of("trainCode", train()), "trainCode");
        add("get_train_stops", "查某一列车运行实例的经停；runDate 是列车始发日。", "rail:read",
                Map.of("runDate", date(), "trainCode", train()), "runDate", "trainCode");
        var direct = new LinkedHashMap<String, Object>(page);
        direct.putAll(Map.of("date", date(), "start", string(1, 20), "end", string(1, 20), "trainCode", train(),
                "passengers", integer(1, 5, 1), "seatType", choice("1", "2", "3", "4", "5"),
                "departureAfter", clock(), "departureBefore", clock()));
        add("search_direct", "按实际上车日查直达余票。最多扫描三页，按席别和时间过滤并标注能否容纳人数，空结果不等于售罄。", "rail:read", direct, "date", "start", "end");
        add("search_journeys", "复用 CSA 的直达及同站换乘推荐；多段分别购票，结果不保证穷举或联合占座。", "rail:read",
                Map.of("date", date(), "start", string(1, 20), "end", string(1, 20),
                        "trainCategory", choice("ALL", "HIGH_SPEED", "CONVENTIONAL"),
                        "seatPolicy", choice("SEATED_ONLY", "ALLOW_STANDING", "STANDING_ONLY"),
                        "passengers", integer(1, 5, 1), "limit", integer(1, 50, 20)), "date", "start", "end");
        add("list_my_passengers", "只查本人已授权的乘车人摘要；标签脱敏，乘车人类型不代表优惠资格。", "passengers:read", page);
        add("list_my_tickets", "只查本人已出票项；票项引用不能用作订单或核单凭据。", "tickets:read", page);
        add("get_queue_progress", "查委托中明确指定的本人订单；前方人数为零不能证明出票完成。", "orders:read",
                Map.of("orderRef", string(1, 2048)), "orderRef");
        add("get_admission_status", "查委托中明确指定的旧队列请求；受理成功仍需继续跟踪出票。", "admission:read",
                Map.of("requestRef", string(1, 2048)), "requestRef");
        add("get_search_window", "按实际上车日核对运行图窗口；区间起终站须同时提供。就绪不代表有票。", "rail:read",
                Map.of("date", date(), "start", string(1, 20), "end", string(1, 20), "trainCode", train()), "date");
        add("check_offer", "仅复核本人选中的原段、原席别和原人数。重新核价时附上旧 quoteRef；不锁座。", "rail:read",
                Map.of("offerRef", string(1, 2048), "quoteRef", string(1, 2048)), "offerRef");
        var id = Map.of("type", "string", "pattern", "^[A-Za-z0-9_-]{1,40}$");
        var demand = Map.of("type", "object", "properties", Map.of("demandRef", id, "capacityRef", string(1, 2048)),
                "required", List.of("demandRef", "capacityRef"), "additionalProperties", false);
        var combo = Map.of("type", "object", "properties", Map.of("combinationId", id, "demands",
                        Map.of("type", "array", "minItems", 1, "maxItems", 10, "items", demand)),
                "required", List.of("combinationId", "demands"), "additionalProperties", false);
        add("check_group_capacity", "按匿名 capacityRef 独立试配最多三个备选组合。每个未购段用不同 demandRef，已购及未决段不传。", "rail:read",
                Map.of("combinations", Map.of("type", "array", "minItems", 1, "maxItems", 3, "items", combo)), "combinations");
        add("get_seat_options", "读取本人候选的相对布局和自动分配能力，不返回物理座位或锁座承诺。", "rail:read",
                Map.of("offerRef", string(1, 2048), "seatType", choice("1", "2", "3", "4", "5", "WZ"),
                        "passengers", Map.of("type", "integer", "minimum", 1, "maximum", 5)), "offerRef");
        var orders = new LinkedHashMap<String, Object>(page);
        orders.putAll(Map.of("fromDate", date(), "toDate", date(), "trainCode", train(),
                "status", choice("WAITING", "PROCESSING", "ISSUING", "ISSUED", "FAILED", "NO_STOCK", "CANCELED")));
        add("list_my_orders", "只查已落库的本人订单，日期条件为实际乘车日；不含尚未受理的排队请求。",
                "orders:list", orders);
        var op = Map.of("type", "string", "pattern", "^[0-9a-f]{32}$");
        var submit = Map.<String, Object>of("operationId", op, "intentRef", string(1, 2048),
                "version", Map.of("type", "integer", "minimum", 1, "maximum", Integer.MAX_VALUE),
                "confirmationRef", Map.of("type", "string", "pattern", "^bcf_[A-Za-z0-9_-]{43}$"));
        add("prepare_booking", "仅为本人明确选择的一位乘车人准备意图，不占座。", "booking:write",
                Map.of("operationId", op, "slotId", op, "quoteRef", string(1, 2048), "passengerRef", string(1, 2048)),
                "operationId", "slotId", "quoteRef", "passengerRef");
        add("submit_booking", "受控提交本人已确认的原意图；结果不确定时只核原操作号。", "booking:write",
                submit, "operationId", "intentRef", "version", "confirmationRef");
        add("get_booking_status", "按本人委托的原操作号核单，查无记录不表示可重新购买。", "booking:read",
                Map.of("operationId", op), "operationId");
        add("prepare_queue_cancel", "使用原购买操作的 orderRef 准备排队取消，须独立确认。", "booking:cancel",
                Map.of("operationId", op, "orderRef", string(1, 2048)), "operationId", "orderRef");
        add("cancel_queue", "仅执行本人已单独确认的取消意图，不退已出票。", "booking:cancel",
                submit, "operationId", "intentRef", "version", "confirmationRef");
    }
    private void add(String name, String description, String scope, Map<String, Object> props, String... required) {
        Map<String, Object> schema = Map.of("type", "object", "properties", props,
                "required", List.of(required), "additionalProperties", false);
        var output = Map.<String, Object>of("type", "object", "required", List.of("schemaVersion", "traceId", "observedAt", "sourceMode", "status", "data", "nextAction"),
                "properties", Map.of("schemaVersion", Map.of("type", "string"), "traceId", Map.of("type", "string"),
                        "observedAt", Map.of("type", "string"), "sourceMode", Map.of("const", "PROJECT_SIMULATED"),
                        "status", Map.of("type", "string"), "data", Map.of("type", "object"), "nextAction", Map.of("type", "string")));
        boolean writes = scope.equals("booking:write") || scope.equals("booking:cancel");
        var tool = McpSchema.Tool.builder().name(name).description(description)
                .inputSchema(new McpSchema.JsonSchema("object", props, List.of(required), false, null, null))
                .outputSchema(output).annotations(new McpSchema.ToolAnnotations(null, !writes,
                        name.equals("cancel_queue"), true, false, false)).build();
        tools.put(name, new Definition(tool, scope, schema));
    }
    public List<McpSchema.Tool> visible(Delegation grant) {
        return tools.values().stream().filter(d -> allowed(d.tool().name(), grant)).map(Definition::tool).toList();
    }
    public boolean allowed(String name, Delegation grant) {
        var definition = tools.get(name);
        if (grant == null || definition == null || !grant.scopes().contains(definition.scope())) { return false; }
        if ("list_my_orders".equals(name) && !grant.operationIds().isEmpty()) { return false; }
        if (definition.scope().startsWith("booking:")) {
            if (!properties.canReconcile() || grant.operationIds().isEmpty() || !grant.scopes().contains("booking:read")) { return false; }
            if ("get_booking_status".equals(name)) { return true; }
            if (!properties.bookingEnabled()) { return false; }
            if ("prepare_booking".equals(name) && !grant.scopes().containsAll(Set.of("rail:read", "passengers:read"))) { return false; }
            if ("prepare_queue_cancel".equals(name) && grant.operationIds().size() < 2) { return false; }
        }
        if ("get_queue_progress".equals(name) && grant.orderIds().isEmpty()
                && !(properties.queueStatusEnabled() && grant.scopes().contains("admission:read") && !grant.requestIds().isEmpty())) { return false; }
        return !"get_admission_status".equals(name) || properties.queueStatusEnabled() && !grant.requestIds().isEmpty();
    }
    public Collection<Definition> definitions() { return List.copyOf(tools.values()); }
    public void validate(String name, Map<String, Object> arguments, Delegation grant) {
        if (!allowed(name, grant)) { throw new ToolFailure("TOOL_NOT_ALLOWED"); }
        // 不依赖客户端遵守 schema；直接调用、额外 memberId 和显式 null 同样校验。
        if (!McpJsonDefaults.getSchemaValidator().validate(tools.get(name).schema(), arguments).valid()) {
            throw new ToolFailure("INVALID_ARGUMENT");
        }
        if (arguments.containsKey("operationId") && !grant.operationIds().contains(arguments.get("operationId"))) {
            throw new ToolFailure("RESOURCE_NOT_ALLOWED");
        }
    }
    private static Map<String, Object> string(int min, int max) { return Map.of("type", "string", "minLength", min, "maxLength", max, "pattern", "^\\S(?:[^\\r\\n]*\\S)?$"); }
    private static Map<String, Object> integer(int min, int max, int fallback) { return Map.of("type", "integer", "minimum", min, "maximum", max, "default", fallback); }
    private static Map<String, Object> choice(String... choices) { return Map.of("type", "string", "enum", List.of(choices)); }
    private static Map<String, Object> train() { return Map.of("type", "string", "pattern", "^[A-Za-z]?[0-9]{1,5}$"); }
    private static Map<String, Object> date() { return Map.of("type", "string", "pattern", "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "format", "date"); }
    private static Map<String, Object> clock() { return Map.of("type", "string", "pattern", "^([01][0-9]|2[0-3]):[0-5][0-9]$"); }
}
