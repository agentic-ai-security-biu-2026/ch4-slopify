"""A read-only live view of a Clausewall demo: ``python -m clausewall.liveview``.

Three panels for a projector, next to the terminal: the gateway's decisions as it writes them to
the audit log, Slopify's production state from its ``/state``, and whether the log's hash chain
is intact. The viewer is GET-only, binds to 127.0.0.1 by default and holds no secrets: it never
has the receipt key, so it recomputes the hash chain only; ``clausewall audit verify`` checks the
HMAC signatures. Everything read from the log or from Slopify is treated as untrusted data.
"""
