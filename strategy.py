"""Core + momentum-sleeve scalper for cbBTC on 1-minute bars.

Design (from the dev window's bar data, 1,440 bars):

- Per-bar moves are tiny (1-minute return sd ~7.5 bps, mean |move| ~4.8 bps)
  while a full round trip costs ~15 bps at $100 size, so frequent trading of
  any size mostly pays fees. The only durable source of profit is the drift:
  the dev window rose +290 bps, and buy-and-hold banks it. So the bot keeps
  a large CORE position ($750 of the $1,000 start) invested from the first
  bar to the end, never timing an exit.
- The race guardrail needs >= 20 trades per 240 bars, which a core alone
  cannot give. Three small SLEEVE positions ($110 each) trade a short
  momentum rule to generate that trade count: buy when the close is up
  >= ~15 bps over the last 4-6 bars (1-bar return autocorrelation is
  +0.11, so moves persist a little), exit on a take-profit (60-80 bps),
  a stop (10-12 bps) or a 40-bar time stop.
- Sleeves are $110, not the $100 minimum, on purpose: a sell must be worth
  >= $100 at the latest close unless it empties the whole position, and a
  $100 sleeve that lost even a few bps could not be sold at all (its value
  would sit under $100 and the sell would be rejected bar after bar). $110
  keeps every exit sellable through any plausible 40-bar move.
- If sleeve cash runs below $110, the bot tops it up with a small partial
  sale of the core (about $108 of value) instead of stranding the sleeves;
  the sleeve buy itself waits for the next batch, because a reply's sells
  never fund its buys.
- Deterministic: no clock, no network, no randomness; all decisions are
  integer math on the closes and the fills the harness reports. Sleeve
  entries are the actual fill prices from the batch fills, tracked by
  client_id.
"""

SYMBOL = "CBBTC"

# Money is in quote units (micro-USDC): $1 = 1_000_000.
CORE_NOTIONAL = 750_000_000        # $750 core, bought on the first bar
SLEEVE_NOTIONAL = 110_000_000     # $110 per sleeve
MIN_SELL_VALUE = 101_000_000      # $101: sell a sleeve only above the $100 floor
TOPUP_VALUE = 108_000_000         # $108 of core sold to replenish sleeve cash
TOPUP_MIN_CORE_VALUE = 150_000_000  # only top up while the core is still sizable
MAX_SLIPPAGE_BPS = 200            # fill vs latest close; 1-bar moves peak ~52 bps

# Three momentum sleeves, slightly different lookbacks so their signals
# do not all fire on the same bars. Each: buy on a k-bar rise of >= thr
# bps, exit at +tp bps, at -sl bps, or after hold bars, whichever first.
SLEEVES = (
    {"k": 5, "thr": 15, "tp": 60, "sl": 10, "hold": 40},
    {"k": 4, "thr": 14, "tp": 60, "sl": 10, "hold": 40},
    {"k": 6, "thr": 16, "tp": 80, "sl": 12, "hold": 40},
)


def _bps(close, ref):
    """Return (close/ref - 1) in basis points, integer math, deterministic."""
    return (close - ref) * 10000 // ref


class Sleeve:
    """One $110 momentum scalp: its filled qty, fill price and entry batch."""

    __slots__ = ("qty", "entry", "entry_seq")

    def __init__(self, qty, entry, entry_seq):
        self.qty = qty
        self.entry = entry
        self.entry_seq = entry_seq


