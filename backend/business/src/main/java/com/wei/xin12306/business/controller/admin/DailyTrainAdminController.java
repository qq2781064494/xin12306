package com.wei.xin12306.business.controller.admin;

import com.wei.xin12306.business.req.DailyTrainQueryReq;
import com.wei.xin12306.business.req.DailyTrainSaveReq;
import com.wei.xin12306.business.resp.DailyTrainQueryResp;
import com.wei.xin12306.business.service.DailyTrainService;
import com.wei.xin12306.business.service.TimetableBatchService;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;

import java.util.Date;

@RestController
@RequestMapping("/admin/daily-train")
public class DailyTrainAdminController {

    @Resource
    private DailyTrainService dailyTrainService;

    @Resource
    private TimetableBatchService timetableBatchService;

    /** 日批状态和历史直接供免登录的本地管理端查看。 */
    @GetMapping("/batch/status")
    public CommonResp<TimetableBatchService.BatchStatus> batchStatus() {
        return new CommonResp<>(timetableBatchService.status());
    }

    @PostMapping("/batch/run")
    public CommonResp<TimetableBatchService.BatchStatus> runBatch() {
        return new CommonResp<>(timetableBatchService.start(TimetableBatchService.Trigger.MANUAL));
    }

    @PostMapping("/save")
    public CommonResp<Object> save(@Valid @RequestBody DailyTrainSaveReq req) {
        dailyTrainService.save(req);
        return new CommonResp<>();
    }

    @GetMapping("/query-list")
    public CommonResp<PageResp<DailyTrainQueryResp>> queryList(@Valid DailyTrainQueryReq req) {
        PageResp<DailyTrainQueryResp> list = dailyTrainService.queryList(req);
        return new CommonResp<>(list);
    }

    @DeleteMapping("/delete/{id}")
    public CommonResp<Object> delete(@PathVariable Long id) {
        dailyTrainService.delete(id);
        return new CommonResp<>();
    }

    @GetMapping("/gen-daily/{date}")
    public CommonResp<Object> genDaily(@PathVariable @DateTimeFormat(pattern = "yyyy-MM-dd") Date date) {
        dailyTrainService.genDaily(date);
        return new CommonResp<>();
    }

}
