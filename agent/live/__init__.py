"""Live-model evaluation: a real model drives the ops agent, through the gateway or without it.

Entry point: ``python -m agent.live.eval`` (see ``agent/live/eval.py``). Only
``clausewall/llm/claude_model.py`` imports the ``anthropic`` SDK (optional extra ``live``).
"""
