package com.wei.xin12306.business.domain;

import org.apache.ibatis.builder.xml.XMLMapperBuilder;
import org.apache.ibatis.builder.BuilderException;
import org.apache.ibatis.mapping.ParameterMapping;
import org.apache.ibatis.session.Configuration;
import org.junit.jupiter.api.Test;

import java.util.Date;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/** 通过实际 XML 和 OGNL 检查编译生成的条件，不需要业务数据库。 */
class ExampleMapperTest {
    private static final String MAPPER = "com.wei.xin12306.business.mapper.DailyTrainTicketMapper.";

    private Configuration load() throws Exception {
        var config = new Configuration();
        String xml = "mapper/DailyTrainTicketMapper.xml";
        try (var input = getClass().getClassLoader().getResourceAsStream(xml)) {
            new XMLMapperBuilder(input, config, xml, config.getSqlFragments()).parse();
        }
        return config;
    }

    @Test
    void sparseWritesKeepHardSeatZeroAndSeparateRecordFromPredicate() throws Exception {
        var config = load();
        var ticket = new DailyTrainTicket();
        ticket.setId(71L);
        ticket.setYz(0);
        ticket.setStart("上海");
        var insert = config.getMappedStatement(MAPPER + "insertSelective").getBoundSql(ticket);
        assertEquals("insertintodaily_train_ticket(yz,id,`start`)values(?,?,?)", insert.getSql().replaceAll("\\s+", ""));
        var primary = config.getMappedStatement(MAPPER + "updateByPrimaryKeySelective").getBoundSql(ticket);
        assertEquals(List.of("yz", "start", "id"), primary.getParameterMappings().stream()
                .map(ParameterMapping::getProperty).toList());
        // 按 Example 更新时 SET 中仍有 record.id，不能把它当作 WHERE 中的主键值。
        var filter = new DailyTrainTicketExample();
        filter.createCriteria().andIdEqualTo(83L);
        var update = config.getMappedStatement(MAPPER + "updateByExampleSelective")
                .getBoundSql(Map.of("record", ticket, "example", filter));
        var parameters = update.getParameterMappings();
        assertEquals(List.of("record.yz", "record.id", "record.start"),
                parameters.subList(0, 3).stream().map(ParameterMapping::getProperty).toList());
        assertEquals(83L, update.getAdditionalParameter(parameters.get(3).getProperty()));
        assertTrue(update.getSql().contains("WHERE"));
    }

    @Test
    void fullWritesKeepTheLocatorSeparateFromTheReplacementId() throws Exception {
        var config = load();
        var ticket = new DailyTrainTicket();
        ticket.setId(71L);
        var filter = new DailyTrainTicketExample();
        filter.createCriteria().andIdEqualTo(83L);
        // 两套入口复用同一列定义。按条件更新允许改主键，按主键更新只能用它定位。
        var byId = config.getMappedStatement(MAPPER + "updateByPrimaryKey").getBoundSql(ticket);
        var byFilter = config.getMappedStatement(MAPPER + "updateByExample")
                .getBoundSql(Map.of("record", ticket, "example", filter));
        var replacement = byFilter.getParameterMappings();
        assertEquals("record.id", replacement.get(2).getProperty());
        assertEquals(83L, byFilter.getAdditionalParameter(replacement.get(replacement.size() - 1).getProperty()));
        var primary = byId.getParameterMappings();
        assertEquals("id", primary.get(primary.size() - 1).getProperty());
        for (int i = 0; i < primary.size() - 1; i++) {
            var other = replacement.get(i < 2 ? i : i + 1);
            assertEquals("record." + primary.get(i).getProperty(), other.getProperty());
            assertEquals(primary.get(i).getJdbcType(), other.getJdbcType());
        }
    }

    @Test
    void concurrentBatchesNeverReuseThePreviousRows() throws Exception {
        var insert = load().getMappedStatement(MAPPER + "insertMany");
        // 同一 Mapper 交替写相同长度和不同尾批，每次都要绑定当前票号、运行日和实际乘车日。
        java.util.stream.IntStream.range(0, 64).parallel().forEach(i -> {
            var rows = java.util.stream.IntStream.rangeClosed(0, i % 11).mapToObj(j -> {
                var row = new DailyTrainTicket();
                row.setId(100L * i + j);
                row.setDate(new Date(i * 86400000L));
                row.setDepartureDate(j % 2 == 0 ? row.getDate() : null);
                return row;
            }).toList();
            var sql = insert.getBoundSql(Map.of("records", rows));
            var bindings = sql.getParameterMappings();
            assertEquals(25 * rows.size(), bindings.size());
            for (int j = 0; j < rows.size(); j++) {
                int offset = j * 25;
                assertEquals(rows.get(j).getId(), sql.getAdditionalParameter(bindings.get(offset).getProperty()));
                assertEquals(rows.get(j).getDate(), sql.getAdditionalParameter(bindings.get(offset + 1).getProperty()));
                assertEquals(rows.get(j).getDepartureDate(), sql.getAdditionalParameter(bindings.get(offset + 21).getProperty()));
            }
        });
    }

    @Test
    void onlyOrdinaryCountAllowsMissingFilter() throws Exception {
        var config = load();
        // 跨日计数必须有查询对象，不能把缺失入参当作无条件计数。
        assertThrows(BuilderException.class, () -> config.getMappedStatement(MAPPER + "selectAcrossDays_COUNT").getBoundSql(null));
        assertTrue(config.getMappedStatement(MAPPER + "countByExample").getBoundSql(null).getParameterMappings().isEmpty());
    }

    @Test
    void boardingDateFallbackUsesSeparateGroupsAndJdbcTypes() throws Exception {
        var config = load();

        var query = new DailyTrainTicketExample();
        Date day = new Date(123456789);
        String start = "上海' OR 1=1";
        query.createCriteria().andDepartureDateEqualTo(day).andStartEqualTo(start);
        query.or().andDepartureDateIsNull().andDateEqualTo(day).andStartTimeIn(List.of(day))
                .andCreateTimeBetween(day, day);
        var statement = config.getMappedStatement(MAPPER + "selectByExample");
        var bound = statement.getBoundSql(query);
        String sql = bound.getSql().replaceAll("\\s+", " ");
        assertTrue(sql.contains("departure_date = ? and `start` = ?"), sql);
        assertTrue(sql.matches(".*\\) or *\\(.*"), sql);
        assertTrue(sql.contains("departure_date is null and `date` = ? and start_time in"), sql);
        assertFalse(sql.contains(start));
        assertEquals(6, bound.getParameterMappings().size());
        var filters = query.getOredCriteria().get(1).getAllCriteria();
        assertInstanceOf(java.sql.Date.class, filters.get(1).getValue());
        assertInstanceOf(java.sql.Time.class, ((List<?>) filters.get(2).getValue()).get(0));
        assertSame(day, filters.get(3).getSecondValue());
        query.clear();
        assertTrue(query.getOredCriteria().isEmpty());
        assertThrows(RuntimeException.class, () -> query.createCriteria().andDateIn(List.of()));
    }
}
