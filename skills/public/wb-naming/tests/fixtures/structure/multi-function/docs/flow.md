# Flow and ownership

Orders owns line-item pricing and the Quote contract. Billing consumes Quote to
prepare an invoice. The CLI coordinates both and loads the settings. Money text
formatting is shared, not the pricing or invoice rules. Tax is an invoice concern.
