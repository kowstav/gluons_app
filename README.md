# Gluons

**Run a business from the chat assistant you already use.**

Type `@gluons build me an online tshirt store` in ChatGPT, Claude or Gemini. Gluons asks a few expert
questions, works out with you which decisions are yours and which it can take on, connects your services
once and sets the business up. After that you watch it from three simple pages, and you change anything
advanced by asking in chat.

[![Watch the 44-second film](demo_video/poster.jpg)](demo_video/gluons-demo.mp4)

**[Watch the film](demo_video/gluons-demo.mp4)** · [Show it to an investor](docs/DEMO.md) · [Add it to ChatGPT, Claude or Gemini](docs/ASSISTANT_SETUP.md)

## The problem

Starting and running a small online business means stitching together a storefront, a print partner,
payments, shipping, returns and marketing. Each tool has its own dashboard, menus and settings. First-time
founders don't know which decisions matter, and experienced ones lose hours a week to busywork. AI
assistants can explain all of this, but they can't safely do it: they don't hold the accounts, the rules
or the audit trail.

## The product

| In the chat | In the Gluons app |
|---|---|
| `@gluons` plus a goal, in any assistant | **Live**: what's running, this week's work, latest activity |
| A few expert questions with quick choices | **Feed**: updates written like social posts, and the rare "needs you" decision inline |
| A clear split: what you decide, what you do, what Gluons handles | **You**: profile, connected services and assistants |
| One sheet to connect every service | Advanced settings stay one row away. Most of the time you just ask in chat |

The mobile design and screens are in the [design notes](docs/DESIGN.md).

## How it works

```
 Chat assistant (ChatGPT, Claude, Gemini)
        │  MCP tools: match_business_goal → start_business_discovery → answer_business_discovery
        │             → get_owner_fit_questions → assess_owner_fit → materialize_business_blueprint
        ▼
 Gluons control plane (FastAPI, PostgreSQL with forced row-level security)
   • Expert knowledge: 14 business types, server-ordered question chains, 45 skill contracts
   • Owner fit: a deterministic split of the 30-day plan into Gluons / you decide / you do
   • Policy gateway: every external action needs a signed owner policy, a budget and a readback
   • Durable worker: shadow trials first, then supervised runs with independent verification
        ▼
 Providers: Printful, Printify, Shopify, Etsy, Stripe, Shippo, Klaviyo, Loop Returns and more
```

Three rules make it safe to let an assistant run a business:

1. **The assistant never holds authority.** It relays Gluons' questions and cards. Permissions, money and
   success are decided by server-side policy, never by a model.
2. **Connecting an account grants nothing.** Acting needs a signed owner policy with a spending limit, and
   every automation starts as a trial, where it shows what it would do and sends nothing.
3. **Only a matching readback counts as done.** A provider's "success" response isn't proof. Gluons reads
   the result back independently before it marks an action verified.

## See it in one command

```bash
python -m venv .venv && .venv/bin/python -m pip install -c requirements.lock -e "apps/api[dev,dev-postgres,mcp,optimization,documents]"
npm ci --prefix apps/web
.venv/bin/python scripts/demo.py
```

Open http://localhost:3000/login in a phone-sized window, tap **Open the Northline Tees demo**, and send
`@gluons build me an online tshirt store`. Then try `@gluons build me an ecom brand`.

To use it inside a real assistant, give the demo a temporary public address and add that address as a plugin:

```bash
.venv/bin/python scripts/public_demo.py --cloudflared /path/to/cloudflared
```

The demo is a fictional t-shirt brand built through the real code paths: real discovery questions, the real
owner-fit split, offline provider simulators and shadow trials. The chat around the Gluons cards is a
scripted stand-in for a host assistant, and the page says so. Nothing real is contacted. Every connection is
labelled as a simulator. On Windows, use `.venv/Scripts/python.exe`.

## What's real today

| Area | Status |
|---|---|
| Control plane, auth, tenant isolation, audit, budgets, approvals | Built and tested against real PostgreSQL as the restricted role |
| Plugin for assistants (MCP) | Built; 82 tools with tested contracts; connected to ChatGPT on the web once, by the owner, on November 27, 2026. Claude and Gemini not yet tried by a person |
| Business discovery, goal matching, owner-fit split, blueprints | Built and tested |
| Provider connectors (about 20) | Built with offline simulators; each needs its own sandbox proof before live use |
| ERPNext order flow | Verified against a disposable upstream ERPNext sandbox with independent readback |
| Gmail intake | OAuth flow built; live mailbox consent still to be completed |
| iPhone, iPad and Mac app | Built, and tested on a Mac and on simulated iPhones and iPads in GitHub; not yet signed or run on a physical iPhone |
| Hosting | Terraform for Google Cloud; staging runs scanned images in short approved windows |

Provider-double and simulator tests are labelled as such. See the [verification ledger](docs/execution/06_VERIFICATION_AND_RELEASE.md),
[implementation status](docs/IMPLEMENTATION_STATUS.md) and [deployment status](docs/DEPLOYMENT_STATUS.md).

## Repository

| Path | What it holds |
|---|---|
| `apps/api/` | FastAPI modular monolith, durable worker and MCP server |
| `apps/web/` | Next.js app: Live, Feed, You, the chat demo at `/try`, and advanced pages |
| `apps/apple/` | Native iPhone, iPad and Mac app. [How to run, test and release it](docs/runbooks/apple_apps.md) |
| `demo_video/` | The film and its source, drawn from the product's own screens |
| `apps/sandbox_erp/` | Labelled ERP simulator with a Frappe-compatible REST subset |
| `packages/business_archetypes/`, `packages/question_chains/` | Expert knowledge for each business type |
| `packages/skills/` | Executable skill contracts and evaluations |
| `packages/assistant_guides/` | Instructions assistants read through MCP |
| `infra/terraform/` | Google Cloud environments |
| `gluons_blueprint/` | The original product specification (read-only) |

## Verify

```bash
cd apps/api && PYTHONPATH=tests ../../.venv/bin/python -m pytest
.venv/bin/python -m ruff check apps/api
.venv/bin/python scripts/check_traceability.py
npm run build --prefix apps/web
cd apps/web && npx playwright test
apps/apple/scripts/test.sh   # on a Mac with Xcode
```

Browser tests start an isolated API and PostgreSQL. The `iphone` project walks the full investor tour and
saves screenshots to `apps/web/mvp-screens/`; GitHub keeps them as the `mvp-screens` artifact of each CI run.
GitHub also builds and scans all three container images on every release.

[What this release supports](docs/SUPPORTED.md), the [owner's guide](docs/OWNER_GUIDE.md), the [support guide](docs/runbooks/SUPPORT_GUIDE.md),
the [targets and load test](docs/runbooks/TARGETS.md) and the [threat model](docs/security/THREAT_MODEL.md) cover running it.

Read [assistant setup](docs/ASSISTANT_SETUP.md), [account connections](docs/ACCOUNT_CONNECTIONS.md) and
[external dependencies](docs/EXTERNAL_DEPENDENCIES.md) before enabling real provider actions. Gmail and
model providers need your own credentials. Never paste credentials into chat.
