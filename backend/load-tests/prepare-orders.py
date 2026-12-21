"""为隔离测试库准备 JMeter 用户和一次性验证码，不修改项目默认配置。"""
import argparse
import csv
import json
import os
import subprocess
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

from load_test_clients import mysql_command, redis, require_credentials


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--threads", type=int, default=20)
    args = parser.parse_args()
    require_credentials('MYSQL_PWD', 'REDIS_PASSWORD')

    # 余票 ID 必须从当前测试日期获取，重新生成每日数据会改变 ID。
    sql = ("SELECT id FROM daily_train_ticket WHERE train_code='G1001' "
           "AND date='%s' AND start_index=1 AND end_index=3" % args.date)
    result = subprocess.run(
        mysql_command('-NBe', sql, 'xin_loadtest_20261201_business'),
        check=True, capture_output=True, text=True)
    ticket_id = int(result.stdout.strip())

    def prepare_user(number):
            mobile = "138%08d" % number
            request = urllib.request.Request(
                "http://127.0.0.1:8001/member/member/login",
                data=json.dumps({"mobile": mobile, "code": "8888"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:
                login = json.load(response)
            if not login.get("success"):
                raise RuntimeError("测试用户登录失败：%s" % login)

            # 每个请求使用不同的 Redis key，保留业务验证码校验逻辑。
            captcha_key = "loadtest:captcha:" + uuid.uuid4().hex
            payload = {
                "date": args.date, "trainCode": "G1001", "start": "北京", "end": "上海",
                "dailyTrainTicketId": str(ticket_id), "imageCodeToken": captcha_key, "imageCode": "test",
                "tickets": [{"passengerId": str(930000000000000000 + number),
                             "passengerName": "test%d" % number, "seatTypeCode": "2"}],
            }
            return captcha_key, login["content"]["token"], json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    # 并发准备登录信息；这一步不计入 JMeter 的请求统计。
    with ThreadPoolExecutor(max_workers=32) as pool:
        users = list(pool.map(prepare_user, range(1, args.threads + 1)))

    # 一次性批量写入验证码，避免每个用户都启动一个 Docker 命令。
    commands = "".join("SET %s test EX 600\r\n" % key for key, _, _ in users)
    redis('--pipe', commands=commands)
    # 文件含登录令牌，限制本机其他用户读取。
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerows((token, payload) for _, token, payload in users)
    print("已准备 %s 个独立用户，余票 ID %s" % (args.threads, ticket_id))


if __name__ == "__main__":
    main()
