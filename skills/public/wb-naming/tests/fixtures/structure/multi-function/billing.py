from money import format_cents
from orders import Quote


def preview_invoice(quote: Quote, tax_rate):
    total = quote.total_cents + round(quote.total_cents * tax_rate)
    return {"total_cents": total, "label": format_cents(total)}
