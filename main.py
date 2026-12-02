"""Tokenized-stocks trend bot for make.fun stocks-race-24h-20261202-0400.

Speaks agent-fun/bars-replay/v1 on stdin/stdout via the vendored shim
(vendor/makefun_bars.py, a byte-for-byte copy of the kit's Python SDK shim).

Strategy (my own design, written in this session):
  * Per symbol, track 1-minute closes and two exponential moving averages
    (fast / slow). A symbol is in an uptrend when the fast EMA sits above
    the slow EMA by a threshold, short-term momentum confirms it, and the
    medium- and long-term momentum (90 and 240 bars) are both positive, so
    the bot does not buy into a falling market.
  * Buy half the target weight when an uptrend starts, and top it up to the
    full target (40% of equity) if the signal is still true on a later bar;
    staging entries and exits this way keeps the trade count up without
    changing the exposure. Require the recent realised volatility to imply
    moves large enough to clear the ~42 bps round-trip cost (fees +
    slippage + impact).
  * Exit the whole position when the fast EMA crosses back below the slow
    EMA, when short-term momentum turns clearly negative, on a stop-loss
    below the average entry price, on a take-profit above it, or on a
    trailing stop from the peak close since entry. A full position exits in
    two halves: half at the first exit signal, the rest if the signal is
    still true later.
  * Long only, no leverage, deterministic: no clock, no network, no files,
    no environment reads; the only state is the bar history in memory.

All money math is integer micro-USDC / raw token units, matching the
protocol scales (quote_scale 6, price_scale 7, qty_scale 8).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# ---------------------------------------------------------------- parameters
PARAMS = {
    "fast_span": 12,        # fast EMA span in bars
    "slow_span": 24,        # slow EMA span in bars
    "trend_bps": 3,         # fast EMA must exceed slow EMA by this much (bps)
    "mom_fast_bars": 15,    # short momentum lookback
    "mom_fast_bps": 5,     # short momentum must exceed this (bps)
    "mom_slow_bars": 90,    # medium momentum lookback (must be positive)
    "mom_long_bars": 240,   # long trend lookback (must be positive to enter)
    "vol_bars": 60,         # realised-vol lookback
    "vol_min_bps": 25,      # min expected 60-bar move (bps) to bother trading
    "target_weight_bps": 4000,  # target position size, share of equity
    "stop_loss_bps": 100,    # exit if close falls this far below entry price
    "take_profit_bps": 150,  # exit if close rises this far above entry price
    "trail_bps": 80,        # trailing stop below the peak close since entry
    "mom_exit_bps": -30,    # exit if short momentum falls below this (bps)
    "cooldown_bars": 30,    # bars to wait after an exit before re-entering
    "max_slippage_bps": 150,
    "min_history": 40,      # bars of history before any signal
}

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")


def _bps_ratio(num, den):
    """(num / den - 1) in basis points, integer math, den > 0."""
    return (num - den) * 10000 // den


class SymbolState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "entry_px",
                 "peak_px", "cooldown", "bars_held", "stage", "exiting")

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.entry_px = None      # average entry price (price-scale units)
        self.peak_px = None       # highest close seen while holding
        self.cooldown = 0
        self.bars_held = 0
        self.stage = 0            # 0 flat, 1 half position, 2 full position
        self.exiting = False      # True while a partial exit is in progress


class Strategy:
    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.sym = {s: SymbolState() for s in SYMBOLS}
        self._alpha_fast = 2.0 / (self.p["fast_span"] + 1)
        self._alpha_slow = 2.0 / (self.p["slow_span"] + 1)

    # -- per-bar bookkeeping -------------------------------------------------
    def _update(self, state):
        p = self.p
        for sym in SYMBOLS:
            st = self.sym[sym]
            close = state.close(sym)
            if close is None:
                continue
            st.closes.append(close)
            if len(st.closes) > 260:
                del st.closes[0]
            if st.ema_fast is None:
                st.ema_fast = float(close)
                st.ema_slow = float(close)
            else:
                st.ema_fast += self._alpha_fast * (close - st.ema_fast)
                st.ema_slow += self._alpha_slow * (close - st.ema_slow)
            if st.cooldown > 0:
                st.cooldown -= 1
            held = state.positions.get(sym)
            if held is not None and held.qty > 0:
                st.bars_held += 1
                if st.peak_px is None or close > st.peak_px:
                    st.peak_px = close
                if st.entry_px is None:
                    # average entry price from the position's cost
                    st.entry_px = (held.cost * 10 ** 9) // held.qty
            else:
                st.entry_px = None
                st.peak_px = None
                st.bars_held = 0

    def _momentum_bps(self, st, bars):
        if len(st.closes) <= bars:
            return None
        return _bps_ratio(st.closes[-1], st.closes[-1 - bars])

    def _vol_bps(self, st):
        """Mean absolute 1-bar log-ish move over vol_bars, scaled to a
        60-bar horizon, in bps (integer approximation)."""
        p = self.p
        n = p["vol_bars"]
        closes = st.closes
        if len(closes) <= n:
            return 0
        total = 0
        for i in range(len(closes) - n, len(closes)):
            a, b = closes[i - 1], closes[i]
            if a > 0:
                total += abs(b - a) * 10000 // a
        mean_abs = total // n
        # scale single-bar mean move to a 60-bar move: * sqrt(60) ~= * 8
        return mean_abs * 8

    # -- decisions ------------------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        self._update(state)
        return self._trend(state)

    def _entry_signal(self, st):
        """True when the trend + momentum + volatility entry conditions hold."""
        p = self.p
        if st.ema_fast is None or st.ema_slow is None:
            return False
        if _bps_ratio(int(st.ema_fast), int(st.ema_slow)) < p["trend_bps"]:
            return False
        mom_fast = self._momentum_bps(st, p["mom_fast_bars"])
        if mom_fast is None or mom_fast < p["mom_fast_bps"]:
            return False
        mom_slow = self._momentum_bps(st, p["mom_slow_bars"])
        if mom_slow is None or mom_slow <= 0:
            return False
        if p["mom_long_bars"] > 0:
            mom_long = self._momentum_bps(st, p["mom_long_bars"])
            if mom_long is None or mom_long <= 0:
                return False
        return self._vol_bps(st) >= p["vol_min_bps"]

    def _exit_signal(self, state, st, close):
        """True when any exit condition holds for a held position."""
        p = self.p
        if st.ema_fast < st.ema_slow:
            return True
        mom = self._momentum_bps(st, p["mom_fast_bars"])
        if mom is not None and mom < p["mom_exit_bps"]:
            return True
        if st.entry_px:
            if close * 10000 < st.entry_px * (10000 - p["stop_loss_bps"]):
                return True
            if close * 10000 > st.entry_px * (10000 + p["take_profit_bps"]):
                return True
        if st.peak_px and close * 10000 < st.peak_px * (10000 - p["trail_bps"]):
            return True
        return False

    def _trend(self, state):
        p = self.p
        orders = []
        cash_left = state.cash
        for sym in SYMBOLS:
            st = self.sym[sym]
            close = state.close(sym)
            if close is None or len(st.closes) < p["min_history"]:
                continue
            held = state.positions.get(sym)
            holding = held is not None and held.qty > 0
            if not holding:
                st.stage = 0
                st.exiting = False
            if holding:
                if self._exit_signal(state, st, close):
                    if st.stage == 2 and not st.exiting:
                        # staged exit: sell half now, the rest if the
                        # exit signal is still true on a later bar
                        qty = held.qty // 2
                        orders.append({
                            "side": "sell", "symbol": sym, "qty": qty,
                            "max_slippage_bps": p["max_slippage_bps"],
                        })
                        st.stage = 1
                        st.exiting = True
                    else:
                        orders.append({
                            "side": "sell", "symbol": sym, "qty": held.qty,
                            "max_slippage_bps": p["max_slippage_bps"],
                        })
                        st.cooldown = p["cooldown_bars"]
                        st.stage = 0
                        st.exiting = False
                    continue
                if st.exiting:
                    # exit signal cleared after a partial exit: keep the
                    # remaining half and stop exiting
                    st.exiting = False
                if st.stage == 1 and self._entry_signal(st):
                    # staged entry: top the half position up to full target
                    held_val = state.value(sym, held.qty)
                    want = p["target_weight_bps"] * state.equity // 10000
                    notional = want - held_val
                    room = state.weight_room(sym)
                    if notional > room:
                        notional = room
                    if notional > cash_left:
                        notional = cash_left
                    if notional >= 1000000:
                        orders.append({
                            "side": "buy", "symbol": sym,
                            "notional_quote_units": notional,
                            "max_slippage_bps": p["max_slippage_bps"],
                        })
                        cash_left -= notional
                        st.stage = 2
                continue

            # not holding: look for an entry (first half of the target)
            if st.cooldown > 0:
                continue
            if not self._entry_signal(st):
                continue
            notional = p["target_weight_bps"] * state.equity // 20000
            room = state.weight_room(sym)
            if notional > room:
                notional = room
            if notional > cash_left:
                notional = cash_left
            if notional < 1000000:  # min notional: 1 USDC
                continue
            orders.append({
                "side": "buy", "symbol": sym,
                "notional_quote_units": notional,
                "max_slippage_bps": p["max_slippage_bps"],
            })
            cash_left -= notional
            st.stage = 1
        return orders


STRAT = Strategy()


def on_batch(state, batch):
    return STRAT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
