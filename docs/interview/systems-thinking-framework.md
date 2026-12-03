# Systems thinking framework (for Magic interviews)

Summarised in our own words from "The rise of systems thinking" (GTM Engineering newsletter,
Dec 1 2026). Use this lens for every answer in Magic interviews.

## The core move

- **Task thinking** asks "why did this deal slip?"
- **Systems thinking** asks "what about how we work makes deals slip?"
- Look at the machine, not the output. Zoom out one level, then name the five building blocks.
- Why it matters now: AI made execution cheap. Agents fail in ways people don't, and their
  errors compound at machine speed. Without systems thinking you get risk and wasted money.

## The five building blocks (Donella Meadows)

| Block | Meaning | In GTM | Don't | Do |
| --- | --- | --- | --- | --- |
| Stock | What accumulates: water in a bathtub, money, trust, inventory | The TAM: untouched accounts | Blast the whole TAM with one sequence | Treat untouched accounts as a budget; spend the best-fit segments first |
| Flow | What fills or drains a stock. Stocks change slowly | The funnel | Report one blended lead-to-won rate | Measure each leak on its own; fix the biggest first |
| Balancing loop | Pushes toward a goal, like a thermostat | The outbound engine | Run outbound as a one-way pipe from list to inbox | Feed closed-won and closed-lost reasons back into targeting monthly |
| Reinforcing loop | Amplifies change either way: compound interest, viral growth, a bank run | Deliverability | Answer falling replies by sending more | Cut volume, fix list quality and domain health, then scale back up |
| Delay | Gap between action and effect; causes oscillation and overshoot | Changing the ICP | Judge an ICP change on week-one meetings | Decide up front when to judge it; watch a leading indicator until then |

## The Beer Game lesson

MIT's supply-chain game: orders and deliveries each take weeks, and only the retailer sees
real demand. Players over-order because they ignore what's already in the pipeline, which
creates the bullwhip effect. The lesson: count what's in transit, respect delays, and don't
overreact to the latest number.

## How SignalForce maps onto it

- **Stocks:** about 1,400 cold NYC groups (spend by rank, customers removed); sender reputation
  (never guess emails; Hunter only above a confidence floor); the evidence store (daily snapshots).
- **Flows:** new licences, hires and openings in daily; contacted to replied to meeting to won
  out, with coverage counted per step (website, person, email, draft).
- **Balancing loops:** the learning loop (weights in config, a trace per score, evidence IDs per
  draft sentence); budgets per run; data-quality checks such as `is_renewal`.
- **Reinforcing loop:** deliverability. The fix for falling replies is less volume and a cleaner list.
- **Delays:** licence to opening is about 9 to 10 months (Kaplan-Meier curve); signal half-lives;
  first email to revenue takes months, so judge on positive replies.

## Answering any interview question with it

1. Restate the problem one level up: what about the system produces this result?
2. Name the stock that matters and what drains it.
3. Find the leak: which flow step loses the most?
4. Name the loop: is it reinforcing (spiralling) or balancing (missing its feedback)?
5. Name the delay: when will we know, and what leading indicator do we watch until then?
6. Propose the smallest change to the system, and how you'd measure it.
