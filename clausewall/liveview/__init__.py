"""A read-only live view of a Clausewall demo: ``python -m clausewall.liveview``.

Three panels for a projector, next to the terminal: the gateway's decisions as it writes them to
the audit log, Slopify's production state from its ``/state``, and whether the log is the one that
was recorded. The viewer is GET-only, binds to 127.0.0.1 by default and holds no secrets: it
recomputes the hash chain and checks what the separate witness signed, with the witness's public
key. It never has the receipt key, so the HMACs of the lines and anchors are left to ``clausewall
audit verify``. Everything read from the log or from Slopify is treated as untrusted data.
"""
