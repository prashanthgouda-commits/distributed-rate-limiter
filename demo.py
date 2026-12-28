"""Drive two live processes with one shared identity. Uses only the standard library."""
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

URLS = (os.getenv("API_A", "http://127.0.0.1:8001"),
        os.getenv("API_B", "http://127.0.0.1:8002"))


def attempt(index, client):
    request = Request(URLS[index % 2] + "/check", method="POST",
                      headers={"X-Client-ID": client})
    try:
        response = urlopen(request, timeout=4)
    except HTTPError as error:
        response = error
    with response:
        body = json.load(response)
        code = response.status
        if code not in (200, 429) or body["allowed"] != (code == 200):
            raise RuntimeError(f"Unexpected response {code} {body}")
        if code == 429 and int(response.headers.get("Retry-After", 0)) < 1:
            raise RuntimeError("Missing or invalid Retry-After")
        return response.headers["X-Instance"], code


def main():
    client = uuid4().hex
    start = monotonic()
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda n: attempt(n, client), range(100)))
    elapsed = monotonic() - start
    by_node = Counter(node for node, _ in results)
    by_status = Counter(code for _, code in results)
    print("Requests per instance", dict(by_node))
    print(f"Allowed {by_status[200]}   Limited {by_status[429]}   Elapsed {elapsed:.3f}s")
    if elapsed >= 10:
        raise SystemExit("Test spanned a full window. Run it again.")
    if sorted(by_node.values()) != [50, 50] or by_status != {200: 5, 429: 95}:
        raise SystemExit("Expected two instances sharing a single five-request quota")
    if attempt(0, uuid4().hex)[1] != 200:
        raise SystemExit("A second client should have its own quota")
    print("PASS  Two instances shared a quota. A second client had its own.")


if __name__ == "__main__":
    main()
