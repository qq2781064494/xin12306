package com.wei.xin12306.business.service;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import jakarta.annotation.Resource;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.apache.rocketmq.client.producer.SendStatus;
import cn.hutool.core.date.DateUtil;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

/** Persistent acceptance events plus a scan close lost wakeup and process-crash windows. */
@Service
public class OrderRecoveryService {
    private static final Logger LOG = LoggerFactory.getLogger(OrderRecoveryService.class);
    @Resource private JdbcTemplate jdbc;
    @Resource private RocketMQTemplate mq;
    @Resource private SeatWorkDispatcher seatWorkDispatcher;
    @org.springframework.beans.factory.annotation.Value("${orders.topic:CONFIRM_ORDER}")
    private String topic;

    @Scheduled(fixedDelayString = "${orders.recovery-delay-ms:3000}")
    public void recover() {
        Map<String, List<Map<String, Object>>> trains = new LinkedHashMap<>();
        // Cover three seconds of arrivals at 1,000 orders/s with room for scheduler delay.
        // Only a broker ACK allows marking those rows sent, even if the periodic seat scan ran first.
        for (var event : jdbc.queryForList("SELECT order_id,payload FROM order_acceptance WHERE sent_at IS NULL ORDER BY order_id LIMIT 4000")) {
            ConfirmOrderMQDto command = JSON.parseObject(event.get("payload").toString(), ConfirmOrderMQDto.class);
            String key = DateUtil.formatDate(command.getDate()) + ":" + command.getTrainCode();
            trains.computeIfAbsent(key, unused -> new ArrayList<>()).add(event);
        }
        for (var events : trains.values()) {
            try {
                // A train wakeup tells the worker to read committed INIT work, so one ACK covers this group.
                var sent = mq.syncSend(topic, events.get(0).get("payload").toString(), 3000);
                if (sent.getSendStatus() != SendStatus.SEND_OK) { continue; }
                String placeholders = String.join(",", java.util.Collections.nCopies(events.size(), "?"));
                jdbc.update("UPDATE order_acceptance SET sent_at=NOW(3) WHERE sent_at IS NULL AND order_id IN (" + placeholders + ")",
                        events.stream().map(event -> event.get("order_id")).toArray());
            } catch (Exception e) {
                LOG.warn("Train wakeup remains pending for order {}", events.get(0).get("order_id"), e);
            }
        }
    }

    @Scheduled(fixedDelayString = "${orders.recovery-scan-ms:250}")
    public void scanRunnableOrders() {
        // Group on the covering index before checking retries. A hot train normally needs just one retry lookup.
        // When its first order is delayed, seek the first runnable order on that train and keep the global ready order.
        var trains = time("seat.recovery.scan", () -> jdbc.queryForList("""
                SELECT heads.date,heads.train_code,
                    CASE WHEN retry.next_attempt > NOW(3) THEN (
                        SELECT o.id FROM confirm_order o FORCE INDEX (order_runnable)
                        WHERE o.status='I' AND o.date=heads.date AND o.train_code=heads.train_code
                          AND NOT EXISTS (
                              SELECT 1 FROM order_retry r WHERE r.order_id=o.id AND r.next_attempt>NOW(3)
                          )
                        ORDER BY o.id LIMIT 1
                    ) ELSE heads.first_id END AS ready_id
                FROM (
                    SELECT date,train_code,MIN(id) AS first_id
                    FROM confirm_order FORCE INDEX (order_runnable)
                    WHERE status='I' GROUP BY status,date,train_code
                ) heads LEFT JOIN order_retry retry ON retry.order_id=heads.first_id
                HAVING ready_id IS NOT NULL
                ORDER BY ready_id LIMIT 50
                """));
        for (var pending : trains) {
            ConfirmOrderMQDto dto = new ConfirmOrderMQDto();
            dto.setDate((java.util.Date) pending.get("date"));
            dto.setTrainCode(pending.get("train_code").toString());
            seatWorkDispatcher.wake(dto);
        }
    }
}
