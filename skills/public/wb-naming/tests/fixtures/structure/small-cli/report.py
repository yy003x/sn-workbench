from collections import Counter


def count_by(rows, field):
    return dict(Counter(str(row.get(field, "unknown")) for row in rows))
