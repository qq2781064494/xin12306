package com.wei.xin12306.business.enums;

import java.util.ArrayList;
import java.util.EnumSet;
import java.util.List;

@lombok.Getter
@lombok.AllArgsConstructor
public enum SeatColEnum {

    YDZ_A("A", "A", "1"),
    YDZ_C("C", "C", "1"),
    YDZ_D("D", "D", "1"),
    YDZ_F("F", "F", "1"),
    EDZ_A("A", "A", "2"),
    EDZ_B("B", "B", "2"),
    EDZ_C("C", "C", "2"),
    EDZ_D("D", "D", "2"),
    EDZ_F("F", "F", "2"),
    // 本地普速车厢沿用五列布局，席别编码与硬座库存保持一致。
    YZ_A("A", "A", "5"),
    YZ_B("B", "B", "5"),
    YZ_C("C", "C", "5"),
    YZ_D("D", "D", "5"),
    YZ_F("F", "F", "5");
    @lombok.Setter private String code;
    @lombok.Setter private String desc;

    /**
     * 对应SeatTypeEnum.code
     */
    @lombok.Setter private String type;

    /**
     * 根据车箱的座位类型，筛选出所有的列，比如车箱类型是一等座，则筛选出columnList={ACDF}
     */
    public static List<SeatColEnum> getColsByType(String seatType) {
        List<SeatColEnum> colList = new ArrayList<>();
        EnumSet<SeatColEnum> seatColEnums = EnumSet.allOf(SeatColEnum.class);
        for (SeatColEnum anEnum : seatColEnums) {
            if (seatType.equals(anEnum.getType())) {
                colList.add(anEnum);
            }
        }
        return colList;
    }
}
