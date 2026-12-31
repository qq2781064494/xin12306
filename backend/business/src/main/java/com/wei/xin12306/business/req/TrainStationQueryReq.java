package com.wei.xin12306.business.req;

import lombok.Getter;
import lombok.Setter;
import com.wei.xin12306.common.req.PageReq;

@Getter
@Setter
public class TrainStationQueryReq extends PageReq {

    private String trainCode;

    @Override
    public String toString() {
        return "TrainStationQueryReq{" +
                "trainCode='" + trainCode + '\'' +
                "} " + super.toString();
    }
}
