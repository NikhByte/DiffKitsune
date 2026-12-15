"""Stage 2: tidy names and currencies, parse amounts.

The amount parser has a bug: it drops everything before the thousands comma.
"""


def _amount(text: str) -> float:
    return float(text.split(",")[-1])


def run(trace, batch: dict) -> dict:
    rows = []
    for row in batch["rows"]:
        rows.append({
            **row,
            "customer": row["customer"].strip(),
            "currency": row["currency"].upper(),
            "amount": _amount(row["amount"]),
        })
    batch = {"rows": rows}
    trace.capture("normalised", batch)
    return batch
