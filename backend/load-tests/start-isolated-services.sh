#!/bin/sh
# Explicit database names, Redis DB and MQ topic isolate this run from default application data.
set -eu
# Resolve JAR paths from the Java workspace, regardless of the caller's directory.
BACKEND_DIR=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
cd "$BACKEND_DIR"
export INTERNAL_SERVICE_KEY="$(openssl rand -hex 32)"
# Generate a single key for both JVMs when the caller supplies none.
JWT_SECRET="${JWT_SECRET:-$(openssl rand -hex 32)}"
export JWT_SECRET
export SPRING_DATASOURCE_USERNAME=root
export SPRING_DATASOURCE_PASSWORD="${MYSQL_PWD:?Set MYSQL_PWD}"
export SPRING_DATA_REDIS_PASSWORD="${REDIS_PASSWORD:?Set REDIS_PASSWORD}"
export SPRING_DATA_REDIS_DATABASE=15
export SPRING_CLOUD_NACOS_DISCOVERY_ENABLED=false
export SPRING_CLOUD_NACOS_CONFIG_ENABLED=false
export SPRING_CLOUD_BOOTSTRAP_ENABLED=false
export LOGGING_LEVEL_COM_WEI=WARN
export LOGGING_FILE_PATH=/tmp/xin12306-reliability/logs
SPRING_DATASOURCE_URL='jdbc:mysql://127.0.0.1:3306/xin_loadtest_20261201_member?characterEncoding=UTF-8&useUnicode=true&useSSL=false&serverTimezone=Asia/Shanghai&allowPublicKeyRetrieval=true' \
java -Dfile.encoding=UTF-8 -jar member/target/member-0.0.1-SNAPSHOT.jar --server.port=18001 > /tmp/xin12306-reliability/member.log 2>&1 &
member_pid=$!
SPRING_DATASOURCE_URL='jdbc:mysql://127.0.0.1:3306/xin_loadtest_20261201_business?characterEncoding=UTF-8&useUnicode=true&useSSL=false&serverTimezone=Asia/Shanghai&allowPublicKeyRetrieval=true' \
java -Dfile.encoding=UTF-8 -jar business/target/dist/business.jar --server.port=18002 \
  --member.service-url=http://127.0.0.1:18001 --orders.topic=XIN_RELIABILITY_20261202 \
  --orders.consumer-group=xin-reliability-20261202 --rocketmq.producer.group=xin-reliability-producer \
  > /tmp/xin12306-reliability/business.log 2>&1 &
business_pid=$!
# Always clean up only the two processes created by this runner.
trap 'kill "$member_pid" "$business_pid" 2>/dev/null || true' EXIT INT TERM
wait
