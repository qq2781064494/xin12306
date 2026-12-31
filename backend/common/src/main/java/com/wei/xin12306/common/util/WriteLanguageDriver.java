package com.wei.xin12306.common.util;

import org.apache.ibatis.builder.BuilderException;
import org.apache.ibatis.executor.parameter.ParameterHandler;
import org.apache.ibatis.mapping.*;
import org.apache.ibatis.parsing.XNode;
import org.apache.ibatis.scripting.xmltags.ForEachSqlNode;
import org.apache.ibatis.scripting.xmltags.XMLLanguageDriver;
import org.apache.ibatis.session.Configuration;
import org.w3c.dom.Element;
import org.w3c.dom.Node;

import java.util.*;

/** 按 Mapper 白名单展开非空写入或复用固定批写模板，保留默认的 SQL 解析与参数处理。 */
public final class WriteLanguageDriver extends XMLLanguageDriver {
    @Override
    public ParameterHandler createParameterHandler(MappedStatement statement, Object value, BoundSql sql) {
        // 保留 MyBatis-Plus 的自动填充以及普通 MyBatis 的默认绑定方式。
        var driver = statement.getConfiguration().getDefaultScriptingLanguageInstance();
        return driver instanceof WriteLanguageDriver ? super.createParameterHandler(statement, value, sql)
                : driver.createParameterHandler(statement, value, sql);
    }

    @Override
    public SqlSource createSqlSource(Configuration config, XNode script, Class<?> type) {
        var driver = config.getDefaultScriptingLanguageInstance();
        boolean batch = "insertMany".equals(script.getStringAttribute("id"));
        var node = batch ? script : selective(script);
        var source = driver instanceof WriteLanguageDriver ? super.createSqlSource(config, node, type)
                : driver.createSqlSource(config, node, type);
        return batch ? batches(config, node, source) : source;
    }

    private static XNode selective(XNode script) {
        // 只遍历当前文件的顶层定义和映射列，避免每条语句重复编译多次 XPath。
        var fields = new HashMap<String, Element>();
        String base = null, selective = null;
        var root = script.getNode().getOwnerDocument().getDocumentElement();
        for (var node = root.getFirstChild(); node != null; node = node.getNextSibling()) {
            if (!(node instanceof Element e)) continue;
            switch (e.getAttribute("id")) {
                case "Base_Column_List" -> base = e.getTextContent();
                case "Selective_Column_List" -> selective = e.getTextContent();
                case "BaseResultMap", "ResultMapWithBLOBs" -> {
                    for (var n = e.getFirstChild(); n != null; n = n.getNextSibling()) {
                        if (n instanceof Element f) fields.put(f.getAttribute("column"), f);
                    }
                }
            }
        }
        // 仅修改副本；MyBatis 延迟解析或重试加载时仍从空的 trim / set 开始。
        var copy = (Element) script.getNode().cloneNode(true);
        var trims = copy.getElementsByTagName("trim");
        var set = copy.getElementsByTagName("set").item(0);
        var operation = script.getStringAttribute("id");
        boolean byExample = "updateByExampleSelective".equals(operation);
        for (String item : (selective == null ? base : selective).split(",")) {
            String sql = item.strip(), name = sql.replace("`", "");
            // 每个字段仅消费一次，重复列和未知列均在加载时拒绝。
            var field = fields.remove(name);
            if (field == null || !field.hasAttribute("jdbcType")) {
                throw new BuilderException("非空写入列重复或没有 JDBC 映射：" + sql);
            }
            String property = field.getAttribute("property");
            if (byExample) property = "record." + property;
            String binding = "#{" + property + ",jdbcType=" + field.getAttribute("jdbcType") + "}";
            switch (operation) {
                case "insertSelective" -> {
                    append(trims.item(0), property, sql);
                    append(trims.item(1), property, binding);
                }
                case "updateByExampleSelective", "updateByPrimaryKeySelective" -> {
                    if (byExample || !"id".equals(field.getTagName())) {
                        append(set, property, sql + " = " + binding);
                    }
                }
                default -> throw new BuilderException("不支持的非空写入：" + operation);
            }
        }
        return script.newXNode(copy);
    }

    private static void append(Node parent, String property, String text) {
        var condition = parent.getOwnerDocument().createElement("if");
        condition.setAttribute("test", property + " != null");
        condition.setTextContent(text + ",");
        parent.appendChild(condition);
    }

    private record Plan(String sql, List<ParameterMapping> bindings) { }

    private static SqlSource batches(Configuration config, XNode script, SqlSource original) {
        var children = script.getChildren();
        // 已核对本版本 ParameterMapping 不持有值。升级或缺失版本信息时先使用原始绑定。
        if (!"3.5.11".equals(ParameterMapping.class.getPackage().getImplementationVersion())
                || children.size() != 1 || !"foreach".equals(children.get(0).getName())
                || !children.get(0).getChildren().isEmpty()
                || children.get(0).getStringAttribute("index") != null
                || !"records".equals(children.get(0).getStringAttribute("collection"))
                || !"r".equals(children.get(0).getStringAttribute("item"))
                || script.getNode().getTextContent().contains("${")) {
            return original;
        }
        var namespace = script.getParent().getStringAttribute("namespace");
        var rowType = config.getResultMap(namespace + ".BaseResultMap").getType();
        // 缓存随本条映射一起释放，限制不同长度的尾批数量。
        Map<Integer, Plan> plans = Collections.synchronizedMap(new LinkedHashMap<>(16, .75f, true) {
            @Override protected boolean removeEldestEntry(Map.Entry<Integer, Plan> eldest) { return size() > 8; }
        });
        return input -> {
            if (!(input instanceof Map<?, ?> params) || !(params.get("records") instanceof List<?> records)
                    || records.isEmpty() || records.size() > 256) return original.getBoundSql(input);
            // 不同类型和空行会改变 MyBatis 根据 getter 推断的 TypeHandler。
            for (var row : records) {
                if (row == null || row.getClass() != rowType) return original.getBoundSql(input);
            }
            Plan plan = plans.computeIfAbsent(records.size(), n -> {
                BoundSql first = original.getBoundSql(input);
                return new Plan(first.getSql(), List.copyOf(first.getParameterMappings()));
            });
            // 每次为本次请求重建 foreach 的参数上下文，保持原 MyBatis 日期/时间处理器。
            var bound = new BoundSql(config, plan.sql(), plan.bindings(), input);
            bound.setAdditionalParameter("_parameter", input);
            bound.setAdditionalParameter("_databaseId", config.getDatabaseId());
            int i = 0;
            for (var row : records) bound.setAdditionalParameter(ForEachSqlNode.ITEM_PREFIX + "r_" + i++, row);
            return bound;
        };
    }
}
