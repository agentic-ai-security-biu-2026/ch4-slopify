"""`clausewall suggest`: a language model PROPOSES a controlled-English rule; it never decides.

The model rewrites a sentence (any language, or free English) into one of the grammar's shapes.
Every proposal goes through the real compiler (``split_clauses`` then ``build.parse``, as
``clausewall compile`` does for one bullet) and is shown only if the grammar accepts it, with
the compiler's own back-translation. Nothing is written: not the runbook, not a sign-off, not a
bundle. A proposal is enforced only once a person adds it to the runbook and an engineer signs
its back-translation, like any other rule. A prompt injection in the sentence can therefore only
produce a proposal, which must still pass the grammar and a human sign-off.
"""
