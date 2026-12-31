package com.wei.xin12306.business.service.journey;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.wei.xin12306.business.controller.JourneyController;
import com.zaxxer.hikari.HikariDataSource;
import org.junit.jupiter.api.Test;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.transaction.annotation.AnnotationTransactionAttributeSource;
import org.springframework.transaction.interceptor.TransactionInterceptor;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;

/** 显式运行的隔离基准。使用真实 JDBC 事务和 MVC 序列化，不连接应用实例。 */
class JourneyDatabaseBenchmark {
    @Test void denseIntervals() {
        // 512 站是时刻模板允许的上限；只计索引构造，随后逐个核对原对象。
        var day = LocalDate.of(2026, 12, 29);
        for (int n : new int[]{10, 37, 128, 256, 512}) {
            var tickets = new ArrayList<JourneyModel.Ticket>();
            for (int i = 1; i < n; i++) {
                for (int j = i + 1; j <= n; j++) {
                    tickets.add(new JourneyModel.Ticket(tickets.size() + 1, "run", day, "G1", "G",
                            "S" + i, "S" + j, i, j, i, j, List.of()));
                }
            }
            long start = System.nanoTime();
            var snapshot = new JourneyModel.Snapshot(1, java.time.Instant.now(), tickets);
            long elapsed = System.nanoTime() - start;
            for (var ticket : tickets) assertSame(ticket, snapshot.runs[0].interval(ticket.from(), ticket.to()));
            System.out.println("DENSE " + n + " " + tickets.size() + " " + elapsed);
        }
    }

    @Test void readAndVerify() throws Exception {
        var json = new ObjectMapper();
        try (var ds = new HikariDataSource()) {
            int port = Integer.parseInt(System.getenv("BENCH_MYSQL_PORT"));
            ds.setJdbcUrl("jdbc:mysql://127.0.0.1:" + port + "/bench?useSSL=false&serverTimezone=Asia/Shanghai");
            ds.setReadOnly(true);
            ds.setUsername("bench");
            ds.setPassword(Files.readString(Path.of(System.getenv("BENCH_PASSWORD_FILE"))).strip());
            var jdbc = new JdbcTemplate(ds);
            var proxy = new ProxyFactory(new JourneyRepository(jdbc));
            proxy.addAdvice(new TransactionInterceptor(new DataSourceTransactionManager(ds),
                    new AnnotationTransactionAttributeSource()));
            var repo = (JourneyRepository) proxy.getProxy();
            var day = jdbc.queryForObject("SELECT MIN(`date`) FROM daily_train_ticket", LocalDate.class).plusDays(1);

            // 站票数据已在隔离库准备好；真实全量加载单列，随后复核始终走数据库。
            long[] load = new long[4];
            var index = new TimetableIndexService(repo, null) {
                JourneyModel.Snapshot current;
                @Override public JourneyModel.Snapshot snapshot() { return current; }
            };
            for (int i = 0; i < load.length; i++) {
                long start = System.nanoTime();
                index.current = repo.load(i);
                load[i] = System.nanoTime() - start;
                assertEquals(440895, index.current.tickets.size());
                assertEquals(64200, index.current.connections.get(JourneyModel.TrainCategory.ALL).length);
                System.out.println("LOAD " + i + " " + load[i]);
            }
            // 只在显式基准里估算快照存活时的 JVM 堆占用。GC 和摘要校验不计入加载及请求。
            System.gc();
            var runtime = Runtime.getRuntime();
            System.out.println("HEAP " + (runtime.totalMemory() - runtime.freeMemory()));
            var digestAll = MessageDigest.getInstance("SHA-256");
            for (var id : new TreeSet<>(index.current.tickets.keySet())) {
                var ticket = index.current.tickets.get(id);
                digestAll.update(ticket.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            }
            System.out.println("TICKETS " + HexFormat.of().formatHex(digestAll.digest()));
            var mvc = MockMvcBuilders.standaloneSetup(new JourneyController(
                    new JourneyQueryService(index, new CsaJourneyPlanner(20), repo, 3))).build();
            for (String[] route : List.of(new String[]{"广州南", "深圳北", "SEATED_ONLY"},
                    new String[]{"北京西", "长沙", "ALLOW_STANDING"},
                    new String[]{"北京南", "上海虹桥", "STANDING_ONLY"},
                    new String[]{"南京南", "上海虹桥", "SEATED_ONLY"})) {
                var samples = new long[31];
                String baseline = null;
                long first = 0;
                for (int i = -10; i < samples.length; i++) {
                    long start = System.nanoTime();
                    var response = mvc.perform(get("/journey/query").param("date", day.toString())
                            .param("start", route[0]).param("end", route[1]).param("seatPolicy", route[2]))
                            .andReturn().getResponse();
                    long elapsed = System.nanoTime() - start;
                    if (i == -10) first = elapsed;
                    if (i >= 0) samples[i] = elapsed;
                    assertEquals(200, response.getStatus());
                    var content = (ObjectNode) json.readTree(response.getContentAsByteArray()).get("content");
                    content.remove(List.of("inventoryUpdatedAt", "elapsedMillis"));
                    assertFalse(content.get("items").isEmpty());
                    var digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                            .digest(json.writeValueAsBytes(content)));
                    if (baseline == null) baseline = digest;
                    assertEquals(baseline, digest);
                }
                Arrays.sort(samples);
                System.out.println("JOURNEY " + String.join("/", route) + " " + first + " "
                        + samples[15] + " " + samples[29] + " " + baseline);
            }
        }
    }
}
