package com.wei.xin12306.business.service;

import com.wei.xin12306.business.enums.RedisKeyPreEnum;
import com.wei.xin12306.business.req.ConfirmOrderDoReq;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import java.util.List;

/** 普通、单笔队列和批量受理共用的事务内关联；不为旧页面流量增加数据库访问。 */
@Service
public class BookingReceipt {
    private final BookingLedger ledger;
    private final RailAvailabilityService availability;

    BookingReceipt(BookingLedger ledger, RailAvailabilityService availability) {
        this.ledger = ledger;
        this.availability = availability;
    }

    BookingLedger.Body quote(BookingIntentService.Prepare req) {
        var demand = new RailAvailabilityService.Demand(req.ticketId(), req.seatType(), req.passengerIds().size());
        var check = new RailAvailabilityService.Check(List.of(new RailAvailabilityService.Combination(List.of(demand))));
        var result = availability.check(check).get(0);
        if (!"FEASIBLE_AT_CHECK".equals(result.status()) || result.facts().size() != 1) {
            throw new IllegalArgumentException("报价不可用，请重新查票");
        }
        var fact = result.facts().get(0);
        if (!req.ticketId().equals(fact.ticketId()) || !req.runDate().equals(fact.runDate())
                || !req.trainCode().equals(fact.trainCode()) || !req.start().equals(fact.start())
                || !req.end().equals(fact.end()) || !req.seatType().equals(fact.seatType())
                || req.unitPriceCents() != fact.unitPriceCents()) {
            throw new IllegalArgumentException("报价与原选项不一致");
        }
        return new BookingLedger.Body(req, fact.departureDateTime(), fact.arrivalDateTime());
    }

    boolean matches(long member, String operation) {
        // 排队期间运行图和票价可能变化。消费事务内重新读取，数据库暂不可用时抛出并由原机制重试。
        var prepared = ledger.load(member, operation).body();
        try {
            return prepared.equals(quote(prepared.purchase()));
        } catch (IllegalArgumentException changed) {
            return false;
        }
    }

    static void requireHandoff(ConfirmOrderDoReq req, String operationId) {
        if (operationId == null || !req.getImageCodeToken().startsWith(RedisKeyPreEnum.BOOKING_HANDOFF.getCode())) {
            throw new IllegalArgumentException("受理凭据无效");
        }
    }

    static void link(JdbcTemplate jdbc, String operationId, long member, String request, ConfirmOrderDoReq order,
                     String mode, Long orderId) {
        if (operationId == null) { return; }
        int changed = jdbc.update("""
                UPDATE booking_operation SET state=?,order_id=?,revision=revision+1,updated_at=NOW(3)
                WHERE member_id=? AND operation_id=? AND kind='PURCHASE' AND mode=?
                AND request_id=? AND request_hash=? AND state IN ('SUBMITTING','QUEUED')
                """, orderId == null ? "REJECTED" : "ACCEPTED", orderId, member, operationId, mode,
                request, BeforeConfirmOrderService.requestHash(order));
        if (changed != 1) {
            throw new IllegalStateException("受理请求与原购票操作不一致");
        }
    }
}
