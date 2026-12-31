package com.wei.xin12306.common.resp;

import lombok.Getter;
import lombok.Setter;

@Getter
@Setter
public class MemberLoginResp {
    private Long id;

    private String mobile;

    private String token;

    // token 仅供登录响应读取，日志延续原有的字段白名单。
    @Override
    public String toString() {
        final StringBuffer sb = new StringBuffer("MemberLoginResp{");
        sb.append("id=").append(id);
        sb.append(", mobile='").append(mobile).append('\'');
        sb.append('}');
        return sb.toString();
    }
}
