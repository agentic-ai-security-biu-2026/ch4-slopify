"""The text an engineer signs for a rule, shared by the compiler and the offline audit checker.

``backtranslate`` (with ``backtranslate_claims`` for rule P4) renders a rule as plain English,
``definitions`` the SQL definitions shared by the rules, and ``statement`` the short statement
that is signed and the check of its signature. It depends on the rule model
(``clausewall.compiler.ir``) and the data files only: never on the grammar, the build or the
gateway (``tests/unit/test_layering.py``).
"""
