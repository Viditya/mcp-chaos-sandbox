# HTTP liveness and baseline readiness

- Keep `GET /health` backward compatible as liveness. It does not answer whether the backend can serve stateful requests.
- `GET /ready` returns 200 only when the HTTP lifespan has initialized its local services, the bearer token passes the same configuration check used by protected routes, and a bounded read-only SQLite query confirms the baseline schema is readable. Otherwise return 503 with fixed status labels. Never disclose the token, database path, underlying errors, or row data. Do not create a database or attempt a write.
- Graph memory reports only whether startup initialized it, never ongoing reachability; it is not part of this baseline. MCP is a separate stdio process, not checked by HTTP. This probe also does not establish disk writability, external delivery, or production readiness.
- Existing Docker liveness probes are unchanged. Route traffic using readiness only after checking its behavior in the intended deployment.
