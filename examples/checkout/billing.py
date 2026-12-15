"""Step 3: charge the order. This step contains the bug the example finds:
it rebuilds the user record as a BilledUser, losing the plan and wiping the role.

capture() accepts the dataclass directly and sends its fields."""

from dataclasses import dataclass


@dataclass
class BilledUser:
    id: int
    role: str | None
    discount: int


def charge(trace, order: dict) -> None:
    user = BilledUser(id=order["user"]["id"], role=None, discount=0)
    trace.capture("billing_failed", {**order, "user": user})
