package com.wei.xin12306.ticketingmcp;

/** 对外只传稳定错误类别；依赖原始响应和异常消息不进入模型结果。 */
public final class ToolFailure extends RuntimeException {
    private final String code;
    public ToolFailure(String code) { super(code); this.code = code; }
    public String code() { return code; }
}
