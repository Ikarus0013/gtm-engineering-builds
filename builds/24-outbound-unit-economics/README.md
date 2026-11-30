# Outbound Unit Economics

A model of a cold outbound motion that turns your assumptions into cost per meeting, CAC, payback, a break-even reply rate, and the number of domains and mailboxes you need.

## What you get

- A monthly funnel from emails sent to customers won, driven by one JSON file of assumptions
- Full cost: infrastructure, data per lead, and the people time that most outbound math leaves out
- Cost per lead, reply, positive reply, meeting held, opportunity and customer, plus CAC payback in months
- The break-even reply rate, and a table of outcomes across reply rates
- One-at-a-time sensitivity: which input moves CAC most
- Infrastructure sizing for a meeting target, with warm-up lead time and TAM runway

## Run it

```bash
python3 outbound_economics.py demo
python3 outbound_economics.py run sample_data/assumptions.json --target-meetings 40
python3 -m unittest
```

```
Infrastructure: 30 mailboxes on 10 domains -> 15,750 emails, 3,938 leads per month
Cost per month: $5,217  (infrastructure $480, data $472, people $4,264 for 71 hours)

stage                per month    cost per
leads contacted        3,937.5       $1.32
positive replies          41.3        $126
meetings held             18.2        $287
customers                  1.8      $2,897

CAC $2,897, payback 2.4 months, first-year gross margin per $1 spent: $4.97
Break-even reply rate: 0.35% (current 3.00%)

CAC when one input moves -20% / +20% (largest effect first)
  rates.opp_to_win                            +25.0%  -16.7%
  costs.hourly_rate                           -16.3%  +16.3%
  rates.reply                                 +13.2%   -8.8%
  costs.data_per_lead                          -1.8%   +1.8%

To hold 40 meetings a month: 8,658 leads, 34,632 emails, 66 mailboxes on 22 domains, $8,896 per month ($222 per meeting)
  Buy and warm the new mailboxes 3 weeks before you need the volume.
  At that pace the 40,000 contacts in your TAM last 4.6 months.
```

Every number in `sample_data/assumptions.json` is a placeholder. Replace all of them with your own before reading anything into the output.

Two things the sample shows that hold in most real models: people are the largest cost by far (82% here), and data cost barely moves CAC. Teams tend to optimise the other way round.

## How it works

```mermaid
flowchart LR
    A[Mailboxes x sends/day x days] --> B[Emails]
    B -- / emails per lead --> C[Leads]
    C -- reply --> D[Replies]
    D -- positive share --> E[Positive replies]
    E -- to meeting --> F[Booked]
    F -- show --> G[Held]
    G -- to opp --> H[Opportunities]
    H -- win --> I[Customers]
    A -.-> X[Infrastructure cost]
    C -.-> Y[Data cost]
    E -.-> Z[People cost]
    G -.-> Z
    X --> T[Total cost]
    Y --> T
    Z --> T
    T --> U[Cost per stage, CAC,<br/>payback, break-even]
    I --> U
```

1. **Volume.** `mailboxes × sends per mailbox per day × send days` gives emails. Divided by emails per lead (sequence length) gives leads contacted.
2. **Funnel.** Six rates multiply down to customers. Counts are expected values, so 1.8 customers a month is fine.
3. **Costs.** Infrastructure is domains, mailboxes and tools. Data scales with leads. People time is a fixed block of operations hours plus minutes per positive reply plus hours per held meeting.
4. **Unit costs.** Total monthly cost divided by the count at each stage. This is fully loaded: the cost per meeting includes everything upstream.
5. **Payback.** `CAC / (ACV × gross margin / 12)`.
6. **Break-even reply rate.** The reply rate where first-year gross margin from a month's wins equals that month's cost. Found by bisection, because people cost moves with reply rate too.
7. **Sensitivity.** Each input is moved 20% down and up with the rest held still. Sorted by the size of the CAC range.
8. **Sizing.** Work backwards from held meetings to leads, emails, mailboxes (rounded up) and domains.

## Decisions

| Decision | What this build does | Why | Change it when |
|---|---|---|---|
| People cost included | Ops hours, reply handling and meeting time at a loaded hourly rate | Leaving it out is how outbound looks 5x cheaper than it is | You only want marginal tool cost: set `hourly_rate` to 0 and say so in the report |
| Steady state | One month, no ramp, no lag | Simple enough to check by hand | You are planning a launch: add warm-up months with zero sends and a sales-cycle lag before wins |
| Reply rate per lead | Share of contacted leads who reply at any step | Matches how sequence tools report and avoids per-email confusion | You track per-email rates: convert before entering |
| Break-even basis | First-year gross margin against one month of cost | A conservative test that needs no churn assumption | You have retention data: use lifetime gross margin |
| Sensitivity method | One input at a time, ±20% relative | Readable, and shows where to spend effort | Inputs move together (more volume lowers reply rate): model that link explicitly |
| Sending limit | `sends_per_mailbox_per_day` is an input, sized conservatively | The safe number depends on mailbox age, provider and reputation, and it changes | Your deliverability monitor (build 13) shows headroom or trouble |
| Expected values | Fractional customers | The model is for planning, not forecasting a specific month | Low volume and big deals: simulate the distribution instead |

## Free stack and data sources

- **Your sequence tool's export** for reply, positive and meeting rates
- **Your CRM** for meeting-to-opportunity and win rates, ACV and sales-cycle length
- **Invoices** for domain, mailbox and tool cost. Use what you pay, not list prices
- **A week of time tracking** for the people hours. This is the number teams guess worst
- The reply classifier (build 15) for a consistent positive-reply share

## Take it to production

- Keep `assumptions.json` in version control and update it monthly from real data. The diff is your record of how the motion changed.
- Run one file per segment or campaign. A blended reply rate hides the campaign that loses money.
- Compare modelled against actual meetings every month. When they drift apart, an assumption is wrong: find which.
- Put the sizing output in front of whoever buys domains, at least `warmup_weeks` ahead.
- Feed TAM size from build 08 into `tam_contacts` so the runway line is real.

## Failure modes

- **Rates are not independent of volume.** Doubling sends into the same market lowers reply rate. The model scales linearly and will flatter aggressive plans.
- **Deliverability is assumed.** Every rate here presumes the mail lands in the inbox. A reputation problem cuts all of them at once.
- **Small-sample win rates.** An `opp_to_win` taken from eleven outbound deals is the most influential and least certain input in the model.
- **Lag.** Meetings booked this month close in a later quarter. Monthly cost against the same month's wins is wrong during ramp.
- **TAM exhaustion.** The sizing may ask for more leads than exist. Read the runway line.
- **Outbound-sourced is not outbound-caused.** Some of those customers would have arrived anyway. Use a holdout (build 23) to measure the incremental share.

## Extend it

- A month-by-month ramp with warm-up and sales-cycle lag
- Volume-dependent reply rate (diminishing returns)
- Monte Carlo over rate uncertainty to give a range for CAC
- Multi-channel: add LinkedIn and call steps with their own costs and rates
- Scenario comparison across several assumption files side by side
