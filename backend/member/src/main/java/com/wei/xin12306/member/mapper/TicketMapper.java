package com.wei.xin12306.member.mapper;

import com.wei.xin12306.member.domain.Ticket;
import com.wei.xin12306.member.domain.TicketExample;
import java.util.List;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Param;

public interface TicketMapper {
    long countByExample(TicketExample example);

    int deleteByExample(TicketExample example);

    int deleteByPrimaryKey(Long id);

    // 单票、单订单和跨订单写入共用同一列序。单票沿用应用时间，跨订单由数据库记时。
    String INSERT_TICKETS = """
            INSERT INTO ticket (id,member_id,passenger_id,passenger_name,train_date,train_code,carriage_index,
                seat_row,seat_col,start_station,start_time,end_station,end_time,seat_type,
                create_time,update_time,departure_date,arrival_date) VALUES
            """;

    @Insert(INSERT_TICKETS + """
            (#{id,jdbcType=BIGINT},#{memberId,jdbcType=BIGINT},#{passengerId,jdbcType=BIGINT},
             #{passengerName,jdbcType=VARCHAR},#{trainDate,jdbcType=DATE},#{trainCode,jdbcType=VARCHAR},
             #{carriageIndex,jdbcType=INTEGER},#{seatRow,jdbcType=CHAR},#{seatCol,jdbcType=CHAR},
             #{startStation,jdbcType=VARCHAR},#{startTime,jdbcType=TIME},#{endStation,jdbcType=VARCHAR},
             #{endTime,jdbcType=TIME},#{seatType,jdbcType=CHAR},#{createTime,jdbcType=TIMESTAMP},
             #{updateTime,jdbcType=TIMESTAMP},#{departureDate,jdbcType=DATE},#{arrivalDate,jdbcType=DATE})
            """)
    int insert(Ticket record);

    @Insert("<script>" + INSERT_TICKETS + """
            <foreach collection="tickets" item="t" separator=",">
            (#{t.id},#{t.memberId},#{t.passengerId},#{t.passengerName},#{t.trainDate,jdbcType=DATE},
             #{t.trainCode},#{t.carriageIndex},#{t.seatRow},#{t.seatCol},#{t.startStation},
             #{t.startTime,jdbcType=TIME},#{t.endStation},#{t.endTime,jdbcType=TIME},#{t.seatType},
             NOW(3),NOW(3),#{t.departureDate,jdbcType=DATE},#{t.arrivalDate,jdbcType=DATE})
            </foreach></script>
            """)
    int insertMany(@Param("tickets") List<Ticket> tickets);

    int insertSelective(Ticket record);

    List<Ticket> selectByExample(TicketExample example);

    Ticket selectByPrimaryKey(Long id);

    int updateByExampleSelective(@Param("record") Ticket record, @Param("example") TicketExample example);

    int updateByExample(@Param("record") Ticket record, @Param("example") TicketExample example);

    int updateByPrimaryKeySelective(Ticket record);

    int updateByPrimaryKey(Ticket record);
}
