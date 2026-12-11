#!/usr/bin/env python3
"""Momentum paper-trader for the pump.fun replay: buy coins that show
early upward momentum, exit on take-profit, stop-loss or trailing stop.

Runs under the agent-fun/replay/v2 shim in vendor/makefun_bot.py. The
grader runs it as ``python3 -P -s main.py`` with PYTHONHASHSEED=0, so
every decision is a pure function of the batches seen so far: no clock,
no environment reads, no unseeded random. Iteration order follows the
batch's own event order and dict insertion order, which are stable.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

STAKE_LAMPORTS = makefun_bot.LAMPORTS_PER_SOL // 20  # 0.05 SOL per buy
MIN_BUY_LAMPORTS = makefun_bot.LAMPORTS_PER_SOL // 50  # 0.02 SOL: smaller buys are not worth the fees
MAX_SLIPPAGE_BPS = 500

MIN_TRADES_TO_ENTER = 4
ENTER_GAIN = 1.12  # price up 12% from first sighting
ENTER_CEILING = 1.60  # never chase a coin that already ran 60%
TAKE_PROFIT = 1.60  # sell when the price is 60% above entry
STOP_LOSS = 0.75  # sell when the price is 25% below entry
TRAIL_DROP = 0.80  # sell when the price falls 20% from its peak since entry

# mint -> {"first": float, "entry": float, "peak": float}
watched = {}


def curve_price(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def should_exit(note, price):
    entry = note["entry"]
    return (
        price >= entry * TAKE_PROFIT
        or price <= entry * STOP_LOSS
        or price <= note["peak"] * TRAIL_DROP
    )


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots = caps["max_open_positions"] - state.committed_position_count()
    orders = []

    # Exits first: every held coin is re-priced against its entry.
    for mint, holding in list(state.positions.items()):
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = curve_price(curve)
        if price <= 0:
            continue
        note = watched.get(mint)
        if note is None:
            continue
        if price > note["peak"]:
            note["peak"] = price
        if should_exit(note, price):
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                }
            )
            watched.pop(mint, None)

    # Entries: coins in this batch's events, in the order they arrived.
    for event in batch["events"]:
        if len(orders) >= caps["max_orders_per_batch"] or slots <= 0:
            break
        mint = event["mint"]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in state.positions or mint in watched and watched[mint].get("entry"):
            continue
        price = curve_price(curve)
        if price <= 0:
            continue
        note = watched.get(mint)
        if note is None:
            watched[mint] = {"first": price, "entry": None, "peak": price}
            continue
        if curve.trades < MIN_TRADES_TO_ENTER:
            continue
        first = note["first"]
        if price < first * ENTER_GAIN or price > first * ENTER_CEILING:
            continue
        cap = state.max_buy_lamports(mint)
        if cap < MIN_BUY_LAMPORTS:
            continue
        amount = min(cap, STAKE_LAMPORTS)
        if free < amount + tx:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount, "max_slippage_bps": MAX_SLIPPAGE_BPS}
        )
        note["entry"] = price
        note["peak"] = price
        free -= amount + tx
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
