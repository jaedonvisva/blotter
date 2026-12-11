"""The smallest agent the recorder can watch. Replace `decide` with a call to any model you like."""
from trade_agent_view.sdk import Recorder

rec = Recorder(agent_id="btc-momentum-01")


def decide(price: float) -> tuple[str, float, str]:
    return "buy", 0.01, "example: always buy a little"  # your LLM call goes here


# 1. Read market data through the recorder, and note what you read.
ticker = rec.call_tool("kraken_ticker", {"pairs": ["BTCUSD"]}).data
price = float(ticker["XXBTZUSD"]["last_price"])
seen = rec.snapshot("kraken", price, ticker["as_of"])

# 2. Log the decision, then place the order through the recorder.
action, size_btc, why = decide(price)
decision = rec.decision(action, size_btc, why, inputs=[seen])
result = rec.call_tool(f"kraken_paper_{action}", {"pair": "BTCUSD", "volume": f"{size_btc:.8f}"}, decision=decision)
print("order failed:" if result.is_error else "order sent:", result.data)

# 3. Say what you now think you hold. The recorder compares this with the exchange.
#    Do this after every order and regularly while running.
balance = rec.call_tool("kraken_paper_balance", {}).data["balances"]
rec.belief(position_btc=float(balance.get("BTC", {}).get("total", 0)), open_orders=[])
