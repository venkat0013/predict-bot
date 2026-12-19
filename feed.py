"""Live order books from Predict's WebSocket (mainnet only)."""
import json, threading, time
import websocket

class Feed:
    def __init__(self, key, on_update):
        self.key, self.on_update = key, on_update
        self.books, self.wanted, self.ws, self.n = {}, {}, None, 0

    def start(self):
        if self.key:
            threading.Thread(target=self.run, daemon=True).start()

    def send(self, msg):
        try:
            self.ws.send(json.dumps(msg))
        except Exception:
            pass  # not connected: on_open subscribes again

    def request(self, method, market_id):
        self.n += 1
        self.send({"method": method, "requestId": self.n, "params": [f"predictOrderbook/{market_id}"]})

    def subscribe(self, market_id):
        if market_id in self.wanted:
            return
        self.wanted[market_id] = True
        self.request("subscribe", market_id)
        if len(self.wanted) > 20:  # drop old rounds
            old = next(iter(self.wanted))
            self.wanted.pop(old)
            self.books.pop(old, None)
            self.request("unsubscribe", old)

    def on_open(self, ws):
        for market_id in list(self.wanted):
            self.request("subscribe", market_id)

    def on_message(self, ws, raw):
        msg = json.loads(raw)
        topic = msg.get("topic", "")
        if topic == "heartbeat":
            self.send({"method": "heartbeat", "data": msg["data"]})
        elif topic.startswith("predictOrderbook/"):
            market_id = int(topic.split("/")[1])
            self.books[market_id] = msg["data"]
            self.on_update(market_id)

    def run(self):
        while True:
            self.ws = websocket.WebSocketApp("wss://ws.predict.fun/ws", header=[f"x-api-key: {self.key}"],
                                             on_open=self.on_open, on_message=self.on_message)
            self.ws.run_forever()
            self.books.clear()  # never trade on a stale book
            time.sleep(2)