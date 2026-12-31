package com.wei.xin12306.member.service;

import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.Locale;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** 显式运行；计时包含事务代理和提交，不包含 H2 初始化、造请求或结果核对。 */
class TicketIssuanceBenchmark {
    @Test
    void timeLocalTransactions() throws Exception {
        var env = new TicketIssuanceTest();
        try {
            env.prepare();
            int orders = 0, tickets = 0;
            // 四轮预热以覆盖 JIT，再取三轮；重放只重复已提交的同一请求。
            for (int round = -3; round <= 3; round++) {
                for (int size : new int[]{1, 2, 5, 0}) {
                    var replay = TicketIssuanceTest.request(1, 1);
                    long[] times = new long[400];
                    for (int i = 0; i < times.length; i++) {
                        var request = size == 0 ? replay : TicketIssuanceTest.request(++orders, size);
                        long start = System.nanoTime();
                        env.service.saveBatch(request);
                        times[i] = System.nanoTime() - start;
                        tickets += size;
                    }
                    Arrays.sort(times);
                    if (round > 0) System.out.printf(Locale.ROOT, "ISSUE round=%d size=%d p50=%.3f us p95=%.3f us%n",
                            round, size, times[199] / 1e3, times[379] / 1e3);
                    assertEquals(orders, env.jdbc.queryForObject("SELECT COUNT(*) FROM ticket_receipt", Integer.class));
                    assertEquals(tickets, env.jdbc.queryForObject("SELECT COUNT(*) FROM ticket", Integer.class));
                }
            }
            // 统计仅在计时结束后开启，不把统计查询自身计入事务 SQL 数。
            for (int size : new int[]{1, 2, 5, 0}) {
                env.jdbc.execute("SET QUERY_STATISTICS TRUE");
                env.service.saveBatch(size == 0 ? TicketIssuanceTest.request(1, 1) : TicketIssuanceTest.request(++orders, size));
                int count = env.jdbc.queryForObject("""
                        SELECT SUM(execution_count) FROM information_schema.query_statistics
                        WHERE LOWER(sql_statement) LIKE ? OR LOWER(sql_statement) LIKE ?
                        """, Integer.class, "insert%into ticket%", "select%from ticket_receipt%");
                System.out.printf("ISSUE size=%d statements=%d%n", size, count);
                env.jdbc.execute("SET QUERY_STATISTICS FALSE");
            }
        } finally {
            env.close();
        }
    }
}
