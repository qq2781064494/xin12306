package com.wei.xin12306.business.controller.admin;

import com.wei.xin12306.common.context.LoginMemberContext;
import com.wei.xin12306.common.resp.CommonResp;
import com.wei.xin12306.common.resp.PageResp;
import com.wei.xin12306.business.req.SkTokenQueryReq;
import com.wei.xin12306.business.req.SkTokenSaveReq;
import com.wei.xin12306.business.resp.SkTokenQueryResp;
import com.wei.xin12306.business.service.SkTokenService;
import jakarta.annotation.Resource;
import jakarta.validation.Valid;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/admin/sk-token")
public class SkTokenAdminController {

    @Resource
    private SkTokenService skTokenService;

    @PostMapping("/save")
    public CommonResp<Object> save(@Valid @RequestBody SkTokenSaveReq req) {
        skTokenService.save(req);
        return new CommonResp<>();
    }

    @GetMapping("/query-list")
    public CommonResp<PageResp<SkTokenQueryResp>> queryList(@Valid SkTokenQueryReq req) {
        PageResp<SkTokenQueryResp> list = skTokenService.queryList(req);
        return new CommonResp<>(list);
    }

    @DeleteMapping("/delete/{id}")
    public CommonResp<Object> delete(@PathVariable Long id) {
        skTokenService.delete(id);
        return new CommonResp<>();
    }

}
