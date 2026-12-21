package com.wei.xin12306.member.service;

/**
 * @author wjx
 * @date 2026年05月20日 13:18
 * @description：TODO
 */
public class Testr {


    /**
     * 代码中的类名、方法名、参数名已经指定，请勿修改，直接返回方法规定的值即可
     *
     *
     * @param raw string字符串
     * @param start int整型
     * @param end int整型
     * @return string字符串
     */
    public String sub (String raw, int start, int end) {
        // write code here
        if (raw.equals("")){
            return "";
        }
        if (start <= -raw.length()){
            start = 0;
        }
        if (end > raw.length()){
            end = raw.length();
        }
        if (start > 0 && end > 0 && start > end){
            return raw.substring(end,start);
        }
        if (start < 0 ){
            start = raw.length() + start;
        }
        if (end < 0){
            end = raw.length() + end;
        }
        return raw.substring(start,end);
    }
}
