from dataclasses import dataclass

from money import format_cents


@dataclass(frozen=True)
class Quote:
    total_cents: int


def make_quote(prices):
    if any(price < 0 for price in prices):
        raise ValueError("negative price")
    return Quote(sum(prices))


def quote_label(quote):
    return format_cents(quote.total_cents)
