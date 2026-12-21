package com.wei.xin12306.common.req;

import java.util.List;

/** Internal ownership check uses persisted passenger records. */
public record PassengerOwnershipReq(Long memberId, List<Long> passengerIds) { }