class Scalper:
    """Core + sleeves state machine. Pure logic; the entrypoint owns the wire."""

    def __init__(self):
        self.closes = []          # closes seen, oldest first, raw price ints
        self.core_qty = 0         # filled core qty (0 until the core buy fills)
        self.core_done = False    # True once the core buy has filled
        self.sleeves = [None] * len(SLEEVES)
        # client_id -> (kind, sleeve index or None); kind: core_buy,
        # sleeve_buy, sleeve_sell, topup_sell. Cleared when the fill lands.
        self.pending = {}

    # -- fills -----------------------------------------------------------
    def on_fills(self, fills, seq):
        # seq is the batch reporting the fill: a buy decided on batch i
        # fills at bar i + 1 and is reported on batch i + 1, so the entry
        # batch is seq itself. (fill_bar is a millisecond time, not a seq.)
        for fill in fills or []:
            cid = fill.get("client_id")
            job = self.pending.pop(cid, None)
            if job is None:
                continue
            kind, idx = job
            if fill.get("status") != "filled":
                continue  # rejected: sleeve stays empty, core stays unbought
            qty = int(fill.get("qty") or 0)
            price = int(fill.get("price") or 0)
            if qty <= 0 or price <= 0:
                continue
            if kind == "core_buy":
                self.core_qty += qty
                self.core_done = True
            elif kind == "sleeve_buy":
                self.sleeves[idx] = Sleeve(qty, price, seq)
            elif kind == "sleeve_sell":
                self.sleeves[idx] = None
            elif kind == "topup_sell":
                self.core_qty = max(0, self.core_qty - qty)

    # -- decisions -------------------------------------------------------
    def decide(self, state, batch):
        """Return (sells, buys): order dicts in the SDK shim's input shape."""
        bars = batch.get("bars") or []
        for bar in bars:
            if bar.get("symbol") == SYMBOL:
                self.closes.append(int(bar["c"]))
        if state.warming_up or not self.closes:
            return [], []
        close = self.closes[-1]
        seq = state.seq
        cash = state.cash
        sells, buys = [], []
        spent = 0  # quote units of buys already placed in this reply

        def buy(notional, kind, idx):
            nonlocal spent
            cid = state.client_id()
            self.pending[cid] = (kind, idx)
            spent += notional
            buys.append({"side": "buy", "symbol": SYMBOL,
                         "client_id": cid,
                         "notional_quote_units": notional,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS})

        def sell(qty, kind, idx):
            cid = state.client_id()
            self.pending[cid] = (kind, idx)
            sells.append({"side": "sell", "symbol": SYMBOL, "qty": qty,
                          "client_id": cid,
                          "max_slippage_bps": MAX_SLIPPAGE_BPS})

        # Core: buy once, on the first tradable bar, and hold to the end.
        # Exactly CORE_NOTIONAL or nothing: a smaller buy would leave the
        # core short and strand the sleeves' cash plan.
        core_pending = any(k == "core_buy" for k, _ in self.pending.values())
        if not self.core_done and not core_pending:
            if cash - spent >= CORE_NOTIONAL:
                buy(CORE_NOTIONAL, "core_buy", None)

        # Sleeves: exit first, then (re-)enter; sells never fund same-reply buys.
        topup_sent = any(k == "topup_sell" for k, _ in self.pending.values())
        for idx, spec in enumerate(SLEEVES):
            if any(v == ("sleeve_buy", idx) or v == ("sleeve_sell", idx)
                   for v in self.pending.values()):
                continue  # an order for this sleeve is still in flight
            held = self.sleeves[idx]
            if held is not None:
                ret = _bps(close, held.entry)
                age = seq - held.entry_seq + 1
                if ret >= spec["tp"] or ret <= -spec["sl"] or age >= spec["hold"]:
                    # A partial sell under $100 is rejected; only sell when
                    # the sleeve is still worth comfortably more than that.
                    if state.value(SYMBOL, held.qty) >= MIN_SELL_VALUE:
                        sell(held.qty, "sleeve_sell", idx)
                continue
            if len(self.closes) <= spec["k"]:
                continue
            if _bps(close, self.closes[-1 - spec["k"]]) < spec["thr"]:
                continue
            if cash - spent >= SLEEVE_NOTIONAL:
                buy(SLEEVE_NOTIONAL, "sleeve_buy", idx)
            elif not topup_sent and self.core_qty > 0:
                # Replenish sleeve cash from the core; the buy waits for
                # the next batch, when the proceeds have landed.
                core_value = state.value(SYMBOL, self.core_qty)
                if core_value > TOPUP_MIN_CORE_VALUE:
                    qty = self.core_qty * TOPUP_VALUE // core_value
                    if 0 < qty < self.core_qty and \
                            state.value(SYMBOL, qty) >= MIN_SELL_VALUE:
                        sell(qty, "topup_sell", None)
                        topup_sent = True
        return sells, buys
