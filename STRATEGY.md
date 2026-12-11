# Strategy

## The game

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY, each quoted
in BTC on 15-minute candles. Every decision fills at the next candle's open with a
0.3% fee, and every trade must be at least 20% of total holdings. The score is the
final BTC times one minus the worst drawdown of the equity curve, so a trade is only
worth making if it is likely to survive its own drawdown. The final window is
recorded after entries close, so the strategy has to be robust to a window it has
never seen — not fitted to the practice window.

## How the bot decides

Per asset, independently, it keeps two exponential moving averages of the close,
EMA(12) and EMA(48), seeded at the first close seen.

* **Buy.** After a 24-candle warm-up, when EMA(12) is more than 1% above EMA(48),
  buy 33% of total holdings. The 1% margin is deliberate: in backtests on the
  practice window and on synthetic flat, falling and rising random walks, a plain
  crossover whipsaws — it buys every small bounce and pays the 0.3% fee each way.
  Requiring the fast average to clear the slow one by a full percent keeps the bot
  out of directionless markets and only lets it in when a trend is actually under
  way. 33% per asset lets all three assets be bought at once without ever asking
  for more BTC than the balance holds.
* **Sell.** Two exits, whichever comes first: a hard stop 2% below the fill price,
  and a trailing stop 5% below the highest close since the fill. There is no exit
  on the averages crossing back down — in backtests that exit fired dozens of times
  on noise and cost more than it saved. The stops are what cap the drawdown: the
  worst loss on any one position is about 2% plus the fee, and the trailing stop
  banks the gains of a run that turns.
* **Eligibility guard.** An entry with no filled trade of its own takes no prize,
  however good its score. If no order has filled by step 240, the bot buys 20% of
  holdings in RAY on its next line. In every backtest the guard never fired — the
  trend entries trade on their own — but in a flat final window it guarantees the
  entry is a real entry.

## Bookkeeping

The bot keeps its own exact ledger — BTC balance, position sizes, and the order
waiting to fill — using the same integer arithmetic the replay's rules define, so
it never asks for a buy it cannot afford and never sells what it does not hold.
A pending order is treated as filled only when the asset's next candle arrives
exactly one step after the decision, at that candle's open; otherwise the order
was rejected and nothing changed. Prices are compared as integers; the EMAs use
floats only for the trend comparison, and the bot is fully deterministic — no
randomness, no time, no network, no state between runs.

## Backtesting

A simulator replicating the replay's rules (fills at next open, 0.3% fee, end
liquidation, score = final BTC × (1 − worst drawdown)) was run on:

* the practice window (2026-12-01 to 2026-12-04): score **1.029**, final BTC
  **1.049**, worst drawdown **1.96%**, 5 filled trades, 0 rejected decisions
  (grade-local, two executions reproduced byte for byte). (Buy-and-hold of all
  three assets scores 1.037 on the same window, but it has no exit at all — on a
  falling window it keeps the whole fall.)
* the practice window time-reversed (a steady ~9% decline): score **0.996**,
  final BTC 1.000, 1 trade — the bot stays almost flat while buy-and-hold
  scores 0.882.
* synthetic geometric random walks (15 seeds): flat markets average **0.970**,
  falling markets **0.973**, rising markets **1.055**. The bot loses a little to
  whipsaw and fees in flat markets and captures most of the rise in up markets.

The parameters (12/48, 1% margin, 33%, 2%/5% stops) were chosen for balance
across those regimes, not for the best practice-window number: several variants
score a point or two higher on the practice window and much worse when the
market falls.
