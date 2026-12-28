# Two servers, one quota

A client can make **five requests in any rolling ten seconds**. What happens when two API instances split the traffic evenly?

With a separate counter on each instance, the client could get ten slots. Here, both instances ask one Redis primary to make the decision. A Lua script removes old entries, checks the count and reserves a slot in one atomic operation.

| One local run | Result |
|---|---:|
| Requests to API A / API B | 50 / 50 |
| Allowed across both APIs | 5 |
| Rate limited across both APIs | 95 |
| First request from another client | 200 |
| Request while Redis was offline | 503 |

This is a correctness experiment. Timing and throughput depend on the machine running it.

## Run the experiment

Install Docker with Compose v2. In this directory run the following commands.

```sh
docker compose up --build --wait
docker compose exec -T api-a python demo.py
docker compose exec -T api-a python -m unittest discover -s tests -v
```

The [driver](demo.py) uses 16 workers to send 100 requests with the same client ID, alternating between ports 8001 and 8002. Each run uses a fresh ID. It exits with an error if the totals differ, the two instances are indistinguishable, a 429 lacks a valid retry delay or a second client cannot get a slot.

For a manual check, run this loop twice in quick succession. The sixth attempt should return HTTP 429. Check the `X-Instance` and `Retry-After` response headers.

```sh
for port in 8001 8002 8001; do
  curl -si -X POST "http://127.0.0.1:$port/check" -H 'X-Client-ID: reader'
  echo
done
```

Try the failure path, then clean up.

```sh
docker compose stop redis
curl -i -X POST http://127.0.0.1:8001/check -H 'X-Client-ID: reader'
docker compose down
```

## Where the decision happens

```mermaid
flowchart TD
    D["Client"] --> A["API A · 8001"]
    D --> B["API B · 8002"]
    A --> R["Redis primary"]
    B --> R
    R --> T["Remove expired entries"]
    T --> Q{"Five slots in use?"}
    Q -->|Yes| W["429 · Return wait time"]
    Q -->|No| S["200 · Record admission"]
```

The [HTTP endpoint](app.py) accepts a demo identity. The [Python client](limiter.py) gives each attempt a unique member ID. The [Lua script](limit.lua) gets the time from Redis in milliseconds, so both instances use one clock. Entries exactly ten seconds old leave the window.

Consider five admissions at seconds 0, 1, 2, 3 and 4. An attempt at second 9 must wait one second. At second 10 only the first slot is free. Rejecting a request never pushes that deadline back.

| Response | Meaning | Client action |
|---|---|---|
| 200 | One slot spent | Read the remaining count |
| 429 | All slots in use | Wait at least the returned retry interval before trying again |
| 422 | Missing or malformed client ID | Correct the request |
| 503 | Redis could not confirm admission | Back off. The outcome of a timeout can be ambiguous |

## Design trade-offs

- **Sliding log vs fixed counter.** A fixed counter can allow five requests just before a boundary and another five just after. The log avoids this burst at the cost of one sorted-set member per admission. Each client has at most five live members under this policy. Inactive keys expire.
- **Contention.** Redis serializes this short script. Inserting costs O(log n) and trimming costs O(log n + k) for n members and k removals. Large quotas increase memory use and can make cleanup expensive. A token bucket is worth considering when controlled bursts are acceptable.
- **Availability.** A single primary is a failure point. This API returns 503 when it cannot confirm a decision. The demo uses ephemeral storage, so restarting Redis clears quota history. Failover, eviction and clock changes can also affect enforcement.
- **Identity and retries.** The client controls the demo header and can change it. A real gateway should derive identity from authenticated context and bound key cardinality. A repeated HTTP request spends another slot. If a response is lost, the server may already have reserved one.

## Further reading

[Redis script execution](https://redis.io/docs/latest/develop/programmability/eval-intro/) · [Redis server time](https://redis.io/docs/latest/commands/time/) · [Sorted sets](https://redis.io/docs/latest/develop/data-types/sorted-sets/)
