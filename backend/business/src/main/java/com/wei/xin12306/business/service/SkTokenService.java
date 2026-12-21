package com.wei.xin12306.business.service;

import cn.hutool.core.bean.BeanUtil;
import cn.hutool.core.date.DateTime;
import cn.hutool.core.date.DateUtil;
import cn.hutool.core.util.ObjectUtil;
import com.alibaba.fastjson.JSON;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
import com.wei.xin12306.business.domain.SkToken;
import com.wei.xin12306.business.domain.SkTokenExample;
import com.wei.xin12306.business.mapper.SkTokenMapper;
import com.wei.xin12306.business.mapper.cust.SkTokenMapperCust;
import com.wei.xin12306.business.req.SkTokenQueryReq;
import com.wei.xin12306.business.req.SkTokenSaveReq;
import com.wei.xin12306.business.resp.SkTokenQueryResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.common.util.SnowUtil;
import jakarta.annotation.Resource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.time.LocalDate;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

@Service
public class SkTokenService {

    private static final Logger LOG = LoggerFactory.getLogger(SkTokenService.class);
    private static final int SHARD_COUNT = 32;

    @Resource
    private SkTokenMapper skTokenMapper;

    @Resource
    private DailyTrainSeatService dailyTrainSeatService;

    @Resource
    private DailyTrainStationService dailyTrainStationService;

    @Resource
    private SkTokenMapperCust skTokenMapperCust;

    @Resource private JdbcTemplate jdbc;

    /**
     * 初始化
     */
    @Transactional(propagation = Propagation.MANDATORY)
    public void genDaily(Date date, String trainCode) {
        LOG.info("删除日期【{}】车次【{}】的令牌记录", DateUtil.formatDate(date), trainCode);
        SkTokenExample skTokenExample = new SkTokenExample();
        skTokenExample.createCriteria().andDateEqualTo(date).andTrainCodeEqualTo(trainCode);
        skTokenMapper.deleteByExample(skTokenExample);

        DateTime now = DateTime.now();
        SkToken skToken = new SkToken();
        skToken.setDate(date);
        skToken.setTrainCode(trainCode);
        skToken.setId(SnowUtil.getSnowflakeNextId());
        skToken.setCreateTime(now);
        skToken.setUpdateTime(now);

        int seatCount = dailyTrainSeatService.countSeat(date, trainCode);
        LOG.info("车次【{}】座位数：{}", trainCode, seatCount);

        long stationCount = dailyTrainStationService.countByTrainCode(date, trainCode);
        LOG.info("车次【{}】到站数：{}", trainCode, stationCount);

        // 3/4需要根据实际卖票比例来定，一趟火车最多可以卖（seatCount * stationCount）张火车票
        int count = Math.toIntExact(seatCount * stationCount);
        LOG.info("车次【{}】初始生成令牌数：{}", trainCode, count);
        // The parent is metadata for sharded trains. A zero balance prevents legacy debits.
        skToken.setCount(0);

        skTokenMapper.insert(skToken);
        replaceShards(date, trainCode, count);
    }

    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void save(SkTokenSaveReq req) {
        if (req.getCount() < 0) { throw new IllegalArgumentException("Invalid admission budget"); }
        DateTime now = DateTime.now();
        SkToken skToken = BeanUtil.copyProperties(req, SkToken.class);
        if (ObjectUtil.isNull(skToken.getId())) {
            skToken.setId(SnowUtil.getSnowflakeNextId());
            skToken.setCreateTime(now);
            skToken.setUpdateTime(now);
            skToken.setCount(0);
            skTokenMapper.insert(skToken);
            replaceShards(req.getDate(), req.getTrainCode(), req.getCount());
        } else {
            SkToken current = skTokenMapper.selectByPrimaryKey(req.getId());
            if (current == null || !current.getDate().equals(req.getDate()) || !current.getTrainCode().equals(req.getTrainCode())) {
                throw new IllegalArgumentException("Admission budget date and train cannot be reassigned");
            }
            if (!lockForMaintenance(req.getDate(), req.getTrainCode()).isEmpty()) {
                skToken.setCount(0);
                replaceShards(req.getDate(), req.getTrainCode(), req.getCount());
            }
            skToken.setUpdateTime(now);
            skTokenMapper.updateByPrimaryKey(skToken);
        }
    }

