import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/** Test-only proxy: delay the first committed batch response beyond the caller's read timeout. */
public class ResponseLossProxy {
    public static void main(String[] args) throws Exception {
        var dropped = new AtomicBoolean();
        var client = HttpClient.newHttpClient();
        var server = HttpServer.create(new InetSocketAddress(18011), 100);
        server.setExecutor(Executors.newCachedThreadPool());
        server.createContext("/", exchange -> {
            try {
                var request = HttpRequest.newBuilder(URI.create("http://member:8001" + exchange.getRequestURI()))
                        .method(exchange.getRequestMethod(), HttpRequest.BodyPublishers.ofByteArray(exchange.getRequestBody().readAllBytes()));
                var restricted = Set.of("host", "connection", "content-length", "expect", "upgrade");
                exchange.getRequestHeaders().forEach((key, values) -> {
                    if (!restricted.contains(key.toLowerCase())) {
                        for (String value : values) { request.header(key, value); }
                    }
                });
                var response = client.send(request.build(), HttpResponse.BodyHandlers.ofByteArray());
                if (exchange.getRequestURI().getPath().endsWith("/ticket/batch") && response.statusCode() == 200 && dropped.compareAndSet(false, true)) {
                    // The member controller has returned after its local transaction committed.
                    System.out.println("COMMITTED_BATCH_RESPONSE_DELAYED");
                    Thread.sleep(5000);
                    exchange.close();
                    return;
                }
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(response.statusCode(), response.body().length);
                exchange.getResponseBody().write(response.body());
                exchange.close();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                exchange.close();
            }
        });
        server.start();
        System.out.println("RESPONSE_PROXY_READY");
    }
}
