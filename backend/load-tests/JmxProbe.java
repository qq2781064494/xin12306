import com.sun.tools.attach.VirtualMachine;
import java.io.IOException;
import javax.management.ObjectName;
import javax.management.remote.JMXConnectorFactory;
import javax.management.remote.JMXServiceURL;

/** Local-only diagnostic: expose selected counters without dumping credentials or environment. */
public class JmxProbe {
    public static void main(String[] args) throws Exception {
        var vm = VirtualMachine.attach(args[0]);
        String address = vm.startLocalManagementAgent();
        vm.detach();
        try (var connection = JMXConnectorFactory.connect(new JMXServiceURL(address))) {
            var server = connection.getMBeanServerConnection();
            if (args.length == 2 && "pool".equals(args[1])) {
                var pools = server.queryNames(new ObjectName("com.zaxxer.hikari:type=Pool (*),*"), null);
                // Member uses Druid; preserve the same active/idle/total/waiting columns for both pools.
                boolean druid = pools.isEmpty();
                if (druid) {
                    pools = server.queryNames(new ObjectName("com.alibaba.druid:type=DruidDataSource,*"), null);
                }
                if (pools.size() != 1) {
                    throw new IllegalStateException("Expected exactly one pool, found " + pools.size());
                }
                var pool = pools.iterator().next();
                var httpPools = server.queryNames(new ObjectName("*:type=ThreadPool,name=*"), null);
                var http = httpPools.stream().filter(n -> n.getKeyProperty("name").contains("http-nio")).findFirst().orElse(null);
                // The parent closes stdin after JMeter exits; one attached probe samples the entire burst.
                var stop = new Thread(() -> {
                    try { System.in.read(); }
                    catch (IOException ignored) { }
                });
                stop.setDaemon(true);
                stop.start();
                while (stop.isAlive()) {
                    int active = (int) server.getAttribute(pool, druid ? "ActiveCount" : "ActiveConnections");
                    int idle = (int) server.getAttribute(pool, druid ? "PoolingCount" : "IdleConnections");
                    System.out.printf("%d,%s,%s,%s,%s,%s,%s,%s%n", System.currentTimeMillis(),
                            active, idle, druid ? active + idle : server.getAttribute(pool, "TotalConnections"),
                            server.getAttribute(pool, druid ? "WaitThreadCount" : "ThreadsAwaitingConnection"),
                            attribute(server, http, "currentThreadsBusy"), attribute(server, http, "currentThreadCount"),
                            attribute(server, http, "maxThreads"));
                    Thread.sleep(100);
                }
                return;
            }
            for (var name : server.queryNames(null, null)) {
                if (name.toString().contains("ThreadPool") || name.toString().contains("GlobalRequestProcessor") || name.toString().contains("Connector")) {
                    System.out.println(name);
                    for (String attribute : new String[]{"acceptCount", "maxConnections", "connectionCount", "currentThreadsBusy", "currentThreadCount", "requestCount", "errorCount"}) {
                        try { System.out.println(attribute + "=" + server.getAttribute(name, attribute)); }
                        catch (javax.management.AttributeNotFoundException ignored) { }
                    }
                }
            }
            System.out.println("Threads=" + server.getAttribute(new ObjectName("java.lang:type=Threading"), "ThreadCount"));
        }
    }

    private static Object attribute(javax.management.MBeanServerConnection server, ObjectName bean, String name) throws Exception {
        return bean == null ? -1 : server.getAttribute(bean, name);
    }
}
