package com.wei.xin12306.member.controller;

import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/** 控制器回归不启动 Nacos、数据库或真实会员服务。 */
class TestControllerTest {

    @Test
    void helloRemainsAvailable() throws Exception {
        MockMvcBuilders.standaloneSetup(new TestController()).build().perform(get("/test/hello"))
                .andExpect(status().isOk()).andExpect(content().string("hello"));
    }

    @Test
    void bulkDeletionIsNotExposedThroughADiagnosticEndpoint() throws Exception {
        MockMvcBuilders.standaloneSetup(new TestController()).build().perform(post("/test/test"))
                .andExpect(status().isNotFound());
    }
}
