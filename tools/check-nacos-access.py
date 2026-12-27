#!/usr/bin/env python3
"""Live ACL checks; output contains only pass/fail metadata."""

import json
import httpx
from xin_config import load
from xin_config.runtime import bootstrap, nacos_client

results = {}
for service in ("knowledge", "memo", "gateway", "member", "business", "batch", "ticketing-mcp", "agent", "agent-worker"):
    snapshot = load(service)
    results[service + ".read-own"] = snapshot.source == "nacos"
for service, forbidden, data_id in (("knowledge", "MEMO", "credentials.yaml"), ("memo", "KNOWLEDGE", "credentials.yaml"),
                                    ("agent", "IDENTITY", "member-jwt.yaml"), ("agent-worker", "AGENT-IDENTITY", "assertion.yaml")):
    client = nacos_client(bootstrap(service=service))
    try:
        client.get_config(data_id, forbidden, no_snapshot=True)
        results[service + ".deny-other"] = False
    except Exception:
        results[service + ".deny-other"] = True
    try:
        group = "AGENT" if service == "agent-worker" else service.upper()
        client.publish_config("permission-probe.yaml", group, "test: true", config_type="yaml")
        results[service + ".deny-write"] = False
    except Exception:
        results[service + ".deny-write"] = True
with httpx.Client(timeout=5, trust_env=False) as http:
    reply = http.get("http://127.0.0.1:8848/nacos/v1/cs/configs", params={
        "tenant":"xin12306-dev", "group":"SHARED", "dataId":"infrastructure.yaml"})
    results["anonymous.denied"] = reply.status_code in (401, 403)
print(json.dumps(results))
raise SystemExit(0 if all(results.values()) else 1)
