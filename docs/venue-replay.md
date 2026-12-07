# Timestamped venue replay

In **Research tools → Venue replay**, open the Tokyo–New York example or upload an order tape. The CLI writes the same timeline and account snapshots.

```sh
python -m workbench venue-replay examples/tokyo-new-york.json --out venue-result.json
```

## Worked account

The synthetic account starts with 1,000 USD and buys ten US shares at 100 USD. On January 6 a Tokyo buy arrives before the New York sale. The buy is rejected. The US sale then produces a 1,050 USD receivable. A second Tokyo buy on January 7 is also rejected because the receivable is still unsettled. After the supplied settlement timestamp, the January 8 Tokyo order converts 990 USD into 150,000 JPY and buys ten shares. The account holds 60 USD and shares worth 149,900 JPY at the bid. At 0.0065 USD per JPY its equity is 1,034.35 USD.

The included shock reduces the Tokyo bid by 10% and the dollar value of a yen by 5%. The position's USD mark moves from 974.35 to 833.06925. The account loses 141.28075 USD under the joint shock.

`python -m workbench conformance` checks orders, settlement time, conversion amounts, final holdings, cash, equity and scenario P&L against the [expected account](../conformance/tokyo-new-york-expected.json).

## Tape fields

| Field | Meaning |
|---|---|
| `base_currency`, `cash` | Reporting currency and starting settled balances by currency. The book starts flat. |
| `instruments` | Map each unique instrument ID to its quote currency. |
| `orders` | Each order has a unique string `id`, offset-aware submission time `at`, `symbol`, `side` (`buy` or `sell`) and positive fixed `quantity`. |
| `quotes` | Each executable quote carries `at` (availability), `observed_at` (defaults to availability), `symbol`, `bid` and `ask`. Optional `settles_at` specifies when cash from a sale becomes available. |
| `fx` | Each FX update has `at`, optional `observed_at`, a foreign `currency`, and `bid` and `ask` in base currency per unit of foreign currency. |
| `max_age_seconds`, `fee_bps` | Maximum observation age for an executable quote or a funding conversion. Optional fees apply to executed notional in the instrument currency. |
| `stress` | Optional object with an offset-aware `at` and relative `spot` and `fx` shock maps. The report uses the last snapshot available by that instant and records its timestamp. |

## Execution and valuation

- All events align on UTC. An order can attempt only a fresh quote observed strictly after its submission. The supplied quote tape defines the venue's executable opportunities. Market hours and settlement dates come from the data provider.
- At each timestamp, prior receivables due now become spendable first. Concurrent attempts use submission order, with order ID breaking ties. Proceeds from a same-instant sale with immediate settlement become usable after that batch. Insufficient funds or holdings reject the entire order. Submit a new intent to retry. Orders awaiting a fresh quote at the end remain pending.
- Buys pay the ask and immediately debit settled native cash. If necessary, one base-to-native conversion at the available FX ask covers the shortfall. Foreign sale proceeds stay in their native currency. Every conversion records its rate and timestamp.
- Snapshots include native settled balances, receivables, positions, price timestamps and base equity. Long positions and foreign balances use the latest available bids. Missing FX makes total equity unavailable. Stale marks remain visible with their flags. The JSON report writes decimal amounts as strings to preserve precision.
- The stress report revalues positions, settled cash and receivables together. It gives the instrument and currency contributions to scenario P&L at the selected snapshot. The execution model covers long cash equities with fixed-quantity, all-or-none fills. Options, margin, market depth and strategy callbacks on intraday events require separate models.
