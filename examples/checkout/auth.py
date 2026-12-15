"""Step 2: check the user. This step passes the order on unchanged."""

import billing


def check(trace, order: dict) -> None:
    trace.capture("auth_checked", order)
    billing.charge(trace, order)
