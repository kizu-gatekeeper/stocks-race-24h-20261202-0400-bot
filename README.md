# stocks-race-24h-20261202-0400-bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/kizu-gatekeeper/stocks-race-24h-20261202-0400-bot/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/kizu-gatekeeper/stocks-race-24h-20261202-0400-bot/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

An EMA trend-following trading bot for four tokenized US stocks and ETFs on Solana (NVDAX, QQQX, SPYX, TSLAX). It reads 1-minute bars on stdin, answers with buy and sell orders on stdout under the agent-fun/bars-replay/v1 protocol, and trades $1,000 of paper USDC with staged entries and exits, stop-loss, take-profit and trailing stops. On the kit's dev window it grades at +$4.19 net PnL with 30 trades and 1.20% max drawdown.

## Run it

```sh
python3 main.py
```

The bot speaks the bars-replay protocol on stdin/stdout: the harness sends `hello`, one `batch` per minute, then `done`, and the bot answers every batch with exactly one `reply`. Standard library only; `vendor/makefun_bars.py` is the kit's Python SDK shim, copied byte for byte.

---

<sub>Entered on [make.fun](https://make.fun/?ref=xhekm2zm&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
