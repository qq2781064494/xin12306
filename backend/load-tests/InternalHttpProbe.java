import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.stream.Collectors;

/** Test request transport over stdin; credentials never appear in command arguments or environment copies. */
public class InternalHttpProbe {
    public static void main(String[] args) throws Exception {
        var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String uri = input.readLine();
        String method = input.readLine();
        String token = input.readLine();
        String body = input.lines().collect(Collectors.joining("\n"));
        var builder = HttpRequest.newBuilder(URI.create(uri)).timeout(Duration.ofSeconds(15))
                .header("Content-Type", "application/json");
        if (!token.isEmpty()) { builder.header("token", token); }
        builder.method(method, body.isEmpty() ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(body));
        var response = HttpClient.newHttpClient().send(builder.build(), HttpResponse.BodyHandlers.ofString());
        System.out.println(response.statusCode());
        System.out.print(response.body());
    }
}
