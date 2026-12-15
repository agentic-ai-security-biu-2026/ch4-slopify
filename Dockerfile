# One image for every role: slopify, the gateway, the replay runner, the compiler (compose.yaml).
FROM docker.io/library/python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime dependencies: exactly the pins in pyproject.toml, their one source of truth; no dev extras.
COPY pyproject.toml /tmp/deps/pyproject.toml
RUN python -c 'import tomllib; print("\n".join(tomllib.load(open("/tmp/deps/pyproject.toml", "rb"))["project"]["dependencies"]))' > /tmp/deps/requirements.txt \
    && pip install -r /tmp/deps/requirements.txt && rm -r /tmp/deps

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY clausewall clausewall
COPY slopify slopify
COPY agent agent
COPY policies policies
# The fictional lab engineers' Ed25519 keys (lab only, not secret): the scripted engineers of
# the demo sign their approvals with them (clausewall/signing.py).
COPY lab/keys lab/keys
COPY demo/probe.py demo/probe.py
# Editable, so slopify finds /app/policies and the `clausewall` command exists; no deps pulled.
RUN pip install --no-deps -e . \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin clausewall \
    && install -d -o clausewall -g clausewall \
        /var/lib/clausewall/audit /var/lib/clausewall/anchors /var/lib/clausewall/witness

USER 10001
CMD ["clausewall", "--help"]
