# Solana 1H Bar Paper — cross-sectional momentum

![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)
![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/dedenabduloh07-ctrl/solana-1h-bar-paper-momentum-makefun/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/dedenabduloh07-ctrl/solana-1h-bar-paper-momentum-makefun/reward.svg)

Entry for the [make.fun bounty](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7).

`main.py` (Python 3, standard library only) is a deterministic
paper-trading bot speaking the bars-replay/v1 line protocol on stdin/stdout.
No network, no clock, no randomness.

## Strategy

- Every 12 bars, rank the universe by a volatility-normalised blend of slow
  momentum (12h/24h log returns) minus a short-horizon reversal term
  (3h/6h), and hold the top four names at equal weight.
- Total exposure scales with market breadth (share of symbols above their
  close 12h ago): ~15% in a broad decline, ~45% mixed, ~85% in a broad
  advance — mostly cash when the tape is falling, invested when it rises.
- A 10%-of-equity rebalance band keeps turnover and fees low; pending buys
  complete on later bars once sell proceeds land (a sell never funds a buy
  in the same reply).
- A 7% trailing stop exits a holding between rebalances.
- Order sizing respects the hello caps (max weight, max orders per bar,
  minimum notional) and every order carries a slippage cap.

## Local check

Backtested with a local simulator (next-bar-open fills, 10 bps fee + 5 bps
slippage) on the kit's dev window: ahead of equal-weight buy-and-hold on
the full window, both halves, and at doubled costs, with drawdown well
inside the 25% guardrail and comfortably more than the 8-trade minimum.
Past dev performance says nothing about the unseen final window.
