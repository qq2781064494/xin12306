package com.wei.xin12306.common.exception;

/**
 * @author wjx
 * @date 2025年05月21日 19:58
 * @description：TODO
 */
public class BusinessException extends RuntimeException{
    private BusinessExceptionEnum businessExceptionEnum;

    public BusinessException(BusinessExceptionEnum businessExceptionEnum) {
        this.businessExceptionEnum = businessExceptionEnum;
    }

    public BusinessExceptionEnum getBusinessExceptionEnum() {
        return businessExceptionEnum;
    }

    /**
     * 保留参考项目使用的 getE() 访问方式，避免迁移业务代码时改变异常语义。
     */
    public BusinessExceptionEnum getE() {
        return businessExceptionEnum;
    }

    public void setBusinessExceptionEnum(BusinessExceptionEnum businessExceptionEnum) {
        this.businessExceptionEnum = businessExceptionEnum;
    }

    @Override
    public synchronized Throwable fillInStackTrace() {
        return this;
    }
}
