"""BTC scalp race bot: core + momentum-sleeve scalper, protocol bars-replay/v1.

Reads NDJSON batches (one closed 1-minute cbBTC bar per batch) on stdin and
answers every batch with exactly one reply echoing its seq. All strategy
logic lives in strategy.py; this file only owns the wire, via the vendored
kit SDK shim under vendor/ (byte-identical copy, excluded from authorship).

Run as: python3 -P -s main.py
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "vendor"))

import makefun_bars  # noqa: E402  (vendored kit shim)
from strategy import Scalper  # noqa: E402

BOT = Scalper()


def on_hello(state):
    # Fail fast if the universe does not carry the symbol this bot trades;
    # otherwise the first batch would silently do nothing for 1,440 bars.
    if "CBBTC" not in state.symbols:
        raise makefun_bars.ProtocolError("hello carries no CBBTC symbol")


def on_batch(state, batch):
    # Fold the fills of the orders sent on the previous batch first, so
    # sleeve entries are the actual fill prices the harness reports.
    BOT.on_fills(batch.get("fills"), state.seq)
    sells, buys = BOT.decide(state, batch)
    # Sells first, then buys; a reply's sells never fund its buys.
    return sells + buys


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
