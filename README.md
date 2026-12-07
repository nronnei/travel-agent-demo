# Travel Agent

TypeScript monorepo: a Chakra UI v3 frontend and a NestJS (Fastify) API on Node 26, plus
the same travel agent built three ways (Inkeep, Parlant, LangGraph) for comparing agent
frameworks. It runs on the tilt-workspace k3d cluster.

```
apps/api          NestJS 12 + @nestjs/platform-fastify   → /api/*
apps/web          Vite 8 + React 19 + Chakra UI v3       → /
apps/agents       Inkeep project/agent definitions
apps/parlant      the agent on Parlant (Python)
apps/langgraph    the agent on LangGraph.js
packages/shared   zod schemas + types used by both apps
deploy/helm       Helm chart, plus values for the workspace's tilt-postgres
```

npm workspaces link the packages; Turborepo orchestrates tasks and prunes the repo
for Docker builds.

## Setup

1. Clone tilt-workspace next to this repo (`../tilt-workspace`), and run
   `make -C ../tilt-workspace tools` once.
2. `mise install && npm install`
3. `aws sso login --profile workload-dev`

## Running it

```sh
make up BACKEND=langgraph       # inkeep (default), parlant or langgraph
```

This runs the workspace Tilt with this app and the lgtm stack (Grafana), in your
`tilt-<user>` namespace. It needs the AWS VPN on, since charts and images come from Harbor.
Add other workspace apps to the same session with `APPS="fraud-platform ..."`.

- **Switch backends** while it runs: `make switch BACKEND=parlant`. Tilt reloads and
  removes the old backend's workloads; its data stays.
- **Stop** with Ctrl-C. **Start this app's data over** with `make wipe` (Tilt stopped).
- **Don't run `make down`** unless you mean it: it deletes the whole k3d cluster, every
  workspace app's data included. `tilt down` deletes the whole namespace.

| What                                                                    | URL                                          |
| :---------------------------------------------------------------------- | :------------------------------------------- |
| Tilt UI                                                                 | http://localhost:10350                       |
| App                                                                     | http://localhost:3810                        |
| API health                                                              | http://localhost:3800/api/health             |
| Postgres (`psql -h localhost -p 3820 -U postgres`, password `postgres`) | localhost:3820                               |
| Parlant / LangGraph (when selected)                                     | http://localhost:3830, http://localhost:3840 |
| Inkeep API / manage UI (when selected)                                  | http://localhost:3850, http://localhost:3860 |
| Grafana (cost dashboard: "Travel agent: cost by backend")               | http://localhost:3200                        |

The Tilt setup lives in `../tilt-workspace/tiltfiles/agent-framework-demo`. Edits under
`src/` sync into the running pods; dependency changes rebuild the image.
`docs/observability.md` covers telemetry, `docs/agent-frameworks.md` the backends.

**If pods hang after a Podman restart**: the k3d registry and the cluster's Service
routing don't always come back. Run `podman start k3d-localdev`, then
`k3d cluster stop localdev && k3d cluster start localdev`.

## Configuration

Config is declared in [`fnox.toml`](./fnox.toml) and resolved by [fnox](https://fnox.jdx.dev/)
through your SSO session: vendor keys from Secrets Manager (`snappt/localdev/agent-framework-demo`),
model and effort settings from SSM (`/snappt/localdev/agent-framework-demo/`), and local
wiring as plain defaults. Personal overrides go in the gitignored `fnox.local.toml`
(start from `fnox.local.toml.example`).

| Task                                                        | Command                                                           |
| :---------------------------------------------------------- | :---------------------------------------------------------------- |
| See what's set                                              | `make config-show`                                                |
| Create the secret and parameters (once, needs write access) | `make config-create TILT_FNOX_PROFILE=<profile>`                  |
| Change keys or parameters                                   | `make config-update KEYS="TAVILY_API_KEY LANGGRAPH_INTAKE_MODEL"` |
| Delete them                                                 | `make config-delete`                                              |
| `.env` for docker compose or `npm run dev`                  | `make env`                                                        |

## Local development on the host

```sh
make env        # once, and after config changes
npm run dev     # shared (tsc --watch), api on :3000, web on :5173
```

Vite proxies `/api` to the API, so the browser only ever talks to one origin. Host ports
don't clash with the cluster's. Other tasks run across every workspace through Turbo:
`npm run build`, `lint`, `typecheck`, `test`. Use `npm run test:e2e -w @travel-agent/api`
for API e2e tests.

## Chat agent (Inkeep)

The same agent is also built on Parlant (`apps/parlant`) and LangGraph.js
(`apps/langgraph`), for comparison; the API's `CHAT_BACKEND` picks one. See
[docs/agent-frameworks.md](docs/agent-frameworks.md).

The chat panel is backed by a self-hosted [Inkeep](https://github.com/inkeep/agents)
agent. The browser posts to `/api/chat`; the Nest API forwards it to Inkeep's run API
with a server-side secret and streams the reply back (Vercel AI SDK `useChat` format).

```
apps/agents       Inkeep project/agent definitions (@inkeep/agents-sdk), pushed with the CLI
apps/api/src/chat /api/chat proxy → Inkeep /run/api/chat
docker-compose    inkeep-* services: agents API (:3002), visual builder (:3001), Postgres,
                  Doltgres, SpiceDB
```

On the host, outside the cluster:

```sh
make env                                      # .env from fnox plus generated Inkeep secrets
docker compose up -d inkeep-agents-manage-ui  # Inkeep stack + its dependencies
npm run push -w @travel-agent/agents          # load the agent into Inkeep
npm run dev
```

Re-run the push after editing anything under `apps/agents/src`. The visual builder at
http://localhost:3001 (credentials in `.env`) shows the agent and conversation traces.
The `@inkeep/*` packages are pinned to the image version (`INKEEP_VERSION`, 0.80.4), and
a root `overrides` entry keeps them on zod 4.5, since zod 4.6 breaks Inkeep 0.80.

## Database

In the cluster, the app uses one plain Postgres, `travel-agent-db` (the workspace's
tilt-postgres chart, values in `deploy/helm/tilt-postgres-values.yaml`). Its init SQL gives
each service its own database and role; each role's password is `<role>-local`, and
connections are plain text, so this setup is local-only.

| Database            | Used by                                        |
| :------------------ | :--------------------------------------------- |
| `api`               | the API: one schema per area (`intake` so far) |
| `langgraph`         | LangGraph checkpoints                          |
| `parlant`           | Parlant sessions and customers                 |
| `inkeep`, `spicedb` | Inkeep's run DB and SpiceDB's datastore        |

- **Schema changes (API):** edit `apps/api/src/database/schema/`, then
  `npm run db:generate -w @travel-agent/api`. The API applies migrations at
  startup. See `apps/api/src/database/README.md`.
- **On the host** (`npm run dev`), nothing needs Postgres: without `DATABASE_URL` the
  API keeps intake in memory, LangGraph uses SQLite and Parlant its local store.
- Intake records are deleted after 7 days with no activity (`INTAKE_RETENTION_DAYS`).
  LangGraph checkpoints and Parlant sessions have no retention yet.

## Containers

Each app has a multi-stage Dockerfile, built from the repo root:

- `dev`: runs the watchers; used by Tilt
- `runtime`: production image (`node:26-alpine` for the API, `nginx-unprivileged` for web)

```sh
make env
docker compose up --build     # production images: API on :4500, web on :4510
```
