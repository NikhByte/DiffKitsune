"""Pricing rules. SAVE50 subtracts 50 from the total instead of 50 percent."""


def price(order: dict) -> dict:
    return {**order, "total": round(order["qty"] * order["unit"], 2)}


def discount(order: dict) -> dict:
    if order["coupon"] == "SAVE50":
        return {**order, "total": round(order["total"] - 50, 2)}
    return order
