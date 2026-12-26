package com.wei.xin12306.batch.job;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.ArgumentCaptor;
import org.quartz.JobExecutionException;
import org.springframework.test.util.ReflectionTestUtils;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

class KnowledgeRefreshJobTest {
    @TempDir Path folder;

    @SuppressWarnings("unchecked")
    @Test
    void sendsOnlyTheRegisteredRefreshEndpointWithoutLoggingCredentials() throws Exception {
        HttpClient client = mock(HttpClient.class);
        HttpResponse<String> response = mock(HttpResponse.class);
        when(response.statusCode()).thenReturn(200);
        when(client.send(any(), any(HttpResponse.BodyHandler.class))).thenReturn(response);
        KnowledgeRefreshJob job = new KnowledgeRefreshJob() {
            @Override protected HttpClient client() { return client; }
        };
        Path credential = folder.resolve("credential.json");
        Files.writeString(credential, "{\"token\":\"kb_fixture.only-a-test\"}");
        ReflectionTestUtils.setField(job, "credentialFile", credential.toString());
        // The job has no deployment URL fallback; the configuration owner injects it.
        ReflectionTestUtils.setField(job, "serviceUrl", "http://127.0.0.1:18013");
        job.execute(null);
        ArgumentCaptor<HttpRequest> request = ArgumentCaptor.forClass(HttpRequest.class);
        verify(client).send(request.capture(), any(HttpResponse.BodyHandler.class));
        assertEquals("/kb-api/auth/tasks/refresh-due", request.getValue().uri().getPath());
        assertEquals(HttpClient.Version.HTTP_1_1, request.getValue().version().orElseThrow());
        assertEquals("Bearer kb_fixture.only-a-test", request.getValue().headers().firstValue("Authorization").orElseThrow());
        when(response.statusCode()).thenReturn(503);
        JobExecutionException failure = assertThrows(JobExecutionException.class, () -> job.execute(null));
        assertFalse(failure.getMessage().contains("kb_fixture"));
        assertTrue(failure.getMessage().contains("503"));
    }
}
