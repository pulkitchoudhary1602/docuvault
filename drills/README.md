# Failure drills

Each script breaks one part of `docker-compose.stack.yml` on purpose, watches what happens, and repairs
it. For what we expect and what we saw, see [docs/failure-drill.md](../docs/failure-drill.md).

## Running them

Start the stack and wait until all containers are healthy. Grafana is optional, but worth watching:

```powershell
docker compose -f docker-compose.stack.yml up -d
docker compose -f docker-compose.observability.yml -f docker-compose.observability.stack.yml up -d

.\drills\redis_stop.ps1
```

If Windows refuses to run scripts: `powershell -ExecutionPolicy Bypass -File drills\redis_stop.ps1`.

| Script | Breaks | Proves | Takes about |
| --- | --- | --- | --- |
| `redis_stop` | Stops Redis | The app works without it | 4 min |
| `redis_pause` | Redis hangs | Timeouts and the circuit breaker keep the app fast | 4 min |
| `worker_stop` | Stops the worker | Uploads wait in the queue, and none is lost | 3 min |
| `worker_kill_midprocess` | Kills the worker while it's working | The sweeper finds interrupted documents | 20 min, see below |
| `postgres_stop` | Stops Postgres | Clean errors, and recovery without a restart | 3 min |
| `postgres_pause` | Postgres hangs | Requests fail quickly instead of hanging | 3 min |
| `storage_stop` | Stops RustFS | Search and list don't need it | 3 min |
| `beat_stop` | Stops beat | What nobody notices at first | 7 min |
| `api_restart_under_load` | Restarts the API | How long users notice, and that WebSockets come back | 2 min |

Options: `-FailureSeconds` (how long it stays broken), `-RecoverySeconds` (how long to wait for recovery),
`-RequestsPerSecond` (5) and `-BaseUrl`. `worker_kill_midprocess` also has `-Documents` (6).

## What a drill does

1. Checks that everything is safe, and asks for confirmation.
2. Creates a few users and documents.
3. Sends 5 requests per second (searches, lists and download links) until the end.
4. Breaks the service. Every 5 seconds, it also tries each endpoint once (the "probes").
5. Repairs it, and measures the time until a whole round of probes works again.
6. Writes a report to `drills/results/`.

A request without an answer counts as a `timeout` after 20 seconds.

## The sweeper drill takes long

A document counts as stuck `DOCUMENT_STUCK_SECONDS` (15 minutes) after the worker started on it, and the
sweeper looks every `SWEEPER_INTERVAL_SECONDS` (1 minute). So `worker_kill_midprocess` takes at least 15
minutes: the app is just being careful. To see it faster, use shorter times, and restore the normal ones
afterwards. In the results, say which you used.

```powershell
docker compose -f docker-compose.stack.yml -f drills/docker-compose.fast-sweeper.yml up -d
.\drills\worker_kill_midprocess.ps1
docker compose -f docker-compose.stack.yml up -d
```

## Safety

- The scripts refuse to run unless the address is localhost, Docker runs on this computer, and the
  containers belong to the project `docuvault-stack`.
- They only stop, pause, kill or restart containers. Nothing is deleted.
- The service is repaired at the end, also after an error or Ctrl+C. But **closing the window** or
  turning off the computer prevents that. Then do it yourself, with the name of the service:

  ```powershell
  docker compose -f docker-compose.stack.yml unpause redis    # only after a pause
  docker compose -f docker-compose.stack.yml up -d
  ```

- The users and documents of the drills (`drill-...@example.com`) stay. Don't use a stack with data that
  you need.
- The reports contain no passwords, logins or download links.
- Run one drill at a time, and no load test meanwhile.
