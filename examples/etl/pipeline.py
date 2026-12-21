"""A three-stage ETL run over invoice rows: read, normalise, total.

Run it with a DiffKitsune server running (`diffkitsune up`):

    python examples/etl/pipeline.py

Every stage changes the data on purpose, so the interesting question is not
"what changed first" but "when did amount stop matching the source text".
"""

import normalise
import report

from diffkitsune import Trace

ROWS = [
    {"invoice": "INV-1", "customer": " Ada ", "amount": "1,200.50", "currency": "eur"},
    {"invoice": "INV-2", "customer": "Grace", "amount": "75.00", "currency": "EUR"},
]


def main(trace: Trace | None = None) -> str:
    trace = trace or Trace("etl-invoices")
    batch = {"rows": [dict(row) for row in ROWS]}
    trace.capture("read", batch)
    batch = normalise.run(trace, batch)
    report.run(trace, batch)
    return trace.session_id


if __name__ == "__main__":
    session_id = main()
    print(f"Captured session {session_id}")
