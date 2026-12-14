"""Kraken's names for coins and pairs, and how an amount of money is written."""
from __future__ import annotations

OLD_NAMES = {"XXBT": "BTC", "XBT": "BTC", "XETH": "ETH", "XXRP": "XRP", "XLTC": "LTC", "XXLM": "XLM",
             "XETC": "ETC", "XXMR": "XMR", "XZEC": "ZEC", "XREP": "REP", "XMLN": "MLN", "XXDG": "DOGE", "XDG": "DOGE",
             "ZUSD": "USD", "ZCAD": "CAD", "ZEUR": "EUR", "ZGBP": "GBP", "ZJPY": "JPY", "ZAUD": "AUD", "ZCHF": "CHF"}
QUOTES = ("USDC", "USDT", "USD", "CAD", "EUR", "GBP", "JPY", "CHF", "AUD", "XBT", "BTC", "ETH")
SIGNS = {"USD": "$", "CAD": "C$", "AUD": "A$", "EUR": "€", "GBP": "£", "JPY": "¥"}


def coin(code: str) -> str:
    """One name per asset: XXBT, XBT and BTC are the same. Staking and earn suffixes (ETH.F) are dropped."""
    code = str(code).split(".")[0].upper()
    return OLD_NAMES.get(code, code)


def split_pair(pair: str) -> tuple[str, str]:
    """("ETH", "CAD") from ETHCAD, XETHZCAD or ETH/CAD. ValueError if the pair cannot be read."""
    text = str(pair).split(".")[0].upper()
    if "/" in text:
        base, quote = text.split("/", 1)
        return coin(base), coin(quote)
    old = text[:1] in ("X", "Z") or text[:4] in ("USDT", "USDC")
    if len(text) == 8 and old and text[4] in "XZ":  # the old form: XXBTZUSD, USDTZUSD
        return coin(text[:4]), coin(text[4:])
    for quote in QUOTES:
        if text.endswith(quote) and len(text) > len(quote):
            return coin(text[:-len(quote)]), coin(quote)
    raise ValueError(f"cannot read the pair {pair!r}")


def money(amount: float, currency: str = "USD") -> str:
    digits = 2 if 0 < abs(amount) < 100 and abs(amount - round(amount)) >= 0.005 else 0
    sign = SIGNS.get(currency)
    return f"{sign}{amount:,.{digits}f}" if sign else f"{currency} {amount:,.{digits}f}"


def held_value(snapshot: dict) -> float:
    """What the coins on the account are worth. Snapshots of the Bitcoin-only recorder have one coin."""
    if "holdings" in snapshot:
        return sum(abs(amount) * snapshot["prices"].get(name, 0) for name, amount in snapshot["holdings"].items())
    return abs(snapshot["position_btc"] * snapshot["price"])


def exposure(snapshot: dict) -> float:
    """Held plus waiting to be bought: what the limit on the total is about."""
    return snapshot["value"] if "value" in snapshot else snapshot["exposure_usd"]
