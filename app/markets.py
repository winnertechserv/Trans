"""Markets are kept strictly separate — never blended, never converted.

Two brokers in two currencies. Summing them would need an FX rate, and currency
movement would then land inside reported returns, which is real but is not stock
performance. So there is deliberately no "All" view: you look at one market at a time,
each in its own currency.
"""
# SPDX-License-Identifier: Apache-2.0

MARKETS = {
    "us": {"key": "us", "label": "US", "flag": "🇺🇸", "broker": "robinhood",
           "brokers": ["robinhood"],
           "currency": "USD", "symbol": "$", "locale": "en-US",
           "benchmark": "SPY", "suffix": ""},
    "in": {"key": "in", "label": "India", "flag": "🇮🇳", "broker": "zerodha",
           "brokers": ["zerodha", "paytm"],
           "currency": "INR", "symbol": "₹", "locale": "en-IN",
           "benchmark": "^NSEI", "suffix": ".NS"},
}
DEFAULT = "us"
BROKER_TO_MARKET = {b: k for k, m in MARKETS.items()
                    for b in (m.get("brokers") or [m["broker"]])}


def get(key):
    return MARKETS.get((key or DEFAULT).lower(), MARKETS[DEFAULT])


def broker_of(key):
    """The market's primary broker — the one its sync prompts talk to."""
    return get(key)["broker"]


def brokers_of(key):
    """Every broker whose holdings belong to this market.

    A country is not one broker: one user's funds sit at a second provider while the
    demat is at the first, and both are the same currency in the same portfolio. Reads
    span all of them; sync prompts still target one, since each broker is fetched its
    own way.

    The list comes from the broker registry rather than from this file, so a user who
    adds their own broker under `brokers` in config.json gets it counted in the right
    market without editing code. The built-in names stay as the floor: a registry that
    somehow came back empty should not silently hide a user's holdings.
    """
    m = get(key)
    base = list(m.get("brokers") or [m["broker"]])
    try:
        import brokers as B
        extra = [b for b in B.of_market(m["key"]) if b not in base]
    except Exception:
        extra = []
    return base + extra


def all_markets():
    return [MARKETS[k] for k in ("us", "in")]


# NSE appends a series code to symbols in some segments (BE = trade-to-trade, SM/ST =
# SME, and others). Zerodha reports these as part of the tradingsymbol, but Yahoo does
# not use them: SOMECO-BE.NS is not found, SOMECO.NS is.
# -NC is the debt series and -GB sovereign gold bonds. Both were missing, so a bond and
# two gold bonds came back from a later sync with the suffix on and became separate
# holdings from the ones already on file.
NSE_SERIES_SUFFIXES = ("-BE", "-BZ", "-BL", "-SM", "-ST", "-IT", "-GS", "-RR",
                       "-NC", "-GB")


def base_symbol(ticker):
    t = (ticker or "").upper()
    for suf in NSE_SERIES_SUFFIXES:
        if t.endswith(suf):
            return t[: -len(suf)]
    return t


# Tickers change when a company is renamed or demerged, and the broker's tradebook keeps
# whatever the symbol was on the trade date. Without a mapping the history splits in two
# and neither half has a complete cost basis. Which renames matter depends on what someone
# owns, so a list of them is a list of holdings: it lives in `ticker_aliases` in
# config.json, never here.
#
# Confirm a rename three ways before adding it: the old symbol's leftover share count
# equals what the new symbol sold without ever buying (or a split in between explains the
# difference), the last trade under the old name precedes the first under the new one, and
# the two names describe the same company. Quantity alone also pairs unrelated companies.


# Shares allotted by a demerger, mapped to the parent they were carved out of, live in
# `demergers` in config.json for the same reason.
#
# A demerger should apportion the parent's cost basis between parent and children.
# Zerodha does not: it assigns the children their own average while leaving the parent's
# untouched, so the same money is counted twice: the parent still shows everything that
# was paid, and each child shows a cost on top that nobody paid.
#
# Treating the children as free shares puts the whole cost on the parent, where the money
# actually went. It is one of three defensible conventions; the official apportionment
# ratio from the scheme document is the right answer for tax, and is not something the
# broker reports.
def demerged_from(ticker, demergers=None):
    """Parent a holding was demerged out of, or None if it was bought outright."""
    t = (ticker or "").upper()
    return (demergers or {}).get(t)


def canonical_symbol(ticker, aliases=None):
    """Base symbol with any rename applied — the form both trades and holdings use."""
    t = base_symbol(ticker)
    if aliases and t in aliases:
        return base_symbol(aliases[t])
    return t


def yahoo_symbol(ticker, market, exchange=None):
    """Yahoo Finance symbol for a holding — used by research and fundamentals.
    NSE listings take .NS, BSE takes .BO; US symbols are unsuffixed."""
    if get(market)["key"] != "in":
        return ticker
    return f"{base_symbol(ticker)}.{'BO' if (exchange or '').upper() == 'BSE' else 'NS'}"


if __name__ == "__main__":
    for m in all_markets():
        print(f"  {m['flag']} {m['label']:6} broker={m['broker']:10} {m['currency']}")
    print("  yahoo:", yahoo_symbol("CLOUDCO", "us"), yahoo_symbol("SOMECO", "in", "BSE"),
          yahoo_symbol("OTHERCO", "in", "NSE"))
    print("  canon:", canonical_symbol("SOMECO-BE"),
          canonical_symbol("OLDCO", {"OLDCO": "NEWCO"}))
