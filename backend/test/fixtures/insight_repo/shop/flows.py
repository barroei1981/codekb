from .pricing import compute_total, price_order


def checkout(order):
    return price_order(order)


def refund(order):
    return compute_total(order)
