# One image for every role: slopify, the gateway, the replay runner, the compiler (compose.yaml).
FROM docker.io/library/python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime dependencies at the versions the test suite runs against; no dev extras.
RUN pip install cedarpy==4.12.2 pydantic==2.14.4 PyYAML==6.0.4 jsonschema==4.26.0

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY clausewall clausewall
COPY slopify slopify
COPY agent agent
COPY policies policies
COPY demo/probe.py demo/probe.py
# Editable, so slopify finds /app/policies and the `clausewall` command exists; no deps pulled.
RUN pip install --no-deps -e . \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin clausewall \
    && install -d -o clausewall -g clausewall /var/lib/clausewall/audit

USER 10001
CMD ["clausewall", "--help"]
