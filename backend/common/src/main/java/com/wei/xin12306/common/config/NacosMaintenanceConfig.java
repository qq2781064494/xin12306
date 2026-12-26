package com.wei.xin12306.common.config;

import com.alibaba.nacos.api.NacosFactory;
import java.util.HashMap;
import java.util.Map;
import java.util.Properties;
import org.springframework.util.PropertyPlaceholderHelper;
import org.yaml.snakeyaml.LoaderOptions;
import org.yaml.snakeyaml.Yaml;
import org.yaml.snakeyaml.constructor.SafeConstructor;

/** Standalone maintenance tools read the same connection as the corresponding service. */
public final class NacosMaintenanceConfig {
    private NacosMaintenanceConfig() { }

    public static Map<String, Object> load(String service) throws Exception {
        if (!java.util.Set.of("member", "business", "batch").contains(service)) {
            throw new IllegalArgumentException("Unknown database service");
        }
        Properties bootstrap = new Properties();
        for (String[] field : new String[][] {{"serverAddr", "NACOS_SERVER_ADDR"}, {"namespace", "NACOS_NAMESPACE"},
                {"username", "NACOS_USERNAME"}, {"password", "NACOS_PASSWORD"}}) {
            String value = System.getenv(field[1]);
            if (value != null) bootstrap.setProperty(field[0], value);
        }
        if (!bootstrap.containsKey("serverAddr") || !bootstrap.containsKey("namespace")) {
            throw new IllegalStateException("Nacos bootstrap is required for database maintenance");
        }
        var client = NacosFactory.createConfigService(bootstrap);
        Map<String, Object> values = new HashMap<>();
        try {
            Yaml yaml = new Yaml(new SafeConstructor(new LoaderOptions()));
            for (String[] document : new String[][] {{"SHARED", "infrastructure.yaml"},
                    {service.toUpperCase(), "runtime.yaml"}, {service.toUpperCase(), "credentials.yaml"}}) {
                String content = client.getConfig(document[1], document[0], 5000);
                if (content == null) throw new IllegalStateException("Required maintenance configuration is missing");
                Map<String, Object> mapping = yaml.load(content);
                values.putAll(mapping);
            }
            var placeholders = new PropertyPlaceholderHelper("${", "}");
            Map<String, Object> resolved = new HashMap<>();
            values.forEach((key, value) -> resolved.put(key, value instanceof String
                    ? placeholders.replacePlaceholders((String) value, name -> String.valueOf(values.get(name))) : value));
            return resolved;
        } finally { client.shutDown(); }
    }
}
