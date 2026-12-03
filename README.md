# SignalForce for Magic

SignalForce finds NYC hospitality groups that are in a buying window for [Loyalist](https://www.loyalist.com), Magic's agentic guest CRM. It works from public data and ranks each group with a score you can trace back to the evidence.

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![License MIT](https://img.shields.io/badge/license-MIT-green)

Three choices shape what it does:

- **The account is the hospitality group, not the restaurant.** Liquor licences and health inspections are filed per venue. They are rolled up to the group that owns them.
- **Existing Loyalist customers are never prospects.** Known customers are labelled and taken out of the ranking. Their venues are used as fit examples.
- **Contacts are the group's decision-makers:** founders, partners and directors of operations. Restaurant floor staff are not contacts.

## How it works

```
 Public data            Resolve            Score               Act
 ───────────            ───────            ─────               ───
 NY SLA licences  ┐                      noisy-OR over       contacts (team page,
 DOHMH inspections├─▶ venues ─▶ groups ─▶ signals, with  ─▶   Hunter, Clay)
 Press (Exa)      │   (fuzzy match,       a trace per       drafts (grounded,
 Websites + stack │    NY registry)       group             judged; not sent)
 Culinary Agents* ┘
```

\* Optional and off by default.

1. **Ingest.** New and pending liquor licences from the NY State Liquor Authority, and first inspections from NYC DOHMH, both through Socrata.
2. **Resolve.** Match licences to inspections, build venues, and group venues under their owners. Licence companies are looked up in the NY corporate registry.
3. **Window.** Fit how long licence-to-opening takes, and estimate when each venue opens.
4. **Enrich.**
   - Find and verify each venue's website with Exa, falling back to Firecrawl. A site is accepted only when its phone number or address matches.
   - Crawl the site to detect its reservation and CRM stack.
   - Pull opening and people news from the press: Exa semantic search, then Claude extraction. A name that isn't in the article text is dropped.
5. **Score.** Each signal has a prior and a weight. They combine by noisy-OR: `p = 1 − ∏(1 − prior × weight)`.
   - The final priority is `p_window × (0.5 + 0.5 × fit) × relationship`.
   - Repeat evidence is folded: one opening counts once per venue, several articles about one venue count once, and caps apply per group.
   - Every score prints its trace.
6. **Contacts.** Firecrawl maps the group's site and finds the team page, Claude extracts names (with a fabrication guard), then Hunter verifies emails. A Clay webhook and CSV import are optional.
7. **Draft.** Each draft uses one angle backed by evidence: an opening, a people change, a platform switch, a relationship, or private events. A grounding check and an LLM judge review every draft. Nothing is sent.

Everything market-specific lives in one file, [`examples/magic-loyalist/hospitality.yaml`](examples/magic-loyalist/hospitality.yaml): signal priors, title patterns, caps, budgets and role priority.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
cp .env.example .env             # then fill in the keys you have
```

The public-data steps need no keys. Exa, Firecrawl, Anthropic and Hunter keys turn on websites, press, contacts and drafts. See [`.env.example`](.env.example).

## Running it

```bash
python -m scripts.hospitality.cli ingest-sla
python -m scripts.hospitality.cli ingest-dohmh
python -m scripts.hospitality.cli resolve
python -m scripts.hospitality.cli window
python -m scripts.hospitality.cli websites
python -m scripts.hospitality.cli crawl
python -m scripts.hospitality.cli press
python -m scripts.hospitality.cli score
python -m scripts.hospitality.cli contacts
python -m scripts.hospitality.cli draft
python -m scripts.hospitality.cli report
```

`python -m scripts.hospitality.cli --help` lists every command, including `lookalikes`, `registry`, `brief`, `recall` and `backtest`.

The local database goes to `data/magic/`, and reports and drafts go to `out/magic/`. Both are git-ignored because they contain detected customers and contact details.

## Tests

```bash
pytest --cov=scripts -q
ruff check .
```

The tests use synthetic fixtures only and make no network calls.

## Guardrails

- **Drafts only.** No email is sent from this repo.
- **Budgets.** Every paid API call is counted against a per-run budget, and a run stops when its budget runs out.
- **Polite fetching.** Public pages are fetched under robots.txt with a fixed delay. Nothing scrapes LinkedIn or gated apps.
- **Culinary Agents stays off.** The source is disabled in the committed config.

## License

MIT
