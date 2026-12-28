# Distributed rate limiting with Redis and FastAPI

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/prashanthgouda-commits/distributed-rate-limiter?quickstart=1) · [Browser instructions](#run-in-your-browser) · [Local setup](#run-locally)

**If a customer gets five requests every ten seconds, should deploying a second server give them ten?**

This project enforces **five admissions per client in any rolling ten seconds**, even when requests land on different API instances. You can run both instances, send 100 requests, inspect the five records in Redis and disconnect Redis to see how the API behaves.

[Why this matters](#why-this-matters) · [Run it](#run-it) · [Follow one client](#follow-one-client) · [Inside Redis](#inside-redis) · [API reference](#api-reference) · [Failure lab](#failure-lab) · [Design choices](#design-choices) · [Tests](#tests) · [Troubleshooting](#troubleshooting)

## Why this matters

Imagine a reporting service that queues an expensive database export for every accepted request. A customer’s integration retries whenever it sees a slow response. The customer can fill the queue, increase wait times for everyone else and trigger more retries. Adding API servers can make the problem worse if the database is already the bottleneck.

Suppose the same customer sends 100 requests in under ten seconds. The load balancer sends 50 to each server.

| Policy | API A admits | API B admits | Jobs queued | Consequence |
|---|---:|---:|---:|---|
| No limit | 50 | 50 | 100 | All retries reach the queue |
| Five per API instance | 5 | 5 | 10 | The customer gets twice the intended allowance |
| Five shared across both | 3 | 2 | 5 | The total stays at five even if the split changes |

The 3/2 split is illustrative. Whichever instance arrives first can claim the next slot. With ten independent counters, the same client could get 50 slots. A shared decision keeps the policy independent of replica count.

**What the demo does.** `POST /check` represents the admission step before an export would be queued. A successful call consumes one slot. The demo stops there. It does not run exports, deduplicate jobs or guarantee a global database capacity limit. A thousand different clients can still consume 5,000 slots in ten seconds.

## Run it

### Run in your browser

1. [Open this lab in GitHub Codespaces](https://codespaces.new/prashanthgouda-commits/distributed-rate-limiter?quickstart=1) and sign in to GitHub. Choose **Create codespace** or resume your existing one. A two-core machine is enough for the demo.
2. Wait for the [dev container](.devcontainer/devcontainer.json) to build. It starts Redis and both API instances automatically. The first build downloads Docker images.
3. In VS Code for the web, choose **Terminal → New Terminal**. The repository is already open. Run this command.

```bash
docker compose exec -T api-a python demo.py
```

Look for **5 allowed, 95 limited** and a separate allowance for a second client. To call the API yourself, open the **Ports** tab, open the forwarded address for **8001** and append `/docs` to that address. Expand **POST /check**, choose **Try it out**, enter `reader` for `X-Client-ID` and click **Execute**. Repeat on port **8002** with the same ID. Both instances spend the same quota.

If a previous session left the stack stopped, run `docker compose up --build --wait`. If your codespace predates this configuration, save your work and create a fresh one from the current main branch. Skip the local setup and [follow one client](#follow-one-client) in the browser terminal.

**When finished**, [stop your codespace](https://github.com/codespaces) from its **…** menu. Closing a tab can leave compute running. Stopped environments still use storage. [Check included usage and costs](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces).

### Run locally

You need Git, Docker with Compose v2, and a terminal. The commands below work in Bash and zsh. Docker runs Python, the tests and Redis. Ports 8001 and 8002 must be free on your machine.

```bash
git clone https://github.com/prashanthgouda-commits/distributed-rate-limiter.git
cd distributed-rate-limiter
docker compose up --build --wait
docker compose ps
curl -sS http://127.0.0.1:8001/ready
curl -sS http://127.0.0.1:8002/ready
```

Expect both readiness checks to return `"ready":true`, one with instance `A` and one with `B`. Run the experiment from the same directory.

```bash
docker compose exec -T api-a python demo.py
```

A sample result from a local run is shown below. Elapsed time varies.

```text
Requests per instance {'A': 50, 'B': 50}
Allowed 5   Limited 95   Elapsed 0.111s
PASS  Two instances shared a quota. A second client had its own.
```

The [driver](demo.py) uses 16 worker threads, alternates between A and B, and generates a fresh client ID every run. It checks the HTTP status, the body’s `allowed` flag and the retry header on a rejection. It also sends a separate request from another client. If the burst spans a full window, the driver fails because more than five admissions could then be valid. Treat the elapsed time as a check on the experiment’s validity.

## Follow one client

Keep the containers running. Paste the whole block into one terminal. Requests 1, 3 and 5 go to A. Requests 2, 4 and 6 go to B.

```bash
client="reader-$(date +%s)"
for port in 8001 8002 8001 8002 8001 8002; do
  curl -si -X POST "http://127.0.0.1:$port/check" -H "X-Client-ID: $client"
  echo
done
```

Assuming the six calls finish within ten seconds, the first five consume the shared allowance. The sixth is rejected on B even though B itself has admitted only two.

| Attempt | Instance | HTTP | Remaining after the decision |
|---:|:---:|---:|---:|
| 1 | A | 200 | 4 |
| 2 | B | 200 | 3 |
| 3 | A | 200 | 2 |
| 4 | B | 200 | 1 |
| 5 | A | 200 | 0 |
| 6 | B | 429 | 0 |

Here are the relevant parts of two example responses. The wait depends on when the first request arrived.

```http
HTTP/1.1 200 OK
X-Instance: A
Content-Type: application/json

{"allowed":true,"remaining":4,"retry_ms":0}
```

```http
HTTP/1.1 429 Too Many Requests
X-Instance: B
Retry-After: 10
Content-Type: application/json

{"allowed":false,"remaining":0,"retry_ms":9780}
```

### Why does only one slot come back?

Imagine slower requests admitted at seconds **0, 1, 2, 3 and 4**. At second 9, a new request is rejected with a one-second wait. At second 10, only the admission at second 0 has expired. One request can now enter. A second request at the same instant has to wait until second 11.

The interval is `(now − 10 seconds, now]`. An event exactly ten seconds old is outside it. Rejected attempts never push the deadline forward. A retry delay estimates the next opening. Another request can take that slot first.

## Inside Redis

```mermaid
flowchart TD
    C["Client or demo driver"] --> A["FastAPI A · 8001"]
    C --> B["FastAPI B · 8002"]
    A --> R["Redis primary · one atomic script"]
    B --> R
    R --> P["Remove expired admissions"]
    P --> Q{"Five still active?"}
    Q -->|Yes| D["429 · Return wait time"]
    Q -->|No| W["Record admission and set expiry"]
    W --> S["200 · Return remaining slots"]
```

The diagram shows the healthy path. The driver chooses an instance directly, so you can reproduce the routing without a separate load balancer.

### A real race with one slot left

Suppose four requests have been admitted. API A reads the count and sees four. Before A writes anything, B also sees four. Both allow their requests and both record them. The final count is six. Putting the counter in Redis solves the sharing problem, but separate reads and writes still allow this race.

The [Lua script](limit.lua) runs the check and reservation as one atomic operation on a single Redis primary. If A gets the fifth slot, B sees five when its script starts. A client-side pipeline alone would only reduce network trips.

### The data model

[app.py](app.py) sets `quota=5` and `window_ms=10_000`. [limiter.py](limiter.py) builds a sorted-set key for the policy and client. For a client named `reader`, the key is `quota:v1:5:10000:reader`.

| Redis operation | Purpose |
|---|---|
| `TIME` | Use one server clock across both API instances, with millisecond precision in the script |
| `ZREMRANGEBYSCORE` | Remove entries at or before the inclusive cutoff `now_ms - window_ms` |
| `ZCARD` | Count the admissions left in the rolling window |
| `ZRANGE 0 0 WITHSCORES` | When full, find the oldest admission and compute `retry_ms = oldest_ms + window_ms - now_ms` |
| `ZADD` | When allowed, store a unique attempt ID with the admission timestamp as its score |
| `PEXPIRE` | Expire the entire key one window after the last admission so idle clients consume no lasting space |

Two requests can arrive in the same millisecond. Their scores can match because their unique IDs keep them distinct. Using the timestamp itself as the member would merge those requests and undercount traffic.

### Inspect the evidence

Run these commands together. They use a fresh client, make six attempts and read the key before it expires.

```bash
client="inspect-$(date +%s)"
key="quota:v1:5:10000:$client"
for port in 8001 8002 8001 8002 8001 8002; do
  curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
    "http://127.0.0.1:$port/check" -H "X-Client-ID: $client"
done
docker compose exec -T redis redis-cli ZCARD "$key"
docker compose exec -T redis redis-cli ZRANGE "$key" 0 -1 WITHSCORES
docker compose exec -T redis redis-cli PTTL "$key"
sleep 11
docker compose exec -T redis redis-cli ZCARD "$key"
```

Expect five `200` responses followed by `429`. The first count is `5`. The range shows five ID and timestamp pairs. The TTL is the time until the **whole key** expires in milliseconds. The final count is `0`. The first slot can become available earlier than the key expiry because the earliest and latest admissions can be seconds apart.

## API reference

Once the stack is running, open [the local API docs](http://127.0.0.1:8001/docs) or use the forwarded port address with `/docs` in Codespaces. Both instances expose the same routes.

| Request | Result | What a caller should do |
|---|---|---|
| `GET /ready` | `200` if Redis responds to a ping, otherwise `503` | Use for readiness. It consumes no slot |
| `POST /check` with a valid `X-Client-ID` | `200` when admitted | Proceed with the protected operation once |
| Same request when full | `429` with `Retry-After` | Wait at least that many seconds, add jitter and limit retries |
| Missing or malformed ID | `422` | Fix the header before retrying |
| Redis error during a check | `503` | Back off. The service cannot confirm whether a slot was spent |

`POST /check` requires no body. Client IDs are case sensitive and must contain 1–64 ASCII letters, digits, underscores or hyphens. The demo trusts that header so you can simulate clients. Derive the ID from authenticated context before using a policy like this at a real gateway.

For a quota decision, `remaining` is the number of unspent slots immediately after the script ran. Concurrent traffic can change that value before the response arrives. The response body gives `retry_ms` in milliseconds. The `Retry-After` header rounds up to whole seconds. `X-Instance` identifies the responding process.

## Failure lab

### Check input validation

```bash
curl -i -X POST http://127.0.0.1:8001/check
```

A missing client ID returns `422` before the limiter runs. A shared fallback ID would make unrelated anonymous clients consume the same quota.

### Disconnect Redis

```bash
docker compose stop redis
curl -i http://127.0.0.1:8001/ready
curl -i -X POST http://127.0.0.1:8002/check -H 'X-Client-ID: reader'
docker compose up -d --wait
docker compose exec -T api-a python demo.py
```

Both calls should return `503` during the outage. The check returns `{"error":"quota store unavailable"}`. After Redis restarts, the demo should pass again. This Compose setup disables Redis persistence. A restart loses previous admissions and clients can receive fresh quotas.

The example **fails closed** because an overloaded export service may be expensive to recover. For a low-cost read endpoint, a small local fallback allowance may be an acceptable compromise. That fallback can multiply across replicas. Document the maximum exposure before choosing it.

### What if Redis accepted a request but the reply was lost?

A timeout can happen after Redis has recorded the admission. The client library disables automatic retries for this operation. A new HTTP attempt gets a new ID and can spend another slot. For a real export, give the business operation an idempotency key and enforce uniqueness when creating the job. Quota enforcement alone cannot prevent duplicate jobs.

## Design choices

| Algorithm | State per active client | When to use it | What you give up |
|---|---|---|---|
| Fixed window | One counter per active bucket | Simple calendar-based limits | Five calls at 9.99 s and five at 10.01 s can all pass a ten-second boundary |
| Sliding window log, used here | One member per active admission | Strict rolling quotas with modest limits | More memory and cleanup work |
| Sliding window counter | A small number of buckets | Large quotas where estimates are acceptable | Accuracy depends on how requests were distributed within buckets |
| Token bucket | Token balance and refill time | Bursts with a controlled long-run average | A bucket of five refilling at one token every two seconds can admit a sixth request at second 2 |

### How far does it scale?

For a client with `n` active admissions, a sorted-set insert costs `O(log n)` and trimming `k` old members costs `O(log n + k)`. The script keeps at most five admissions per client under this policy. With 100,000 clients at the limit, that is 500,000 members plus key and data-structure overhead. Measure actual memory with realistic IDs and traffic.

Adding API instances increases HTTP capacity. They still share Redis. A busy client sends all its traffic, including rejections, to one key. Splitting different clients across shards helps distribute load, but a single hot key still belongs to one shard. Scripts block other work on that Redis server while they execute, so keep the per-request work bounded.

### Before a production rollout

- **Protect the downstream service.** Add queue limits, concurrency controls or a global capacity budget. A per-client limit alone cannot bound aggregate work.
- **Define the policy scope.** Decide whether a slot belongs to a user, tenant, route or combination. Bound the number of distinct keys. Never trust an arbitrary public header as an identity.
- **Plan policy changes.** The quota and window are part of the key. Editing `app.py` starts a new bucket. During a mixed-version rollout, old and new policies can both admit requests. Coordinate cutovers and update the expected counts in `demo.py`.
- **Set a failure budget.** Eviction, clock changes, lost writes during failover or a restart can affect enforcement. The single-primary demo makes no cross-region or failover guarantee.
- **Measure user impact.** Track admitted, limited and unavailable requests separately, along with Redis latency, memory, evictions, queue depth and job wait time. Avoid per-client metric labels that grow without bound.

## Tests

```bash
docker compose exec -T api-a python -m unittest discover -s tests -v
docker compose exec -T api-a python demo.py
```

| Check | Regression it catches |
|---|---|
| Rejections and client isolation | A denied attempt consumes a slot or another client loses its own allowance |
| 100 concurrent direct checks | Simultaneous requests spend the same last slot |
| Staggered timestamps | The window clears all admissions together instead of expiring the oldest |
| Idle expiry | Keys remain after the final admission ages out |
| Invalid policy | A zero or negative window or limit reaches Redis |
| Two-process HTTP demo | Replicas drift onto separate counters, return the wrong status or omit retry guidance |

The first five checks live in [tests/test_limiter.py](tests/test_limiter.py). The last is [demo.py](demo.py). The [workflow](.github/workflows/test.yml) runs both on pushes and pull requests. [View GitHub Actions results](https://github.com/prashanthgouda-commits/distributed-rate-limiter/actions). The outage and missing-header experiments above are manual checks.

## Troubleshooting

| Symptom | First check |
|---|---|
| Docker cannot connect | Start Docker Desktop or the Docker daemon, then run `docker compose version` |
| Port 8001 or 8002 is occupied | Change the host-side port in [compose.yaml](compose.yaml) and the corresponding curl URLs. Keep the internal port at 8000 |
| API stays unhealthy | Run `docker compose ps` and `docker compose logs --tail=60 redis api-a api-b` |
| Redis shows zero members | Repeat the inspection block before the ten-second expiry and keep the same shell variables |
| You see more admissions than expected | Check that all requests use the same ID and policy, both instances use the same Redis database, and the burst took less than ten seconds |
| Code changes are missing | Rebuild with `docker compose up --build --wait`. The [Dockerfile](Dockerfile) copies source into the image |

When finished, remove the local demo containers and network.

```bash
docker compose down
```

### Reference material

[Redis script execution](https://redis.io/docs/latest/develop/programmability/eval-intro/) · [Redis server time](https://redis.io/docs/latest/commands/time/) · [Sorted-set insertion](https://redis.io/docs/latest/commands/zadd/) · [Range removal](https://redis.io/docs/latest/commands/zremrangebyscore/) · [HTTP 429](https://www.rfc-editor.org/rfc/rfc6585#section-4)
