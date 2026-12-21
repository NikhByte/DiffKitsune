"""A signup request passing through three middlewares, as dataclasses.

Run it with a DiffKitsune server running (`diffkitsune up`):

    python examples/signup/handler.py

The welcome email goes out in the wrong language. Which layer lost it?
"""

from dataclasses import dataclass, field
from datetime import datetime

import middleware

from diffkitsune import Trace


@dataclass
class Signup:
    email: str
    password: str
    locale: str
    referrer: str | None
    received: datetime
    tags: set[str] = field(default_factory=set)


def main(trace: Trace | None = None) -> str:
    trace = trace or Trace("signup")
    request = Signup("ada@example.com", "hunter2", "fr-FR", None,
                     datetime(2026, 12, 15, 9, 30), {"beta", "web"})
    trace.capture("received", request)
    for layer in middleware.LAYERS:
        request = layer(request)
        trace.capture(layer.__name__, request, source_file=layer)
    return trace.session_id


if __name__ == "__main__":
    print(f"Captured session {main()}")
