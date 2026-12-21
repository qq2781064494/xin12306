package com.wei.xin12306.common.controller;

import com.wei.xin12306.common.exception.BusinessException;
import com.wei.xin12306.common.resp.CommonResp;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.validation.BindException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/**
 * @author wjx
 * @date 2025年05月20日 21:38
 * @description：TODO
 *
 */
@RestControllerAdvice
public class BusinessExceptionHandler {
    private static final Logger LOG = LoggerFactory.getLogger(BusinessExceptionHandler.class);

    /***
    * @Description: 所有异常统一处理
    * @Param: [e]
    * @return: com.wei.xin12306.common.resp.CommonResp
    * @Author: wjx
    * @Date: 2025/5/20
    */
    @ExceptionHandler(value = Exception.class)
    public CommonResp<String> exceptionHandler(Exception e) {
        CommonResp<String> commonResp = new CommonResp<String>();
        LOG.error("系统异常：{}", e.getMessage(), e);
        commonResp.setSuccess(false);
        commonResp.setCode("500");
        commonResp.setMessage("系统出现异常，请联系管理员");
        return commonResp;
    }

    /***
    * @Description: 业务异常处理
    * @Param: [e]
    * @return: com.wei.xin12306.common.resp.CommonResp
    * @Author: wjx
    * @Date: 2025/5/21
    */
    @ExceptionHandler(value = BusinessException.class)
    public CommonResp businessExceptionHandler(BusinessException e) {
        CommonResp commonResp = new CommonResp();
        LOG.error("业务异常：{}", e.getBusinessExceptionEnum().getDesc());
        commonResp.setSuccess(false);
        commonResp.setCode(e.getBusinessExceptionEnum().getCode());
        commonResp.setMessage(e.getBusinessExceptionEnum().getDesc());
        return commonResp;
    }

    @ExceptionHandler(value = BindException.class)
    @org.springframework.web.bind.annotation.ResponseStatus(org.springframework.http.HttpStatus.BAD_REQUEST)
    public CommonResp bindExceptionHandler(BindException e) {
        CommonResp commonResp = new CommonResp();
        LOG.error("校验异常：{}", e.getBindingResult().getAllErrors().get(0).getDefaultMessage());
        commonResp.setSuccess(false);
        commonResp.setCode( e.getBindingResult().getAllErrors().get(0).getCodes()[0]);
        commonResp.setMessage( e.getBindingResult().getAllErrors().get(0).getDefaultMessage());
        return commonResp;
    }
}
