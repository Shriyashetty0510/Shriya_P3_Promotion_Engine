"""Spread a discount across lines (or units) without losing a cent.

Largest-remainder method in integer arithmetic only:
  share_i = floor(D * a_i / S); the leftover minor units go one each to the
  largest fractional remainders, ties to the LAST line. 1,000 over three equal
  lines gives [333, 333, 334]; the shares always sum exactly to D.
"""


def spread_discount(discount, amounts):
    """Per-line shares of `discount`, proportional to `amounts`, summing exactly to it."""
    total = sum(amounts)
    if discount < 0 or any(a < 0 for a in amounts):
        raise ValueError("amounts must be non-negative")
    if discount > total:
        raise ValueError("discount cannot exceed the amount it is spread over")
    if discount == 0:
        return [0] * len(amounts)
    shares = [discount * a // total for a in amounts]
    remainders = [discount * a % total for a in amounts]
    leftover = discount - sum(shares)                 # always < len(amounts)
    by_remainder = sorted(range(len(amounts)), key=lambda i: (-remainders[i], -i))
    for i in by_remainder[:leftover]:
        shares[i] += 1
    return shares


def refund_amount(line_net, line_qty, already_returned, returning):
    """Refund for returning `returning` more units of a line that was paid `line_net` in total.

    Cumulative rounding: after every unit has come back the refunds sum exactly to
    line_net, whatever the order and size of the partial returns.
    """
    if not 0 < returning <= line_qty - already_returned:
        raise ValueError("cannot return more units than were bought")
    after = already_returned + returning
    return line_net * after // line_qty - line_net * already_returned // line_qty
