"""Quote three parcels, one session each, with @trace.step on every stage.

Run it with a DiffKitsune server running (`diffkitsune up`):

    python examples/shipping/quote.py

The 10 oz parcel is quoted $5.50; it should be $4.13. Which stage is wrong?
"""

import shipping

from diffkitsune import Trace

PARCELS = [
    {"weight": "1", "unit": "kg", "country": "us"},
    {"weight": "500", "unit": "g", "country": "de"},
    {"weight": "10", "unit": "oz", "country": "us"},
]


def main(url: str | None = None) -> list[str]:
    sessions = []
    for raw in PARCELS:
        trace = Trace(f"quote {raw['weight']} {raw['unit']}", **({"url": url} if url else {}))
        result = shipping.quote(raw, step=trace.step)
        print(f"{raw['weight']:>4} {raw['unit']:<2} to {raw['country'].upper()}: ${result['price']:.2f}"
              f"  (diffkitsune diff {trace.session_id})")
        sessions.append(trace.session_id)
    return sessions


if __name__ == "__main__":
    main()
