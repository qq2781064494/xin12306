"""私人候选归并：只处理本轮票务事实，复用联合求解器的完整路径硬约束。"""

from datetime import date, datetime

from .common import epoch
from .negotiation import arrival, eligible, option, terms


def instance(leg):
    """始发日和乘车日不同。区间与席别也属于报价身份，不能只看车次名。"""
    return tuple(leg[k] for k in ("run_date", "train", "start", "end", "seat"))


def _offers(paths):
    # 同一票项可能同时出现在直达页和多个中转推荐中。两条观测不能拼成更多可售座位。
    offers = {}
    for legs in paths:
        for leg in legs:
            key = instance(leg)
            old = offers.get(key, leg)
            stock, price = leg.get("stock"), leg.get("price")
            if (old is None or type(stock) is not int or stock < 1 or type(price) is not int or price <= 0
                    or leg["seat"] not in ("1", "2", "3", "4", "5") or terms(old) != terms(leg)):
                # 票价、时刻冲突或缺失时不挑有利的一行。保留其他独立车次，等待票务复查。
                offers[key] = None
                continue
            try:
                dep, arr = (datetime.fromisoformat(leg[k]) for k in ("departure", "arrival"))
                valid = dep.tzinfo and arr.tzinfo and date.fromisoformat(leg["run_date"]) <= dep.date()
            except (ValueError, TypeError):
                valid = False
            offers[key] = min(old, leg, key=lambda item: item["stock"]) if valid else None
    return offers


def rank_paths(member, goal, mandate, fixed, now, paths):
    offers = _offers(paths)
    choices = {}
    for suffix in paths:
        # 已出票段即使余票归零也是事实。完整行程仍需核验已花费用、换乘、目的站及时间。
        legs = fixed + [offers[instance(leg)] for leg in suffix]
        if None in legs or not eligible(goal, mandate, legs, fixed, now):
            continue
        candidate = option(member, legs)
        choices[candidate["id"]] = candidate

    def rank(path):
        # 排序基于第一段还可以选择的车。偏好只参与排序，不能删除可供联合协商的替代方案。
        legs = path["legs"]
        dep = epoch(legs[len(fixed)]["departure"]) if len(legs) > len(fixed) else 0
        return (-dep if mandate["prefer_late"] else dep, len(legs), arrival(path),
                sum(leg["price"] for leg in legs), path["id"])

    return sorted(choices.values(), key=rank)
