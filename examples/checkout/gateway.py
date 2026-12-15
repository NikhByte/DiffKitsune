"""Step 1 of the example checkout pipeline: receive an order.

Run the pipeline with a DiffKitsune server running (`diffkitsune up`):

    python examples/checkout/gateway.py

then inspect it with `diffkitsune diff SESSION_ID`.
"""

import auth

from diffkitsune import Trace


def main(trace: Trace | None = None) -> str:
    trace = trace or Trace("checkout")
    order = {
        "order_id": "ord_1001",
        "authorization": "Bearer fake-example-secret",
        "user": {"id": 482, "role": "admin", "plan": "pro"},
        "items": ["sku_1", "sku_2"],
    }
    trace.capture("gateway_received", order)
    auth.check(trace, order)
    return trace.session_id


if __name__ == "__main__":
    session_id = main()
    print(f"Captured session {session_id}")
    print(f"Inspect it with: diffkitsune diff {session_id}")
