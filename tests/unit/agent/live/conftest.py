"""The Claude adapter's tests need the SDK from the ``live`` extra (``make setup-live``); without
it they are not collected, and everything else here still runs."""

import importlib.util

collect_ignore = [] if importlib.util.find_spec("anthropic") else ["test_claude_model.py"]
