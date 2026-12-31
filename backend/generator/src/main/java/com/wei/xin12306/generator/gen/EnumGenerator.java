package com.wei.xin12306.generator.gen;

import cn.hutool.core.util.StrUtil;

import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.StringJoiner;

public class EnumGenerator {
    // 从 backend 运行，输出路径相对于 Maven 工作目录而非 generator 模块。
    static String path = "../frontend/admin/src/assets/js/enums.js";

    public static void main(String[] args) {
        long begin = System.currentTimeMillis();
        var objects = new StringBuffer();
        var arrays = new StringBuffer();
        try {
            // 保留运行时加载和原有字典顺序，无需在编译生成器时解析业务类型。
            for (String name : List.of("member.enums.PassengerTypeEnum", "business.enums.TrainTypeEnum",
                    "business.enums.SeatTypeEnum", "business.enums.SeatColEnum", "business.enums.ConfirmOrderStatusEnum")) {
                toJson(Class.forName("com.wei.xin12306." + name), objects, arrays);
            }
            writeJs(objects.append("\r\n").append(arrays));
        } catch (Exception e) {
            e.printStackTrace();
        }
        System.out.println("执行耗时:" + (System.currentTimeMillis() - begin) + " 毫秒");
    }

    private static void toJson(Class<?> type, StringBuffer objects, StringBuffer arrays) throws ReflectiveOperationException {
        String key = StrUtil.toUnderlineCase(type.getSimpleName()).toUpperCase().replace("_ENUM", "");
        // 只读取枚举的实例字段，每个 getter 查找一次，按照原有声明顺序输出。
        var getters = new LinkedHashMap<String, Method>();
        for (var field : type.getDeclaredFields()) {
            if (!Modifier.isPrivate(field.getModifiers()) || Modifier.isStatic(field.getModifiers())) { continue; }
            String name = field.getName();
            getters.put(name, type.getMethod("get" + StrUtil.upperFirst(name)));
        }
        var byName = new StringJoiner(",", key + "={", "};\r\n");
        var values = new StringJoiner(",", key + "_ARRAY=[", "];\r\n");
        for (Object value : type.getEnumConstants()) {
            var fields = new StringJoiner(",", "{", "}");
            for (var field : getters.entrySet()) {
                fields.add(field.getKey() + ":\"" + field.getValue().invoke(value) + "\"");
            }
            // 两种字典表示共用同一条记录，价格、编码都保留为字符串。
            String row = fields.toString();
            byName.add(((Enum<?>) value).name() + ":" + row);
            values.add(row);
        }
        objects.append(byName);
        arrays.append(values);
    }

    public static void writeJs(StringBuffer data) {
        try {
            Files.writeString(Path.of(path), data);
            System.out.println(path);
        } catch (Exception e) {
            e.printStackTrace();
        }
    }
}
