#!/usr/bin/env bash
# Kept research spike (cedarpy behaviour, answered before the build): not part of the product.
# Usage: PY=/path/to/venv/bin/python ./run_all.sh   (venv: pip install -r requirements.txt)
set -u
cd "$(dirname "$0")"
PY="${PY:-python3}"
rc=0
for f in q1_install_api.py q2_ids_annotations.py q3_datetime.py q4_schema.py q5_two_approvers.py \
         q6_fail_open.py q7_freeze_tz.py q8_latency.py; do
  echo "=== $f"; "$PY" "$f" | grep -E '^\[(PASS|FAIL)\]|^ALL PASS|^FAILURES|us$' || rc=1
done
exit $rc
