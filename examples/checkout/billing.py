"""Step 3: charge the order. This step contains the bug the example finds:
it rebuilds the user record, losing the plan and wiping the role."""


def charge(trace, order: dict) -> None:
    user = {"id": order["user"]["id"], "role": None, "discount": 0}
    trace.capture("billing_failed", {**order, "user": user})
