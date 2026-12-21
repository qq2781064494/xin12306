package com.wei.xin12306.business.mq;

import com.alibaba.fastjson.JSON;
import com.wei.xin12306.business.dto.ConfirmOrderMQDto;
import com.wei.xin12306.business.service.SeatWorkDispatcher;
import jakarta.annotation.Resource;
import org.apache.rocketmq.common.message.MessageExt;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
import org.apache.rocketmq.spring.core.RocketMQListener;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.stereotype.Service;

/** RocketMQ 订单消费者：接收排队消息后执行真正的锁库存和出票流程。 */
@Service
@RocketMQMessageListener(
        consumerGroup = "${orders.consumer-group:xin12306-business-confirm-order-consumer}",
        topic = "${orders.topic:CONFIRM_ORDER}")
public class ConfirmOrderConsumer implements RocketMQListener<MessageExt> {
    private static final Logger LOG = LoggerFactory.getLogger(ConfirmOrderConsumer.class);

    @Resource
    private SeatWorkDispatcher seatWorkDispatcher;

    @Override
    public void onMessage(MessageExt messageExt) {
        String body = new String(messageExt.getBody());
        ConfirmOrderMQDto dto = JSON.parseObject(body, ConfirmOrderMQDto.class);
        try {
            MDC.put("LOG_ID", dto.getLogId());
            LOG.info("RocketMQ 收到确认订单消息：{}", body);
            // This topic carries wakeups for committed INIT orders; the database scan backs up each wakeup.
            seatWorkDispatcher.wake(dto);
        } finally {
            MDC.remove("LOG_ID");
        }
    }
}
