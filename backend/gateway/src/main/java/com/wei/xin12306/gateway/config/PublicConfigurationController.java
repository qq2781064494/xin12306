package com.wei.xin12306.gateway.config;

import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/** Explicit public projection: never expose Spring Environment or the Nacos document. */
@RestController
public class PublicConfigurationController {
    private final boolean queuedAdmission;

    public PublicConfigurationController(@Value("${orders.queue.enabled:false}") boolean queuedAdmission) {
        this.queuedAdmission = queuedAdmission;
    }

    @GetMapping("/app-config.json")
    public Map<String, Object> configuration() {
        return Map.of("apiBase", "/", "knowledgeBase", "/kb-api",
                "features", Map.of("queuedAdmission", queuedAdmission));
    }
}
