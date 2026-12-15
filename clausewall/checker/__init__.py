"""A separate checker of what the backend reports (docs/REDTEAM.md, R10).

It runs the safety checks on a config from its own rule file, and probes an environment itself,
never through the backend's tool API. It signs each answer with its own Ed25519 key, bound to the
one gateway call it answers. The gateway takes ``passed`` and ``healthy`` from nowhere else."""
