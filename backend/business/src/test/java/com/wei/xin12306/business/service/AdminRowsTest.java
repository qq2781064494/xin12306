package com.wei.xin12306.business.service;

import com.wei.xin12306.business.mapper.TrainStationMapper;
import com.wei.xin12306.business.req.TrainStationSaveReq;
import com.wei.xin12306.common.exception.BusinessException;
import org.junit.jupiter.api.Test;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;

import static com.wei.xin12306.common.exception.BusinessExceptionEnum.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.util.ReflectionTestUtils.setField;

class AdminRowsTest {
    @Test void stationConflictsStayScopedToOneTrainAndUpdatesKeepTheKey() throws Exception {
        var db = new SingleConnectionDataSource("jdbc:h2:mem:;MODE=MySQL", "sa", "", true);
        try {
            var jdbc = new JdbcTemplate(db);
            jdbc.execute("CREATE TABLE train_station(id BIGINT PRIMARY KEY,train_code VARCHAR,`index` INT,name VARCHAR,"
                    + "name_pinyin VARCHAR,in_time TIME,out_time TIME,stop_time TIME,km DECIMAL,create_time TIMESTAMP,"
                    + "update_time TIMESTAMP,arrival_day_offset INT,departure_day_offset INT)");
            var factory = new SqlSessionFactoryBean();
            factory.setDataSource(db);
            factory.setMapperLocations(new ClassPathResource("mapper/TrainStationMapper.xml"));
            var service = new TrainStationService();
            setField(service, "trainStationMapper", new SqlSessionTemplate(factory.getObject()).getMapper(TrainStationMapper.class));
            var req = new TrainStationSaveReq();
            req.setName("甲站");
            req.setIndex(1);
            req.setTrainCode("G1");
            service.save(req);
            var first = service.selectByTrainCode("G1").get(0);
            assertNotNull(first.getId());
            assertNotNull(first.getCreateTime());
            assertEquals(first.getCreateTime(), first.getUpdateTime());

            // 同一行同时命中两个唯一键时，原接口优先报告站序错误。
            assertEquals(BUSINESS_TRAIN_STATION_INDEX_UNIQUE_ERROR,
                    assertThrows(BusinessException.class, () -> service.save(req)).getE());
            req.setIndex(2);
            assertEquals(BUSINESS_TRAIN_STATION_NAME_UNIQUE_ERROR,
                    assertThrows(BusinessException.class, () -> service.save(req)).getE());
            req.setTrainCode("G2");
            req.setIndex(1);
            service.save(req);
            req.setTrainCode("G1");
            req.setId(first.getId());
            req.setCreateTime(first.getCreateTime());
            req.setName("乙站");
            req.setDepartureDayOffset(1);
            service.save(req);
            var updated = service.selectByTrainCode("G1").get(0);
            assertEquals(first.getId(), updated.getId());
            assertEquals(first.getCreateTime(), updated.getCreateTime());
            assertEquals("乙站", updated.getName());
            assertEquals(1, updated.getDepartureDayOffset());
            assertEquals("甲站", service.selectByTrainCode("G2").get(0).getName());
            assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM train_station", Integer.class));
        } finally {
            db.destroy();
        }
    }
}
