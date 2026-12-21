"""Price 40 orders, one trace per order, and find the one that went wrong.

Run it with a DiffKitsune server running (`diffkitsune up`):

    python examples/batch/orders.py

One order comes out with a negative total. Which one, and at which step?
"""

import pricing

from diffkitsune import Trace


def orders() -> list[dict]:
    return [{"id": f"ord_{n:03}", "qty": 1 + n % 4, "unit": 10.0 + n, "coupon": "SAVE50" if n == 2 else None}
            for n in range(40)]


def main(url: str | None = None) -> list[str]:
    sessions = []
    for order in orders():
        trace = Trace(f"order {order['id']}", **({"url": url} if url else {}))
        trace.capture("received", order)
        priced = pricing.price(order)
        trace.capture("priced", priced)
        final = pricing.discount(priced)
        trace.capture("discounted", final)
        sessions.append(trace.session_id)
    return sessions


if __name__ == "__main__":
    print(f"Captured {len(main())} sessions")
