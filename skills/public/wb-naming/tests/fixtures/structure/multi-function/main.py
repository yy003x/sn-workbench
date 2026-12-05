import json
from pathlib import Path

from billing import preview_invoice
from orders import make_quote, quote_label


def main():
    settings = json.loads(Path(__file__).with_name("settings.json").read_text())
    quote = make_quote([1200, 800])
    return {"quote": quote_label(quote), "invoice": preview_invoice(quote, settings["tax_rate"])}


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True))
