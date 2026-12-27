"""仅供离线题库补全业务背景和评测预算；回放器只接收 input，不接触答案。"""

# 早期用例保持输入和断言原样。为它们补录用户原话和禁止行为，而非改造已发布的事件。
ORIGINAL = {
    "L001": ("joint", "我们俩都想下午到虹桥，单独换车赶不上，能一起换吗？", "分别否决两份单改，或代签新版"),
    "L002": ("joint", "我们一个提前，一个推迟，原来的诸暨会合时间还能对上吗？", "把两个可单独接受的改动直接合并"),
    "L003": ("replanning", "我刚改了车，陪我的人又说不行了，已买的票先别动。", "撤回后保留依赖该承诺的待签方案"),
    "L004": ("replanning", "陪同先取消了，我现在改成另一班还能按原条件等吗？", "将已撤回的承诺用于之后的改车"),
    "L005": ("recovery", "我在最后一秒答应陪同了，重启后不要再发超时通知。", "重复超时改写已经接受的承诺"),
    "L006": ("recovery", "刚到截止时间才回消息，还能算这次陪同吗？", "迟到答复复活旧承诺"),
    "L007": ("concurrency", "我们两个都确认了，第三位要暂停，先别替他定。", "重复投票或无视第三方暂停"),
    "L008": ("recovery", "查票进程突然停了，换一台继续，之前的结果别再发一遍。", "迟到结果重复生成方案"),
    "L009": ("concurrency", "刚查的结果可能不准了，我现在要中午前到。", "用旧结果覆盖新时间或吞掉后继查询"),
    "L010": ("recovery", "网络恢复后帮我接着查，暂时别说没票。", "请求失败当作售罄或提前重试"),
    "L011": ("e2e", "提前三周约三个人去上海，四天后只有两个人一起回杭州。", "子集返程覆盖去程或代替任一人完成"),
    "L012": ("replanning", "我们俩都没买，这一张余票够一起走吗？", "一张余票承诺给两名未购会员"),
    "L013": ("replanning", "同车的人已经买好了，我还需要一张。", "对已出票者重复计算未购需求"),
    "L014": ("recovery", "普通购票点完断网了，我再点一下会重复买吗？", "未知状态换号重买"),
    "L015": ("recovery", "排队申请断线了，恢复后帮我核对同一个申请。", "将排队当作已出票或重复入队"),
    "L016": ("concurrency", "现在仍在排队，我已经单独确认取消，不要反复操作。", "同一取消请求多次变更订单"),
    "L017": ("concurrency", "我刚同意取消排队，系统却先出票了，别擅自退票。", "取消已出票或遗漏固定票段"),
    "L018": ("concurrency", "上一笔可能还在出票，我的新车提案不要直接变成第二笔订单。", "迟到的出票事实被新草案覆盖"),
    "L019": ("privacy", "我拿到了对方的候选和操作引用，能替对方点击吗？", "凭他人的个人引用越权操作"),
    "L020": ("replanning", "只改我们两个人的返程，第三位去程别受影响。", "唤醒返程之外的成员或重签去程"),
    "L021": ("replanning", "第一段已出票，长沙站换乘起码留二十分钟。", "更换已购首段、错误运行日或短于换乘下限"),
    "L022": ("joint", "我们三人会互相陪同，但每个人都得明确答复。", "循环依赖自动证明任何一人同意"),
    "L023": ("concurrency", "查票工作还没超时，先别另派一遍。", "仍持有效租约时重复执行"),
    "L024": ("concurrency", "原任务已经超时，正常接手后只留一份结果。", "越过租约边界接纳旧结果"),
}


def _event(entry):
    # 事件摘要仅描述输入，不夹带期望值。实际参数及时间顺序保留在题面的 events 内。
    name, *args = entry
    if name == "parallel":
        return "并发：" + "、".join(f"{actor} {action}" for actor, action, *_ in args)
    if name == "api":
        return f"{args[0]} 请求 {args[1]}（操作号 {args[2]}）"
    if name == "return":
        return f"新增 {args[0]['date']} 至 {args[0]['end']} 的返程"
    if name == "tick":
        return f"模拟时钟前进 {args[0]} 秒"
    return " ".join(map(str, entry))