    public PageResp<SkTokenQueryResp> queryList(SkTokenQueryReq req) {
        SkTokenExample skTokenExample = new SkTokenExample();
        skTokenExample.setOrderByClause("id desc");
        SkTokenExample.Criteria criteria = skTokenExample.createCriteria();

        LOG.info("查询页码：{}", req.getPage());
        LOG.info("每页条数：{}", req.getSize());
        PageHelper.startPage(req.getPage(), req.getSize());
        List<SkToken> skTokenList = skTokenMapper.selectByExample(skTokenExample);

        PageInfo<SkToken> pageInfo = new PageInfo<>(skTokenList);
        LOG.info("总行数：{}", pageInfo.getTotal());
        LOG.info("总页数：{}", pageInfo.getPages());

        // Compute the balance for the admin view without rewriting a shared total on every debit.
        for (SkToken token : skTokenList) {
            Integer remaining = jdbc.queryForObject("SELECT SUM(remaining) FROM sk_token_shard WHERE date=? AND train_code=?",
                    Integer.class, token.getDate(), token.getTrainCode());
            if (remaining != null) { token.setCount(remaining); }
        }
        List<SkTokenQueryResp> list = BeanUtil.copyToList(skTokenList, SkTokenQueryResp.class);

        PageResp<SkTokenQueryResp> pageResp = new PageResp<>();
        pageResp.setTotal(pageInfo.getTotal());
        pageResp.setList(list);
        return pageResp;
    }

    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void delete(Long id) {
        SkToken token = skTokenMapper.selectByPrimaryKey(id);
        if (token == null) { return; }
        lockForMaintenance(token.getDate(), token.getTrainCode());
        jdbc.update("DELETE FROM sk_token_shard WHERE date=? AND train_code=?", token.getDate(), token.getTrainCode());
        skTokenMapper.deleteByPrimaryKey(id);
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public void guardRegeneration(Date date, String trainCode) {
        lockForMaintenance(date, trainCode);
    }

    private List<Shard> lockForMaintenance(Date date, String trainCode) {
        jdbc.queryForList("SELECT id FROM sk_token WHERE date=? AND train_code=? FOR UPDATE", Long.class, date, trainCode);
        List<Shard> shards = lockShards(date, trainCode);
        Integer hasOrders = jdbc.queryForObject("SELECT EXISTS (SELECT 1 FROM confirm_order WHERE date=? AND train_code=?)",
                Integer.class, date, trainCode);
        if (Integer.valueOf(1).equals(hasOrders)) {
            throw new IllegalArgumentException("Cannot replace an admission budget after orders exist");
        }
        return shards;
    }

    private void replaceShards(Date date, String trainCode, int quota) {
        jdbc.update("DELETE FROM sk_token_shard WHERE date=? AND train_code=?", date, trainCode);
        List<Object[]> rows = new ArrayList<>(SHARD_COUNT);
        for (int shard = 0; shard < SHARD_COUNT; shard++) {
            int remaining = quota / SHARD_COUNT + (shard < quota % SHARD_COUNT ? 1 : 0);
            rows.add(new Object[]{date, trainCode, shard, remaining});
        }
        jdbc.batchUpdate("INSERT INTO sk_token_shard(date,train_code,shard_no,remaining) VALUES(?,?,?,?)", rows);
    }

    /** Returns allocation JSON, or null to retry with a fresh transaction and try the other shards. */
    @Transactional(propagation = Propagation.MANDATORY)
    public String reservePreferred(Date date, String trainCode, String requestKey, int quantity) {
        if (quantity <= 0 || quantity > 5) { throw new IllegalArgumentException("Invalid ticket quantity"); }
        // Reuse a byte of the existing request hash so the route does not depend on the member ID layout.
        int preferred = preferredShard(requestKey);
        // At healthy capacity each request updates one primary-key row.
        if (debit(date, trainCode, preferred, quantity) == 1) {
            return allocation(preferred, quantity);
        }
        return null;
    }

    static int preferredShard(String requestKey) {
        return Integer.parseInt(requestKey, 0, 2, 16) % SHARD_COUNT;
    }

    static String allocation(int shard, int quantity) {
        return JSON.toJSONString(Map.of(Integer.toString(shard), quantity));
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public boolean reservePreferredBatch(LocalDate date, String trainCode, Map<Integer, Integer> quantities) {
        // One indexed statement per train, updating in the same shard order as refunds.
        // A mismatch rolls back all updated shards so depleted individual orders can borrow safely.
        StringBuilder expression = new StringBuilder("CASE shard_no");
        List<Object> args = new ArrayList<>();
        for (var entry : quantities.entrySet()) {
            expression.append(" WHEN ? THEN ?");
            args.add(entry.getKey());
            args.add(entry.getValue());
        }
        expression.append(" ELSE 0 END");
        args.add(java.sql.Date.valueOf(date));
        args.add(trainCode);
        args.addAll(quantities.keySet());
        for (var entry : quantities.entrySet()) {
            args.add(entry.getKey());
            args.add(entry.getValue());
        }
        String shards = String.join(",", java.util.Collections.nCopies(quantities.size(), "?"));
        return jdbc.update("UPDATE sk_token_shard SET remaining=remaining-(" + expression + ") "
                        + "WHERE date=? AND train_code=? AND shard_no IN (" + shards + ") "
                        + "AND remaining>=(" + expression + ") ORDER BY shard_no",
                args.toArray()) == quantities.size();
    }

    /** Runs only after the first attempt released its locks. Legacy trains retain their original budget. */
    @Transactional(propagation = Propagation.MANDATORY)
    public String reserveFromAvailableShards(Date date, String trainCode, int quantity) {
        // Skip range locks when a committed snapshot already shows insufficient quota.
        Long remaining = jdbc.queryForObject("SELECT SUM(remaining) FROM sk_token_shard WHERE date=? AND train_code=?",
                Long.class, date, trainCode);
        if (remaining == null) {
            return skTokenMapperCust.decrease(date, trainCode, quantity) == 1 ? "{}" : null;
        }
        if (remaining < quantity) { return null; }
        // Recheck after acquiring current locks in the same order as refunds.
        List<Shard> shards = lockShards(date, trainCode);
        if (shards.stream().mapToLong(Shard::remaining).sum() < quantity) { return null; }
        Map<String, Integer> allocation = new LinkedHashMap<>();
        int needed = quantity;
        for (Shard shard : shards) {
            int used = Math.min(needed, shard.remaining());
            if (used == 0) { continue; }
            if (debit(date, trainCode, shard.number(), used) != 1) {
                throw new IllegalStateException("Locked admission shard changed during allocation");
            }
            allocation.put(Integer.toString(shard.number()), used);
            needed -= used;
            if (needed == 0) { break; }
        }
        return JSON.toJSONString(allocation);
    }

    private int debit(Date date, String trainCode, int shard, int quantity) {
        return jdbc.update("UPDATE sk_token_shard SET remaining=remaining-? WHERE date=? AND train_code=? AND shard_no=? AND remaining>=?",
                quantity, date, trainCode, shard, quantity);
    }

    private List<Shard> lockShards(Date date, String trainCode) {
        return jdbc.query("SELECT shard_no,remaining FROM sk_token_shard WHERE date=? AND train_code=? ORDER BY shard_no FOR UPDATE",
                (rs, row) -> new Shard(rs.getInt("shard_no"), rs.getInt("remaining")), date, trainCode);
    }

    /** The caller owns the one-time order state transition in this same transaction. */
    @Transactional(propagation = Propagation.MANDATORY)
    public void refund(long orderId) {
        var order = jdbc.queryForMap("SELECT date,train_code,admission_shares,JSON_LENGTH(tickets) AS quantity FROM confirm_order WHERE id=?", orderId);
        Object date = order.get("date");
        Object trainCode = order.get("train_code");
        Object shares = order.get("admission_shares");
        if (shares == null || "{}".equals(shares.toString())) {
            if (jdbc.update("UPDATE sk_token SET count=count+? WHERE date=? AND train_code=?", order.get("quantity"), date, trainCode) != 1) {
                throw new IllegalStateException("Missing legacy admission budget");
            }
            return;
        }
        Map<Integer, Integer> allocation = new TreeMap<>();
        JSON.parseObject(shares.toString()).forEach((key, value) -> allocation.put(Integer.parseInt(key), ((Number) value).intValue()));
        // Restore the exact recorded quantities, acquiring multiple locks in ascending shard order.
        for (var share : allocation.entrySet()) {
            if (jdbc.update("UPDATE sk_token_shard SET remaining=remaining+? WHERE date=? AND train_code=? AND shard_no=?",
                    share.getValue(), date, trainCode, share.getKey()) != 1) {
                throw new IllegalStateException("Missing admission shard for refund");
            }
        }
    }

    private record Shard(int number, int remaining) { }
}
