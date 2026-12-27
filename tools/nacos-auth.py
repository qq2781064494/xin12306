#!/usr/bin/env python3
"""Secure the existing empty local Nacos, preserving its container and data."""

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import httpx
from xin_config import ConfigError, project_root


def private_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    os.chmod(path, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(text)


def docker(*arguments):
    return subprocess.check_output(["docker", *arguments], stderr=subprocess.PIPE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = project_root()
    target = root / "config/local"
    namespace = "xin12306-dev"
    base = "http://127.0.0.1:8848/nacos"
    manifest = json.loads((root / "config/nacos/manifest.json").read_text())
    with httpx.Client(timeout=10, trust_env=False) as http:
        state = http.get(base + "/v1/console/server/state").json()
        if str(state.get("auth_enabled")).lower() == "true":
            raise ConfigError("Nacos is already authenticated; use existing maintenance credentials")
        namespaces = http.get(base + "/v1/console/namespaces").json()["data"]
        if any(item.get("namespace") not in ("", namespace) or item.get("configCount", 0) for item in namespaces):
            raise ConfigError("Existing Nacos contains other configuration; refusing automatic auth migration")
        if not args.apply:
            print("Existing Nacos is empty and eligible; --apply creates project identities and enables authentication")
            return
        accounts_path = target / "nacos-accounts.json"
        if accounts_path.is_file():
            accounts = json.loads(accounts_path.read_text())
        else:
            accounts = {name: {"username": "xin-" + name, "password": secrets.token_urlsafe(36)}
                        for name in ["config-admin", *manifest["services"]]}
            private_file(accounts_path, json.dumps(accounts))
        admin = accounts["config-admin"]
        for name, account in accounts.items():
            response = http.post(base + "/v1/auth/users", data=account)
            if response.status_code not in (200, 409) and "already exist" not in response.text.lower():
                # API response bodies may echo inputs. Do not expose them.
                raise ConfigError("Cannot provision Nacos account: " + name)
            # ROLE_ADMIN is reserved by Nacos. The publisher needs project write
            # permissions, not global administration over other namespaces.
            role = "xin-" + name
            response = http.post(base + "/v1/auth/roles", data={"username":account["username"], "role":role})
            if response.status_code not in (200, 409) and "already exist" not in response.text.lower():
                raise ConfigError("Cannot provision Nacos role: " + name)
            groups = ({group for documents in manifest["services"].values() for group, _ in documents}
                      if name == "config-admin" else {group for group, _ in manifest["services"][name]})
            for group in groups:
                    response = http.post(base + "/v1/auth/permissions", data={"role":role,"resource":namespace+":"+group+":*", "action":"rw" if name == "config-admin" else "r"})
                    if response.status_code not in (200, 409) and "already exist" not in response.text.lower():
                        raise ConfigError("Cannot provision Nacos read permission")
            if name != "config-admin":
                # Java naming registration is separate from configuration read access.
                if name in ("gateway", "member", "business", "batch", "ticketing-mcp"):
                    response = http.post(base + "/v1/auth/permissions", data={"role":role,"resource":namespace+":DEFAULT_GROUP:*", "action":"rw"})
                    if response.status_code not in (200, 409):
                        raise ConfigError("Cannot provision naming permission")
        if not any(item.get("namespace") == namespace for item in namespaces):
            response = http.post(base + "/v1/console/namespaces", data={"customNamespaceId":namespace,"namespaceName":namespace,"namespaceDesc":"xin12306 shared project configuration"})
            result = response.json()
            if response.status_code != 200 or not (result is True or isinstance(result, dict) and result.get("code") == 200):
                raise ConfigError("Cannot create project namespace")
    # Preserve the original file and Derby data before restarting this same container.
    original = docker("exec", "nacos", "cat", "/home/nacos/conf/application.properties")
    private_file(target / "nacos-original.properties", original.decode())
    startup = docker("exec", "nacos", "cat", "/home/nacos/bin/docker-startup.sh").decode()
    private_file(target / "nacos-original-startup.sh", startup)
    # This image passes NACOS_AUTH_ENABLE as a JVM -D property, which overrides
    # application.properties. Keep the same container and correct its bootstrap too.
    startup_target = target / "nacos-authenticated-startup.sh"
    private_file(startup_target, startup.replace("#!/bin/bash", "#!/bin/bash\nexport NACOS_AUTH_ENABLE=true", 1))
    os.chmod(startup_target, 0o755)
    token = base64.b64encode(secrets.token_bytes(48)).decode()
    properties = original.decode() + ("\n# xin12306 authenticated shared configuration\n"
        "nacos.core.auth.enabled=true\n"
        "nacos.core.auth.plugin.nacos.token.secret.key=" + token + "\n"
        "nacos.core.auth.server.identity.key=xin-server\n"
        "nacos.core.auth.server.identity.value=" + secrets.token_urlsafe(32) + "\n")
    staged = target / "nacos-authenticated.properties"
    private_file(staged, properties)
    for name, account in accounts.items():
        text = "\n".join(key + "=" + json.dumps(value) for key, value in {
            "APP_ENV":"dev", "NACOS_SERVER_ADDR":"127.0.0.1:8848", "NACOS_NAMESPACE":namespace,
            "NACOS_USERNAME":account["username"], "NACOS_PASSWORD":account["password"]}.items()) + "\n"
        private_file(target / ("bootstrap-" + name + ".env"), text)
    try:
        docker("stop", "nacos")
        backup = root / "runtime/nacos-before-auth"
        backup.mkdir(parents=True, exist_ok=True)
        docker("cp", "nacos:/home/nacos/data", str(backup))
        docker("cp", str(staged), "nacos:/home/nacos/conf/application.properties")
        docker("cp", str(startup_target), "nacos:/home/nacos/bin/docker-startup.sh")
        docker("start", "nacos")
        with httpx.Client(timeout=3, trust_env=False) as http:
            for _ in range(60):
                try:
                    state = http.get(base + "/v1/console/server/state").json()
                    if str(state.get("auth_enabled")).lower() == "true":
                        response = http.post(base + "/v1/auth/login", data=admin)
                        if response.status_code == 200 and response.json().get("accessToken"):
                            print("Existing Nacos authentication enabled; service read-only credentials stored privately")
                            return
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(1)
        raise ConfigError("Nacos authenticated startup did not pass verification")
    except Exception:
        docker("stop", "nacos")
        docker("cp", str(target / "nacos-original.properties"), "nacos:/home/nacos/conf/application.properties")
        original_script = target / "nacos-original-startup.sh"
        os.chmod(original_script, 0o755)
        docker("cp", str(original_script), "nacos:/home/nacos/bin/docker-startup.sh")
        docker("start", "nacos")
        raise ConfigError("Nacos auth migration failed; restored the original server configuration") from None


if __name__ == "__main__":
    try:
        main()
    except ConfigError as error:
        print(str(error))
        raise SystemExit(1)
