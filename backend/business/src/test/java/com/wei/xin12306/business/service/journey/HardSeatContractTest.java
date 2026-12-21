package com.wei.xin12306.business.service.journey;

import com.wei.xin12306.business.req.ConfirmOrderTicketReq;
import jakarta.validation.Validation;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

/** 请求校验与新硬座编码一致，同时继续拒绝未接入物理座位出票的席别。 */
class HardSeatContractTest {
    @Test
    void hardSeatIsAcceptedButUnknownAndStandingCodesAreRejected() {
        try (var factory = Validation.buildDefaultValidatorFactory()) {
            var validator = factory.getValidator();
            var ticket = new ConfirmOrderTicketReq();
            for (String code : new String[]{"1", "2", "3", "4", "5"}) {
                ticket.setSeatTypeCode(code);
                assertTrue(validator.validateProperty(ticket, "seatTypeCode").isEmpty(), code);
            }
            for (String code : new String[]{"6", "WZ", "", "99"}) {
                ticket.setSeatTypeCode(code);
                assertFalse(validator.validateProperty(ticket, "seatTypeCode").isEmpty(), code);
            }
        }
    }
}
