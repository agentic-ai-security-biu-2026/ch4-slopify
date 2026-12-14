"""A second reader for rule P4 (experiment, not wired into the gateway).

A small third-party model reads a status post and EXTRACTS the claims it asserts, as claim ids of
the signed table (``policies/claims.yaml``) with the environments and engineers each is about. It
never allows anything: the code checks every extracted claim against the same evidence with the
same backing rules as the word matcher (``gateway.claims.stated_claim_backed``), and the final
unbacked set is the code's unbacked set united with the reader's. A failed or invalid reading
falls back to the code's verdict, so a post the code refuses always stays refused.

Modules: ``prompt`` (pure prompt builder), ``parse`` (strict response validator), ``merge`` (the
union and the fallback), ``client`` (OpenAI-compatible HTTP client with a response cache and a
spend cap), ``corpus`` (the labelled posts), ``evaluate`` (the command), ``report``.
"""
