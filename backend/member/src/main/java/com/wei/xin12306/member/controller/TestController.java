package com.wei.xin12306.member.controller;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * @author wjx
 * @ClassName TestController
 * @description:
 * @date 2024-05-08 15:31
 * @version: 1.0
 */
@RestController
@RequestMapping("test")
public class TestController {

    @GetMapping("hello")
    public String hello(){
        System.out.println("llll");
        return "hello";
    }

    // 调试入口仅保留连通性探测，不能提供跨会员批量删除等业务写操作。


}
