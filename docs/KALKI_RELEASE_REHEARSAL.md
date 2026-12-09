# Loopback release and rollback rehearsal

Acceptance: a candidate, the previous build, and the restored candidate must
agree on the same synthetic SQLite receipts. A saved result replays under the
original ID with exactly one save event; an interrupted result retains its
ID, needs reconciliation, and is never rerun. Neither receipt proves delivery.
A fresh result saved during rollback must still be readable after restore.

Run from the candidate checkout, with dependencies installed and a separate
clean checkout of the trusted previous revision:

```sh
git worktree add --detach /tmp/kalki-previous <previous-commit>
python -m scripts.rehearse_release_rollback /tmp/kalki-previous
python -m scripts.probe_mcp_fixture
npm --prefix frontend test
npm --prefix frontend run build
python -m pytest -q
# Optional: real 360px browser, with Playwright and Chromium installed
node scripts/check_small_screen_reconnect.mjs
```

The rehearsal uses three sequential processes bound to ephemeral loopback
ports, one disposable database, a generated bearer token, and a synthetic
deadline failpoint only in the first process. It does not use a live DB,
hosted models, live providers, deployment credentials, or production rollback.
Use only trusted local source checkouts. This checks the receipt schema
for this pair, not arbitrary schema migrations, production restore, or Android.

## Read-only MCP probe gate

The disposable stdio probe must verify that the published tool list is exactly
the four read-only capabilities, with no duplicate names or unexamined page.
Fail before dispatch if the list or search input contract differs. Then verify
search result and provenance against the fixture. This verifies the visible
tool surface of the fixture process, not filesystem immutability, runtime
provider authorization, or MCP readiness in deployed environments.
