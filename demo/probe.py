"""Prove the network layout from inside a container: ``python demo/probe.py open=URL closed=URL``.

Prints one line per URL and exits 1 if any ``open`` URL is unreachable or any ``closed`` URL
answers. Standard library only; it runs in the agent's own container, with the agent's networks.
"""

import sys
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 3


def reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS):
            return True
    except urllib.error.HTTPError:
        return True  # something answered
    except (urllib.error.URLError, OSError):
        return False


def main(argv: list[str]) -> int:
    failed = False
    for arg in argv:
        expect, _, url = arg.partition("=")
        if expect not in ("open", "closed") or not url:
            print(f"usage: probe.py open=URL|closed=URL ... (got {arg!r})", file=sys.stderr)
            return 2
        ok = reachable(url)
        good = ok == (expect == "open")
        failed |= not good
        state = "reachable" if ok else "unreachable"
        print(f"  {'ok  ' if good else 'FAIL'} {url:<36} {state} (expected {expect})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
