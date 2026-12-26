package com.wei.xin12306.batch.job;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.quartz.DisallowConcurrentExecution;
import org.quartz.Job;
import org.quartz.JobExecutionContext;
import org.quartz.JobExecutionException;
import org.springframework.beans.factory.annotation.Value;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;

/** Only enqueue registered refresh tasks; never accept scripts, paths or URLs from JobDataMap. */
@DisallowConcurrentExecution
public class KnowledgeRefreshJob implements Job {
    @Value("${KB_SERVICE_URL}")
    private String serviceUrl = "";

    @Value("${KB_SCHEDULER_CREDENTIAL_FILE:}")
    private String credentialFile = "";
    private static volatile String standaloneService;
    private static volatile String standaloneCredential;

    /** The standalone launcher installs server-owned settings before starting Quartz. */
    public static void configureStandalone(String service, String credential) {
        standaloneService = service;
        standaloneCredential = credential;
    }

    protected HttpClient client() {
        return HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1)
                .connectTimeout(Duration.ofSeconds(3)).build();
    }

    @Override
    public void execute(JobExecutionContext context) throws JobExecutionException {
        try {
            String configuredService = standaloneService == null ? serviceUrl : standaloneService;
            String configuredCredential = standaloneCredential == null ? credentialFile : standaloneCredential;
            URI base = URI.create(configuredService);
            if ((!"http".equals(base.getScheme()) && !"https".equals(base.getScheme()))
                    || base.getHost() == null || base.getUserInfo() != null
                    || base.getQuery() != null || base.getFragment() != null) {
                throw new IllegalArgumentException("Invalid configured knowledge service");
            }
            Path path = Path.of(configuredCredential);
            if (configuredCredential.isBlank() || Files.size(path) > 8192) {
                throw new IllegalArgumentException("Knowledge scheduler credential is not configured");
            }
            JsonNode credential = new ObjectMapper().readTree(Files.readString(path));
            String token = credential.path("token").asText();
            if (!token.startsWith("kb_") || token.length() > 300) {
                throw new IllegalArgumentException("Invalid scheduler credential file");
            }
            HttpRequest request = HttpRequest.newBuilder(base.resolve("/kb-api/auth/tasks/refresh-due"))
                    // Uvicorn's HTTP/1 listener does not support Java's default cleartext h2c upgrade.
                    .version(HttpClient.Version.HTTP_1_1)
                    .timeout(Duration.ofSeconds(15))
                    .header("Authorization", "Bearer " + token)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString("{}"))
                    .build();
            HttpResponse<String> response = client().send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() != 200) {
                throw new JobExecutionException("Knowledge refresh returned HTTP " + response.statusCode());
            }
        } catch (JobExecutionException failure) {
            throw failure;
        } catch (Exception error) {
            if (error instanceof InterruptedException) Thread.currentThread().interrupt();
            // No request headers, credential contents or remote response bodies enter Quartz logs.
            throw new JobExecutionException("Knowledge refresh failed: " + error.getClass().getSimpleName());
        }
    }
}
