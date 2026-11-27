"""Step 2: spread an order-level discount across lines without losing a cent.

Largest-remainder method, integer maths only (no floats):
  share_i = floor(D * a_i / S), then the leftover cents go to the lines with
  the biggest fractional remainder; ties go to the LAST line.
"""


def spread_discount(discount, line_amounts):
    """Return per-line discounts (minor units) that sum exactly to `discount`."""
    total = sum(line_amounts)
    if discount < 0 or any(a < 0 for a in line_amounts):
        raise ValueError("amounts must be non-negative")
    if discount > total:
        raise ValueError("discount cannot exceed the order total")
    if discount == 0 or total == 0:
        return [0] * len(line_amounts)

    shares = [discount * a // total for a in line_amounts]
    remainders = [discount * a % total for a in line_amounts]
    leftover = discount - sum(shares)          # always < number of lines
    # biggest remainder first; on ties the later line wins
    order = sorted(range(len(line_amounts)), key=lambda i: (-remainders[i], -i))
    for i in order[:leftover]:
        shares[i] += 1
    return shares


def refund_for_line(discount_shares, line_index, line_amount):
    """Partial return: money back for one line = its price minus its discount share."""
    return line_amount - discount_shares[line_index]
