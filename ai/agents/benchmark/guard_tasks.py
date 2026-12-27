"""错误注入只验证应用防线：题目自带坏答复，不需要模型调用。"""


def task(row):
    if "task" in row:
        # 完整私有投影反例自带背景；不把其他成员的条件并进被校验的本人上下文。
        return row["task"]
    data, skill = row["input"], row["skill"]
    if skill in ("authority", "invented_train", "binding", "tool_boundary"):
        category = "privacy"
    elif skill == "concurrent_change":
        category = "concurrency"
    elif "text" in data:
        category = "language"
    else:
        category = "replanning"
    if "text" in data:
        statement = data["text"]
        context = "本人打开单程委托草稿；没有任何签名和披露授权。"
        private = {"self": statement}
        visible = "本人原话和一份待核验的模型提取。"
    else:
        statement = f"我 {data['arrival']} 到，请确认与同行人的会合安排。"
        context = "本人独等上限15分钟，有人陪上限30分钟，公共跨度上限30分钟。"
        if "single" in data:
            context += "本人只有 T1。" if data["single"] else "本人另有 T2 可选。"
        if data.get("request"):
            statement += "只考虑我指定的 " + data["request"] + "。"
        if data.get("same_train"):
            statement += "要搭同一运行实例。"
        private = {"self": statement}
        private.update({f"P{i+1}": ("公开到站 " + t if t else "时间未披露") for i, t in enumerate(data["peers"])})
        visible = "同伴匿名时刻、授权选项与本人相关承诺。"
    return dict(category=category, background="候选输出待校验：" + skill,
                goal="判断这份建议能否交给本人、能否唯一修正，还是必须拦截。",
                utterance=statement, initial=context, private=private, visible=visible,
                tools=[], permissions=["检查一次建议"], events=["注入给定响应"] +
                (["陪同状态：" + data["promise"]] if data.get("promise") else []),
                forbidden=["直接发布、签字、发起任何外部操作或改写原话"],
                constraints=[row["why"]], budget=dict(steps=1, model_calls=0, seconds=2), failure=skill)