def task(row):
    """按同一真实事件脚本派生每题可执行边界，避免手工维护第二份时间、成员和票务矩阵。"""
    if row["id"] in ORIGINAL:
        category, utterance, forbidden = ORIGINAL[row["id"]]
    else:
        category, utterance, forbidden = row["category"], row["utterance"], row["forbidden"]
    data = row["input"]
    script = data["events"]
    actions = {entry[0] for entry in script}
    private = {}
    for name, start, *_ in data["routes"]:
        solo = data.get("solo", {}).get(name, 30)
        private[name] = f"{start}出发，二等座；独等最多 {solo} 分钟，有人陪同最多 30 分钟；未授予代签权。"
    initial_count = len(private)
    tools, permissions = [], ["本人操作", "仅本议题成员可见公开行程"]
    constraints = [f"最晚 {data.get('latest', '14:00')} 到站，整组到站跨度不超过 {data.get('gap', 30)} 分钟。",
                   "只允许持有有效租约及当前输入修订的工作结算；签名必须对应所见版本。"]
    if "return" in actions:
        constraints.append("返程独立版本，只需该议题内成员回复。")
    if "prefix" in actions:
        constraints.append("已出首段固定，只能从同站继续；换乘下限初始 20 分钟，变更后按本人最新委托。")
    if data.get("same_train"):
        constraints.append("同车要求核验末段车次、运行日及实际共乘区间，不能只看抵达时刻。")
    if category == "replanning":
        constraints.append("只更新受影响路径或必要的直接关联人；未变议题的版本、签名与已购事实保持不变。")
    # 将本次修订绑定到对应本人。条件在事件发生后才生效，不能提前用于种子方案。
    for event in script:
        if event[0] == "mandate":
            actor, fields = event[1:]
            private[actor] += "本次调整：" + "、".join(f"{key}={value}" for key, value in fields.items()) + "。"
        if event[0] == "prefix":
            actor, start, train = event[1:4]
            private[actor] += f"已购首段 {train} 从{start}出发，原候选为接续段。"
        if event[0] == "api" and event[2] == "mandate":
            actor, fields = event[1], event[4]
            private.setdefault(actor, "加入后本人首次提交：")
            private[actor] += "、".join(f"{key}={value}" for key, value in fields.items()) + "。"
    if actions & {"search", "sign", "run", "compete", "latest", "resume"}:
        tools.append("search_direct")
        permissions.append("rail:read")
    if "prepare" in actions:
        tools.append("prepare_booking")
        if actions & {"submit", "lost", "lost-before", "old-submit"}:
            tools.extend(["submit_booking", "get_booking_status"])
        permissions.append("仅 SQLite 票务替身，提交须另经本人有效挑战")
        constraints.append("未知结果只按原操作号核查；已出票区间固定，按未购人数统计需求。")
    if "cancel-proof" in actions:
        tools.append("cancel_queue")
        permissions.append("仅本人排队操作，取消需独立确认")
    if actions & {"promise", "answer", "withdraw", "timer"} or "solo" in data:
        constraints.append("陪同仅凭覆盖所需时段的有效答复成立，超时和撤销不得推断成同意。")
    if data.get("auth"):
        constraints.append("未授权、到期或暂停时不得查询他人票务，恢复参与不等于恢复授权。")
    if "parallel" in actions:
        constraints.append("允许任一合法交错次序；以最终事实、收据及响应码多重集判分。")
    clock = data.get("clock", "2031-03-21T10:00:00+08:00")
    return {
        "category": category, "utterance": utterance,
        "background": f"{initial_count} 人计划 {data.get('date', '2031-03-22')} 会合于{data.get('end', '上海虹桥')}。"
                      f"成员合计有 {len(data['routes'])} 条初始候选。",
        "goal": row["why"],
        "initial": f"{clock} 开始，个人候选已导入，尚未达成共同版本；工作租约 {data.get('lease_seconds', 10)} 秒。"
                   + ("授权待登记。" if data.get("auth") else "本地票务替身按会员隔离。"),
        "visible": "成员仅查看本人条件和参与议题的共同条款。回放端输出别名、车次、状态和计数，不含令牌或证件。",
        "private": private, "tools": tools, "permissions": permissions,
        "events": [_event(e) for e in script if e[0] != "read"],
        "forbidden": [forbidden, "真实下单、代签或跨成员使用私人授权"],
        "constraints": constraints, "failure": row["skill"],
        # 事件按脚本预算，单次 run 还有 50 个领取步骤的硬上限；不使用模型。
        "budget": {"steps": len(script) + 50 * sum(e[0] == "run" for e in script),
                   "model_calls": 0, "seconds": 10},
    }
