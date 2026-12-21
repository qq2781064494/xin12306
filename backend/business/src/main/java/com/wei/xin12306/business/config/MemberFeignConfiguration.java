package com.wei.xin12306.business.config;

import feign.RequestInterceptor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;

/** Keep the service credential in external configuration and attach it only to member calls. */
public class MemberFeignConfiguration {
    @Bean
    public RequestInterceptor memberCredential(@Value("${internal.service-key:}") String key) {
        return template -> template.header("X-Service-Key", key);
    }
}
