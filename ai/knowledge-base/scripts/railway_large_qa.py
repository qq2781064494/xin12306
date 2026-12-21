"""Build source-linked QA and explicitly synthetic rule scenarios."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from itertools import combinations

from railway_large_sources import identifier


def example(question, answer, evidence_ids, group, task, origin="source_template", parameters=None):
    """Every generated answer carries factual inputs and a stable scenario group."""
    return {
        "id": identifier("QA", question), "question": question, "answer": answer,
        "evidence_ids": list(dict.fromkeys(evidence_ids)), "group_id": group,
        "task_type": task, "origin": origin, "parameters": parameters or {},
        "review_status": "automatically_checked_not_expert_reviewed",
    }


def child_ticket_counts(age: int, adults: int, children: int, separate_seats: bool) -> dict:
    """Apply the cited rule only to a homogeneous group of accompanying children."""
    if not 0 <= age <= 17 or adults < 1 or children < 1 or type(separate_seats) is not bool:
        raise ValueError("Invalid child scenario")
    if age >= 14:
        return {"free": 0, "child_discount": 0, "full_price": children}
    if age >= 6 or separate_seats:
        return {"free": 0, "child_discount": children, "full_price": 0}
    free = min(adults, children)
    return {"free": free, "child_discount": children - free, "full_price": 0}


def luggage_limits(passenger: str, emu: bool, total: int, heaviest: int, dimensions: int) -> dict:
    """Classify free standard baggage; do not decide admission of dangerous goods."""
    limits = {"儿童": 10, "外交人员": 35, "其他旅客": 20}
    if passenger not in limits or min(total, heaviest, dimensions) <= 0 or heaviest > total:
        raise ValueError("Invalid baggage scenario")
    size_limit = 130 if emu else 160
    return {
        "total_limit_kg": limits[passenger], "piece_limit_kg": 20, "size_limit_cm": size_limit,
        "total_within_limit": total <= limits[passenger],
        "piece_within_limit": heaviest <= 20,
        "size_within_limit": dimensions <= size_limit,
        "meets_free_standard": total <= limits[passenger] and heaviest <= 20 and dimensions <= size_limit,
    }


def generate(stations, trains, faqs, clauses):
    """Generate different information needs, not repeated conversational prefixes."""
    by_name, by_abbreviation = defaultdict(list), defaultdict(list)
    for station in stations:
        by_name[station["name"]].append(station)
        by_abbreviation[station["abbreviation"]].append(station)
    for station in stations:
        name, code = station["name"], station["telecode"]
        disambiguator = f"（电报码{code}的记录）" if len(by_name[name]) > 1 else ""
        prefix = f"根据本数据集的官方站表，{name}{disambiguator}"
        cases = [
            (prefix + "的电报码是什么？", code, "station_telecode"),
            (f"官方站表中电报码{code}对应哪个车站？", name, "telecode_station"),
            (prefix + "的完整拼音是什么？", station["pinyin"], "station_pinyin"),
            (prefix + "的拼音缩写是什么？", station["abbreviation"], "station_abbreviation"),
            (prefix + "的城市字段是什么？", station["source_city_label"] or "源记录该字段为空。", "station_source_city"),
            (prefix + "的名称、电报码和拼音分别是什么？",
             f"名称：{name}；电报码：{code}；拼音：{station['pinyin']}。", "station_record"),
        ]
        for question, answer, task in cases:
            yield example(question, answer, [station["id"]], station["id"], task)
    for abbreviation, matching in sorted(by_abbreviation.items()):
        if not abbreviation or len(matching) < 2:
            continue
        matching = sorted(matching, key=lambda item: item["id"])
        yield example(
            f"官方站表的拼音缩写{abbreviation}对应哪些车站？请同时列出电报码。",
            "；".join(f"{item['name']}（{item['telecode']}）" for item in matching),
            [item["id"] for item in matching], "ABBR-" + abbreviation, "ambiguous_station_abbreviation",
        )
    for train in trains:
        service_date = train["observed_service_dates"][0]
        reference = f"{service_date}历史车次清单中，显示编号{train['display_code']}、内部编号{train['internal_train_no']}的记录"
        cases = [
            (reference + "的始发站是哪里？", train["start_station"], "historical_train_start"),
            (reference + "的终到站是哪里？", train["end_station"], "historical_train_end"),
            (reference + "的始发站和终到站分别是什么？",
             f"{train['start_station']} → {train['end_station']}。", "historical_train_endpoints"),
            (reference + "在原始文件中的最早和最晚日期分别是什么？",
             f"最早{train['date_start']}，最晚{train['date_end']}；这不是当前开行承诺。", "train_snapshot_dates"),
            (reference + "放在哪个类别键下？", train["source_category"], "train_source_category"),
        ]
        for question, answer, task in cases:
            row = example(question, answer, [train["id"]], train["id"], task)
            row["temporal_status"] = train["temporal_status"]
            row["service_date"] = service_date
            yield row
        start, end = by_name[train["start_station"]], by_name[train["end_station"]]
        if len(start) == len(end) == 1:
            yield example(
                reference + "的两个端点，在本数据集另外保存的站表快照中各对应什么电报码？",
                f"{start[0]['name']}：{start[0]['telecode']}；{end[0]['name']}：{end[0]['telecode']}。"
                "站表和车次表属于不同时间快照，不据此声称电报码的历史有效期。",
                [train["id"], start[0]["id"], end[0]["id"]],
                train["id"], "cross_snapshot_train_station_join",
            )
    for faq in faqs:
        yield example(
            f"根据保存的12306官方FAQ（{faq['topic']}），{faq['question']}",
            faq["answer"], [faq["id"]], faq["id"], "official_faq",
        )
    # Compose distinct, related source questions. These are synthetic consultation
    # scenarios, not newly discovered independent policies or real conversations.
    faq_groups = defaultdict(list)
    for faq in faqs:
        faq_groups[(faq["scope"], faq["category"])].append(faq)
    for (scope, category), members in sorted(faq_groups.items()):
        for count in [2, 3]:
            for selected in combinations(sorted(members, key=lambda item: item["id"]), count):
                evidence = [item["id"] for item in selected]
                parts = "；".join(f"{index + 1}、{item['question']}" for index, item in enumerate(selected))
                answers = "\n\n".join(
                    f"问题{index + 1}：{item['question']}\n来源中的回答：{item['answer']}"
                    for index, item in enumerate(selected)
                )
                yield example(
                    f"组合客服场景（{category}，{scope}）：仅按本数据集保存的FAQ分别回答以下问题，"
                    f"不要将不同条件合并，也不要推断规则当前有效：{parts}",
                    answers, evidence, identifier("FAQ-COMPOSITION", "|".join(evidence)),
                    "faq_multi_evidence_composition", "source_composition",
                    {"component_faq_ids": evidence, "component_count": count, "scope": scope},
                )
    for clause in clauses:
        version = "历史/待复核网页" if clause["temporal_status"] == "archival_policy_requires_review" else "2026年6月1日施行版本"
        yield example(
            f"请引用本数据集保存的{version}《{clause['title']}》"
            f"原文字符区间{clause['char_start']}至{clause['char_end']}的条文。",
            clause["text"], [clause["id"]], clause["id"], "policy_source_reading",
        )
    child_clause = next(item for item in clauses if item["source_id"] == "current-rules" and
                        "年满6周岁" in item["text"] and "未满14周岁" in item["text"])
    baggage_clause = next(item for item in clauses if item["source_id"] == "current-rules" and
                          "儿童10千克" in item["text"] and "每件重量不超过20千克" in item["text"])
    for marker in ["年满6周岁且未满14周岁", "每1名持票成年人旅客可免费携带1名",
                   "免费乘车的儿童单独使用席位时应购买儿童优惠票"]:
        if marker not in child_clause["text"]:
            raise ValueError("Child rule changed; review the simulation before generating labels")
    for marker in ["外交人员35千克", "其他旅客20千克", "160厘米", "130厘米"]:
        if marker not in baggage_clause["text"]:
            raise ValueError("Baggage rule changed; review the simulation before generating labels")
    # Finite simulations vary meaningful passenger inputs and retain their actual rule version.
    for offset in range(0, 191, 5):
        travel_date = (date(2026, 6, 1) + timedelta(days=offset)).isoformat()
        for age in range(18):
            for adults in range(1, 5):
                for children in range(1, 7):
                    for seats in [False, True]:
                        counts = child_ticket_counts(age, adults, children, seats)
                        parameters = {
                            "age_on_travel_date": age, "ticketed_adults": adults,
                            "children_same_age": children, "separate_seats_for_all": seats,
                            "travel_date": travel_date, "expected_counts": counts,
                        }
                        group = f"CHILD-{age}-{adults}-{children}-{int(seats)}"
                        yield example(
                            f"规则模拟：仅按所引2026版普通境内儿童购票规则，乘车日{travel_date}，"
                            f"{adults}名持票成年人同行，携带{children}名乘车当日均为{age}周岁的未成年人，"
                            f"{'全部要求单独席位' if seats else '均不要求单独席位'}。"
                            "这些未成年人分别应有几人免费、几人买儿童优惠票、几人买全价票？",
                            f"免费{counts['free']}人；儿童优惠票{counts['child_discount']}人；"
                            f"全价票{counts['full_price']}人。免费携带儿童仍应按规则申明。",
                            [child_clause["id"]], group, "child_ticket_rule_simulation",
                            "rule_simulation", parameters,
                        )
    for passenger in ["儿童", "外交人员", "其他旅客"]:
        for emu in [False, True]:
            for total in range(1, 46):
                for heaviest in [1, 5, 10, 20, 21, 25]:
                    if heaviest > total:
                        continue
                    for dimensions in [80, 129, 130, 131, 159, 160, 161, 200]:
                        limits = luggage_limits(passenger, emu, total, heaviest, dimensions)
                        parameters = {
                            "passenger": passenger, "emu": emu, "total_kg": total,
                            "heaviest_piece_kg": heaviest, "largest_piece_dimension_sum_cm": dimensions,
                            "expected_limits": limits,
                        }
                        group = f"BAG-{passenger}-{int(emu)}-{total}-{heaviest}-{dimensions}"
                        failures = [
                            label for label, good in [
                                ("总重量", limits["total_within_limit"]),
                                ("单件重量", limits["piece_within_limit"]),
                                ("单件外部尺寸之和", limits["size_within_limit"]),
                            ] if not good
                        ]
                        answer = (
                            f"总重上限{limits['total_limit_kg']}千克，单件上限20千克，"
                            f"单件外部尺寸之和上限{limits['size_limit_cm']}厘米。"
                            + ("给定条件符合这些免费规格。"
                               if not failures else "超出：" + "、".join(failures) + "。")
                            + "这只核对免费规格，不直接判断物品能否进站。"
                        )
                        yield example(
                            f"规则模拟：按所引运输规程，旅客类别为{passenger}，"
                            f"乘坐{'动车组' if emu else '非动车组'}，普通非杆状行李总重{total}千克、"
                            f"最重一件{heaviest}千克、最大一件外部尺寸长宽高之和{dimensions}厘米。"
                            "不含轮椅、婴儿车等豁免物品，且不讨论禁限物品。是否符合免费携带的重量和尺寸标准？",
                            answer, [baggage_clause["id"]], group, "baggage_rule_simulation",
                            "rule_simulation", parameters,
                        )
