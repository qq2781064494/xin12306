package com.wei.xin12306.common.resp;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/**
 * 通用返回类型
 *
 * @author fengyue
 * @date 2024-02-04
 */
@Data
public class CommonResp<T> {

    private boolean success;
    private String code;
    private String message;

    private T content;

    public CommonResp() {
        this.success = true;
        this.code = "200";
        this.message = "成功";
    }

    public CommonResp(boolean success, String code, String message, T content) {
        this.success = success;
        this.code = code;
        this.message = message;
        this.content = content;
    }

    /**
     * 兼容业务模块使用的三参数错误响应构造方式。
     */
    public CommonResp(boolean success, String message, T content) {
        this.success = success;
        this.code = success ? "200" : "500";
        this.message = message;
        this.content = content;
    }

    /**
     * 允许业务控制器直接使用 new CommonResp<>(content) 返回查询结果。
     */
    public CommonResp(T content) {
        this();
        this.content = content;
    }

    /**
     * 通用失败
     *
     * @return
     */
    public CommonResp<T> withError() {
        return withError("900", "失败");
    }

    public CommonResp<T> withError(String code, String message) {
        this.code = code;
        this.message = message;
        this.success(false);
        return this;
    }

    public static <T> CommonResp<T> error() {
        CommonResp<T> result = new CommonResp<>();
        result.withError();
        return result;
    }
    public static <T> CommonResp<T> error(T t) {
        CommonResp<T> result = new CommonResp<>();
        result.setContent(t);
        result.withError();
        return result;
    }

    public static <T> CommonResp<T> success(T t) {
        CommonResp<T> result = new CommonResp<>();
        result.setContent(t);
        return result;
    }
}
