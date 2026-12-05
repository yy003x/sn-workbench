from generated.client import ITEMS


def count_enabled():
    return sum(item["enabled"] for item in ITEMS)
