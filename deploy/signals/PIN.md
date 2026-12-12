# Signals DPG — pinned upstream version

| | |
|---|---|
| Upstream | https://github.com/Blue-Dots-Economy/Signals-DPG |
| Pinned commit | `a32ac2d16e0737e8e11ca01905866db4eb1a7de5` (2026-06-13) |
| Local checkout | `/home/claudeuser/Yash/signals-dpg`, branch `transport-sahayak-pin` (no local modifications) |

```bash
git clone https://github.com/Blue-Dots-Economy/Signals-DPG.git ../signals-dpg
git -C ../signals-dpg checkout -b transport-sahayak-pin a32ac2d16e0737e8e11ca01905866db4eb1a7de5
```

## Why this commit and not upstream HEAD

Every upstream commit from `c7467589` (2026-06-18) onward rejects at boot any
item schema that does not declare exactly one `"location": "primary"` field
("item schema must declare exactly one "location": "primary" field"). The
`road_safety` contract (`signals/road_safety.network.json`) was authored against
the earlier semantics and is preserved byte-for-byte in meaning — changing it
would change the DPG contract the rest of the network relies on, so we pin the
last compatible upstream commit instead of editing the contract. Upgrading
requires a deliberate contract migration (add a primary location field to every
item schema, re-validate, re-bootstrap).

## Railway-era patches — not needed here

The earlier Railway deployment carried uncommitted patches in the Signals
checkout (`railway.json`, a bundled copy of the contract under
`examples/schemas/road_safety/`, and removal of BuildKit `--mount=type=cache`
lines that Railway's builder rejected). None are needed self-hosted:

* the image is built with the stock `apps/api/Dockerfile` (Docker BuildKit
  supports cache mounts);
* the contract is bind-mounted read-only from THIS repo
  (`signals/road_safety.network.json` → `/app/network/road_safety.network.json`,
  `NETWORK_CONFIG_LOCAL_FILE`), so there is a single copy to keep in sync;
* the database schema is applied by the one-shot `signals-migrate` service
  (`psql -f apps/api/db/postgres/schema.sql`, idempotent) instead of
  `drizzle-kit push` (which needs an interactive TTY).

All deployment configuration lives in this repository (`deploy/`), so the
upstream checkout stays pristine and nothing is pushed upstream.

## Known limitation of this version

Its inter-instance endpoint `POST /api/v1/network/action/perform` has no peer
authentication. It is safe here only because `signals-api` sits on the
`transport-sahayak-internal` Docker network (no published port, no internet
route). Never publish port 2742.
