package com.wei.xin12306.business.mq;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.wei.xin12306.business.service.QueuedAdmissionBatchService;
import com.wei.xin12306.business.service.QueuedAdmissionService.Command;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.MessageExt;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
import org.apache.rocketmq.spring.core.RocketMQListener;
import org.apache.rocketmq.spring.core.RocketMQPushConsumerLifecycleListener;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

import static com.wei.xin12306.business.config.AdmissionProfile.time;

@Component
@ConditionalOnProperty(name = "orders.queue.enabled", havingValue = "true")
@RocketMQMessageListener(topic = "${orders.queue.topic:XIN_ORDER_REQUESTS}",
        consumerGroup = "${orders.queue.consumer-group:xin-queued-admission}", consumeThreadNumber = 12)
public class QueuedAdmissionConsumer implements RocketMQListener<String>, RocketMQPushConsumerLifecycleListener {
    private static final Logger LOG = LoggerFactory.getLogger(QueuedAdmissionConsumer.class);
    private final QueuedAdmissionBatchService orders;
    private final ObjectMapper mapper;
    private final int batchSize;
    private final long pullIntervalMillis;

    public QueuedAdmissionConsumer(QueuedAdmissionBatchService orders, ObjectMapper mapper,
                                   @Value("${orders.queue.batch-size:32}") int batchSize,
                                   @Value("${orders.queue.pull-interval-ms:60}") long pullIntervalMillis) {
        if (batchSize < 1 || batchSize > 32) {
            throw new IllegalArgumentException("orders.queue.batch-size must be between 1 and 32");
        }
        if (pullIntervalMillis < 0 || pullIntervalMillis > 1_000) {
            throw new IllegalArgumentException("orders.queue.pull-interval-ms must be between 0 and 1000");
        }
        this.orders = orders;
        this.mapper = mapper;
        this.batchSize = batchSize;
        this.pullIntervalMillis = pullIntervalMillis;
    }

    @Override
    public void prepareStart(DefaultMQPushConsumer consumer) {
        // Existing offsets still win. A newly deployed group must process requests published before discovery.
        consumer.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        // Keep the pull at least as large as a transaction, with a bounded number of messages.
        consumer.setPullBatchSize(32);
        consumer.setConsumeMessageBatchMaxSize(batchSize);
        // Give arrivals on each queue time to share a transaction instead of flushing mostly single-item batches.
        consumer.setPullInterval(pullIntervalMillis);
        // Spring's default adapter calls onMessage once per item. Use the native callback to keep the broker batch.
        consumer.registerMessageListener((MessageListenerConcurrently) (messages, context) ->
                time("queued.batch.delivery", messages.size(), () -> consume(messages)));
    }

    @Override
    public void onMessage(String message) {
        orders.accept(List.of(decode(message)));
    }

    private ConsumeConcurrentlyStatus consume(List<MessageExt> messages) {
        List<Command> commands = new ArrayList<>(messages.size());
        boolean malformed = false;
        for (MessageExt message : messages) {
            try {
                commands.add(decode(new String(message.getBody(), StandardCharsets.UTF_8)));
            } catch (IllegalArgumentException invalid) {
                malformed = true;
                LOG.warn("Invalid admission message {}", message.getMsgId());
            }
        }
        try {
            orders.accept(commands);
            // ACK only after every outcome commits. Valid commands are still processed when a malformed item must retry.
            return malformed ? ConsumeConcurrentlyStatus.RECONSUME_LATER : ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
        } catch (RuntimeException transientFailure) {
            LOG.warn("Retrying admission batch of {} messages", messages.size(), transientFailure);
            return ConsumeConcurrentlyStatus.RECONSUME_LATER;
        }
    }

    private Command decode(String message) {
        try {
            Command command = mapper.readValue(message, Command.class);
            if (command == null || command.order() == null || command.memberId() <= 0
                    || command.requestId() == null || !command.requestId().matches("[0-9a-f]{64}")) {
                throw new IllegalArgumentException("Invalid queued admission command");
            }
            return command;
        } catch (JsonProcessingException invalid) {
            throw new IllegalArgumentException("Invalid queued admission message", invalid);
        }
    }
}
