"""Stage 3: add a batch total."""


def run(trace, batch: dict) -> dict:
    batch = {**batch, "total": round(sum(row["amount"] for row in batch["rows"]), 2)}
    trace.capture("totalled", batch)
    return batch
