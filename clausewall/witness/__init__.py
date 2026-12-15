"""A separate witness for the audit log (docs/REDTEAM.md, R7).

The witness runs on another host, with its own Ed25519 key and its own append-only store. The
gateway sends it every checkpoint before an allowed side effect runs. Rolling back the gateway's
log and its anchors together then disagrees with what the witness signed."""
