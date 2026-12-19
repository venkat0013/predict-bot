"""Predict.fun paper trading bot for several users. Reads real market data, never sends orders."""
import csv, io, json, os, re, signal, sys, threading, time
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse
import requests
from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, redirect, request, session
from werkzeug.security import check_password_hash, generate_password_hash
import store
from feed import Feed

load_dotenv()  # reads .env when running locally
API_KEY = os.getenv("PREDICT_API_KEY", "").strip().strip("\"'").strip()  # containers can keep quotes
BASE = "https://api.predict.fun" if API_KEY else "https://api-testnet.predict.fun"
START_BALANCE = float(os.getenv("START_BALANCE", "1000"))  # paper money for every new account
FLUSH_SECONDS = float(os.getenv("DB_FLUSH_SECONDS", "900"))  # how often changes are saved to Neon
ALLOW_SIGNUP = os.getenv("ALLOW_SIGNUP", "1") != "0"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip().strip("\"'")
SECRET = os.getenv("SESSION_SECRET", "").strip().strip("\"'")
if not DATABASE_URL:
    sys.exit("DATABASE_URL is not set. Paste the Neon connection string into .env")
if len(SECRET) < 16:
    sys.exit('SESSION_SECRET is missing or too short. Create one with: python -c "import secrets; print(secrets.token_hex(32))"')

app = Flask(__name__)
app.secret_key = SECRET
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
lock = threading.RLock()
http = requests.Session()
if API_KEY:
    http.headers["x-api-key"] = API_KEY

try:
    store.connect(DATABASE_URL)
    users = store.load_users()  # {user id: {"id", "name", "hash", "cash", "bot", "trades", "events"}}
except Exception as e:
    sys.exit(f"Could not reach the Neon database: {e}")
by_name = {u["name"]: u for u in users.values()}
for u in users.values():
    if u["bot"].get("running"):
        u["bot"]["message"] = "Restarted"

# ---------- saving to Neon ----------
# Everything lives in memory and changes are saved in batches, so a free Neon database can sleep in between.
dirty = {"users": set(), "trades": set(), "events": []}

def touch(u, t=None):
    """Mark a user (and optionally one trade) as changed, to be saved with the next batch."""
    with lock:
        dirty["users"].add(u["id"])
        if t is not None:
            dirty["trades"].add((u["id"], t["id"]))

def log(u, message):
    """Saved activity history, so each user can see what happened while away."""
    with lock:
        events = u["events"]
        if events and events[-1]["message"] == message:
            return
        e = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "message": message}
        events.append(e)
        del events[:-2000]
        dirty["events"].append((u["id"], e["time"], e["message"]))

def find_trade(u, trade_id):
    trades = u["trades"]
    if 0 < trade_id <= len(trades) and trades[trade_id - 1]["id"] == trade_id:
        return trades[trade_id - 1]
    return next((t for t in trades if t["id"] == trade_id), None)

def flush():
    """Save every change since the last batch. Puts it back in the queue if Neon cannot be reached."""
    with lock:
        ids = set(dirty["users"]) | {uid for uid, _ in dirty["trades"]} | {e[0] for e in dirty["events"]}
        snapshot = {}
        for uid in ids:
            u = users[uid]
            trades = [find_trade(u, tid) for _, tid in sorted(k for k in dirty["trades"] if k[0] == uid)]
            snapshot[uid] = {
                "cash": u["cash"], "bot": json.dumps(u["bot"]),
                "trades": [(t["id"], t["status"], t["marketId"], json.dumps(t)) for t in trades if t],
                "events": [(e[1], e[2]) for e in dirty["events"] if e[0] == uid]}
        dirty["users"].clear()
        dirty["trades"].clear()
        dirty["events"].clear()
    if not snapshot:
        return True
    try:
        saved = store.write(snapshot)
    except Exception as e:
        print("Saving to Neon failed:", e)
        saved = set()
    with lock:  # whatever was not saved goes back in the queue
        for uid, s in snapshot.items():
            if uid not in saved:
                dirty["users"].add(uid)
                dirty["trades"].update((uid, t[0]) for t in s["trades"])
                dirty["events"][0:0] = [(uid, *e) for e in s["events"]]
    return len(saved) == len(snapshot)

def flusher():
    last, retry_at = 0.0, 0.0
    while True:
        time.sleep(2)
        with lock:
            pending = bool(dirty["users"] or dirty["trades"] or dirty["events"])
        if pending and time.time() - last >= FLUSH_SECONDS and time.time() >= retry_at:
            if flush():
                last = time.time()
            else:
                retry_at = time.time() + 60  # Neon unreachable (or over its monthly limit): try again soon

# ---------- Predict API ----------
def api(path, **params):
    for attempt in range(3):
        r = http.get(f"{BASE}/v1{path}", params=params, timeout=15)
        if r.status_code != 429:
            break
        time.sleep(2 * (attempt + 1))  # rate limited
    r.raise_for_status()
    return r.json()["data"]

cache = {}

def cached(path, seconds):
    """Shared by all users, so ten people on the same market cost one API call."""
    if path not in cache or time.time() - cache[path][0] > seconds:
        cache[path] = (time.time(), api(path))
    return cache[path][1]

def get_book(market_id, index_set, precision):
    """The API book is quoted for indexSet 1. The other side is its mirror."""
    feed.subscribe(market_id)
    b = feed.books.get(market_id) or cached(f"/markets/{market_id}/orderbook", 1)
    asks, bids = b.get("asks") or [], b.get("bids") or []
    if index_set != 1:
        flip = lambda levels: [[round(1 - p, precision), q] for p, q in levels]
        asks, bids = flip(bids), flip(asks)
    return {"asks": sorted(asks), "bids": sorted(bids, reverse=True)}

# ---------- login ----------
USERNAME = re.compile(r"^[a-z0-9_.-]{3,32}$")
DUMMY_HASH = generate_password_hash("not a real password")  # keeps timing equal for unknown usernames
attempts = {}

def too_many(key, limit, window):
    now_ = time.time()
    recent = [x for x in attempts.get(key, []) if now_ - x < window]
    if recent:
        attempts[key] = recent
    else:
        attempts.pop(key, None)
    return len(recent) >= limit

def record(key):
    attempts.setdefault(key, []).append(time.time())

def client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()

def sign_in(u):
    session.clear()
    session["uid"] = u["id"]
    session.permanent = True

@app.before_request
def guard():
    if request.endpoint in ("static", "login_page", "api_login", "api_signup"):
        return
    uid = session.get("uid")
    if uid not in users:
        session.clear()
        if request.path.startswith("/api/") or request.path.endswith(".csv"):
            return jsonify(error="Please log in."), 401
        return redirect("/login")
    g.u = users[uid]

@app.get("/login")
def login_page():
    if session.get("uid") in users:
        return redirect("/")
    return app.send_static_file("login.html")

@app.post("/api/login")
def api_login():
    d = request.get_json() or {}
    name, password = str(d.get("username", "")).strip().lower(), str(d.get("password", ""))[:200]
    ip = client_ip()
    if too_many(("ip", ip), 30, 300) or too_many(("user", name), 8, 300):
        return jsonify(error="Too many attempts. Wait a few minutes and try again."), 429
    u = by_name.get(name)
    if check_password_hash(u["hash"] if u else DUMMY_HASH, password) and u:
        sign_in(u)
        return jsonify(ok=True)
    record(("ip", ip))
    record(("user", name))
    return jsonify(error="Wrong username or password."), 401

@app.post("/api/signup")
def api_signup():
    if not ALLOW_SIGNUP:
        return jsonify(error="Creating accounts is turned off."), 403
    d = request.get_json() or {}
    name, password = str(d.get("username", "")).strip().lower(), str(d.get("password", ""))
    if too_many(("signup", client_ip()), 10, 3600):
        return jsonify(error="Too many new accounts from this address. Try again later."), 429
    record(("signup", client_ip()))
    if not USERNAME.match(name):
        raise ValueError("Username: 3 to 32 letters, numbers, dots, dashes or underscores.")
    if not 8 <= len(password) <= 200:
        raise ValueError("Password needs at least 8 characters.")
    if name in by_name:
        raise ValueError("That username is taken.")
    pw_hash = generate_password_hash(password)
    try:
        uid = store.create_user(name, pw_hash, START_BALANCE)  # saved to Neon right away
    except store.NameTaken:
        raise ValueError("That username is taken.")
    with lock:
        u = users[uid] = {"id": uid, "name": name, "hash": pw_hash, "cash": START_BALANCE,
                          "bot": {}, "trades": [], "events": []}
        by_name[name] = u
    sign_in(u)
    return jsonify(ok=True)

@app.post("/api/logout")
def api_logout():
    session.clear()
    return jsonify(ok=True)

# ---------- market lookup (shared by all users) ----------
def load_category(slug):
    cat = api(f"/categories/{quote(slug, safe='')}")
    try:
        stats = api(f"/categories/{cat['id']}/stats")
    except requests.RequestException:
        stats = {}
    markets = []
    for m in cat.get("markets", []):
        precision = m.get("decimalPrecision", 2)
        try:
            book = get_book(m["id"], 1, precision)
        except requests.RequestException:
            book = {"asks": [], "bids": []}
        ask = book["asks"][0][0] if book["asks"] else None
        bid = book["bids"][0][0] if book["bids"] else None
        quotes = [p for p in (ask, bid) if p is not None]
        outcomes = [{
            "name": o["name"], "indexSet": o["indexSet"],
            "buy": ask if o["indexSet"] == 1 else (None if bid is None else round(1 - bid, precision)),
        } for o in sorted(m["outcomes"], key=lambda o: o["indexSet"])]
        markets.append({
            "id": m["id"], "title": m["title"], "question": m.get("question"),
            "status": m.get("tradingStatus"), "feeRateBps": m.get("feeRateBps", 0),
            "precision": precision, "outcomes": outcomes,
            "chance": sum(quotes) / len(quotes) if quotes else None,
        })
    return {"slug": slug, "title": cat["title"], "description": cat.get("description"),
            "image": cat.get("imageUrl"), "series": cat.get("seriesSlug"), "endsAt": cat.get("endsAt"), "stats": stats,
            "markets": markets, "fetched": datetime.now().isoformat(timespec="seconds")}

@app.post("/api/lookup")
def lookup():
    text = request.get_json()["query"].strip()
    if "predict.fun/" in text:
        url = urlparse(text if "://" in text else "https://" + text)
        slug = url.path.rstrip("/").split("/")[-1]
        if "/series/" in url.path:
            return series_live(slug)
        data = load_category(slug)
        if data["series"] and data["endsAt"] and ts(data["endsAt"]) <= time.time():
            return series_live(data["series"])  # old round: jump to the live one
        return jsonify(market=data)
    found = api("/search", query=text[:256], limit=10)
    choices = {c["slug"]: c["title"] for c in found.get("categories", [])}
    for m in found.get("markets", []):
        if m.get("categorySlug"):
            choices.setdefault(m["categorySlug"], m.get("question") or m["title"])
    for slug, title in choices.items():
        if title.casefold() == text.casefold():  # only auto-open an exact match
            return jsonify(market=load_category(slug))
    return jsonify(choices=[{"slug": s, "title": t} for s, t in choices.items()])

@app.get("/api/market/<slug>")
def market(slug):
    return jsonify(market=load_category(slug))

@app.get("/api/book/<int:market_id>/<int:index_set>/<int:precision>")
def book_route(market_id, index_set, precision):
    return jsonify(get_book(market_id, index_set, precision))

# ---------- paper execution ----------
ACTIVE = ("PENDING", "OPEN")

def now():
    return datetime.now().isoformat(timespec="seconds")

def ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()

def live_round(series):
    interval = cached(f"/series/{quote(series, safe='')}", 3600)["intervalSeconds"]
    rounds = cached(f"/series/{quote(series, safe='')}/rounds", 5)
    return next((r for r in rounds if 0 < ts(r["endsAt"]) - time.time() <= interval), None)

def fee_usd(price, shares, bps):
    return bps / 10000 * min(price, 1 - price) * shares

def paper_buy(asks, amount, max_price, bps):
    """Returns (spent, gross shares, net shares, fee). Buy fees come out of shares."""
    spent = gross = net = fee = 0.0
    for price, qty in asks:
        if price > max_price + 1e-9 or amount - spent <= 1e-9:
            break
        take = min(qty, (amount - spent) / price)
        f = fee_usd(price, take, bps)
        spent, gross, net, fee = spent + take * price, gross + take, net + take - f / price, fee + f
    return spent, gross, net, fee

def paper_sell(bids, shares, min_price, bps):
    left, proceeds, fee = shares, 0.0, 0.0
    for price, qty in bids:
        if price < min_price - 1e-9 or left <= 1e-9:
            break
        take = min(qty, left)
        f = fee_usd(price, take, bps)
        proceeds, fee, left = proceeds + take * price - f, fee + f, left - take
    return (proceeds, fee) if left <= 1e-6 else None

def close_position(u, t, proceeds, fee, reason):
    u["cash"] += proceeds
    t.update(status="CLOSED", exit=(proceeds + fee) / t["shares"], value=proceeds, fee=t["fee"] + fee,
             pnl=proceeds - t["invested"], reason=reason, closed=now())
    log(u, f"Trade {t['id']} closed: {reason}, PnL {t['pnl']:.2f}")
    touch(u, t)

def cancel(u, t, reason):
    u["cash"] += t["amount"]
    t.update(status="CANCELLED", reason=reason, closed=now())
    log(u, f"Trade {t['id']} cancelled: {reason}")
    touch(u, t)

def on_book(u, t, book, force=False):
    """Apply one live book to one trade: entry, stop loss, take profit."""
    with lock:
        before = t["status"]
        if before not in ACTIVE or (t["ends"] and time.time() >= ts(t["ends"])):
            return
        asks, bids = book["asks"], book["bids"]
        waiting = time.time() < (t.get("notBefore") or 0)  # optional entry delay
        if before == "PENDING" and asks and not waiting:
            best, exact = asks[0][0], t["type"] == "LIMIT"
            # LIMIT enters only while the best ask is exactly the chosen price
            if not exact or abs(best - t["limit"]) < 1e-9:
                top = t["limit"] if exact else best * (1 + t["slippage"])
                spent, gross, net, fee = paper_buy(asks, t["amount"], top, t["feeRateBps"])
                if spent >= (min(1, t["amount"]) if exact else t["amount"]) - 1e-6:
                    u["cash"] += t["amount"] - spent  # return any unfilled part
                    t.update(status="OPEN", invested=spent, entry=spent / gross, shares=net,
                             fee=fee, filled=now())
                    log(u, f"Trade {t['id']} bought at {t['entry'] * 100:.1f}c")
        if t["status"] == "OPEN" and bids:
            bid = bids[0][0]
            t["value"] = t["shares"] * bid
            t["pnl"] = t["value"] - t["invested"]
            reason = ("MANUAL" if force else
                      "STOP LOSS" if t["sl"] and bid <= t["sl"] else
                      "TAKE PROFIT" if t["tp"] and bid >= t["tp"] else None)
            if reason:
                fill = paper_sell(bids, t["shares"], bid * (1 - t["slippage"]), t["feeRateBps"])
                if fill:
                    close_position(u, t, *fill, reason)
        if t["status"] != before:
            touch(u, t)

def evaluate(u, t):
    on_book(u, t, get_book(t["marketId"], t["indexSet"], t["precision"]))

def on_update(market_id):
    for u in list(users.values()):
        for t in list(u["trades"]):
            if t["marketId"] == market_id and t["status"] in ACTIVE:
                evaluate(u, t)

feed = Feed(API_KEY, on_update)

def settle(u, t):
    m = cached(f"/markets/{t['marketId']}", 4)
    result = next((o.get("status") for o in m["outcomes"] if o["indexSet"] == t["indexSet"]), None)
    over = m.get("tradingStatus") != "OPEN" or (t["ends"] and time.time() >= ts(t["ends"]))
    with lock:
        if t["status"] == "PENDING" and (over or result in ("WON", "LOST")):
            cancel(u, t, "PRICE NOT REACHED")
        elif t["status"] == "OPEN" and result in ("WON", "LOST"):
            close_position(u, t, t["shares"] if result == "WON" else 0.0, 0.0, "RESOLVED " + result)

def parse_config(d):
    amount, slip = float(d["amount"]), float(d["slippage"]) / 100
    limit, sl, tp = (float(d[k]) / 100 if d.get(k) else None for k in ("limit", "sl", "tp"))
    kind = d["type"]
    if kind not in ("MARKET", "LIMIT") or not 1 <= amount < float("inf") or not 0 <= slip < 1:
        raise ValueError("Check order type, amount (min 1) and slippage (0-99%).")
    if kind == "LIMIT" and not (limit and 0 < limit < 1):
        raise ValueError("Enter an entry price between 0 and 100¢.")
    ref = limit if kind == "LIMIT" else None
    if any(x is not None and not 0 < x < 1 for x in (sl, tp)) or (
            ref and ((sl and sl >= ref) or (tp and tp <= ref))) or (sl and tp and sl >= tp):
        raise ValueError("Stop loss must be below the entry price and take profit above it.")
    delay = float(d.get("delay") or 0)
    if not 0 <= delay < float("inf"):
        raise ValueError("Entry delay must be 0 or more seconds.")
    return {"delay": delay, "type": kind, "amount": amount, "limit": limit if kind == "LIMIT" else None,
            "sl": sl, "tp": tp, "slippage": slip}

def round_length(series):
    return cached(f"/series/{quote(series, safe='')}", 3600)["intervalSeconds"]

def create_order(u, m, index_set, cfg, event, ends, source, series=None):
    not_before = 0
    if cfg.get("delay"):
        if not series or not ends:
            raise ValueError("Entry delay only works on time-window markets.")
        length = round_length(series)
        if cfg["delay"] >= length:
            raise ValueError(f"Entry delay must be under {length} seconds.")
        not_before = ts(ends) - length + cfg["delay"]  # counted from round start
    precision = m.get("decimalPrecision", 2)
    if cfg["limit"] and abs(cfg["limit"] - round(cfg["limit"], precision)) > 1e-9:
        raise ValueError("Entry price has too many decimals for this market.")
    with lock:
        amount = min(cfg["amount"], u["cash"])
        if amount < 1:
            raise ValueError("Paper balance is below 1 USDT.")
        u["cash"] -= amount  # funds are locked, as on a real exchange
        t = {**cfg, "notBefore": not_before, "amount": amount, "id": len(u["trades"]) + 1, "source": source, "time": now(),
             "marketId": m["id"], "market": event, "option": m["title"], "ends": ends,
             "outcome": next(o["name"] for o in m["outcomes"] if o["indexSet"] == index_set),
             "indexSet": index_set, "precision": precision, "feeRateBps": m.get("feeRateBps", 0),
             "status": "PENDING", "invested": 0, "shares": 0, "entry": None, "exit": None,
             "fee": 0, "value": 0, "pnl": 0, "reason": "", "filled": "", "closed": ""}
        u["trades"].append(t)
        log(u, f"Trade {t['id']} waiting for entry: {event}")
        touch(u, t)
    feed.subscribe(m["id"])
    return t

# ---------- automation ----------
def bot_step(u):
    b = u["bot"]
    if not b.get("running"):
        return
    if u["cash"] < 1:
        if not any(t["status"] in ACTIVE for t in u["trades"]):
            b.update(running=False, message="Stopped: balance used up")
            touch(u)
        return
    r = live_round(b["series"])
    if not r or not r.get("markets"):
        b["message"] = "Waiting for the next round"
        return
    m = r["markets"][0]
    b["message"] = f"Running on {r['title']}"
    with lock:  # one trade per market
        go = (b["running"] and m.get("tradingStatus") == "OPEN"
              and not any(t["marketId"] == m["id"] for t in u["trades"]))
    if go:
        evaluate(u, create_order(u, m, b["indexSet"], b["config"], r["title"], r["endsAt"], "BOT", b["series"]))

def monitor():
    tick = 0
    last = time.time()
    print(f"Monitoring {len(users)} accounts")
    while True:
        if time.time() - last > 60:
            for u in list(users.values()):
                if u["bot"].get("running"):
                    log(u, f"Bot was paused for {int(time.time() - last)}s (computer sleep or no network?)")
        last = time.time()
        for u in list(users.values()):
            jobs = [lambda u=u: bot_step(u)]
            for t in list(u["trades"]):
                if t["status"] in ACTIVE:
                    jobs.append(lambda u=u, t=t: evaluate(u, t))
                    if tick % 5 == 0:
                        jobs.insert(0, lambda u=u, t=t: settle(u, t))
            for job in jobs:
                try:
                    job()
                except Exception as e:  # one failing account never stops the others
                    print("Monitor:", e)
                    log(u, f"Error: {str(e)[:150]}")
        tick += 1
        time.sleep(1)

@app.post("/api/bot/start")
def bot_start():
    u, d = g.u, request.get_json()
    if not d.get("series"):
        raise ValueError("Auto mode needs a repeating up/down market.")
    cfg = parse_config(d)
    length = round_length(d["series"])
    if cfg["delay"] >= length:
        raise ValueError(f"Entry delay must be under {length} seconds.")
    with lock:
        u["bot"] = {"running": True, "series": d["series"], "indexSet": int(d["indexSet"]),
                    "config": cfg, "message": "Starting"}
        log(u, "Auto bot started")
        touch(u)
    return jsonify(ok=True)

@app.post("/api/bot/stop")
def bot_stop():
    u = g.u
    with lock:
        u["bot"].update(running=False, message="Stopped by you")
        log(u, "Auto bot stopped by you")
        for t in u["trades"]:
            if t["status"] == "PENDING" and t["source"] == "BOT":
                cancel(u, t, "BOT STOPPED")
        touch(u)
    return jsonify(ok=True)

@app.get("/api/series/<slug>")
def series_live(slug):
    r = live_round(slug)
    if not r:
        raise ValueError("No live round right now.")
    return jsonify(market=load_category(r["slug"]))

@app.post("/api/trade")
def trade():
    u, d = g.u, request.get_json()
    m = api(f"/markets/{int(d['marketId'])}")
    if m.get("tradingStatus") != "OPEN":
        raise ValueError("This market is not open for trading.")
    cfg = parse_config(d)
    t = create_order(u, m, int(d["indexSet"]), cfg, d.get("event", ""), d.get("ends"), "MANUAL", d.get("series"))
    evaluate(u, t)
    if t["type"] == "MARKET" and t["status"] == "PENDING" and time.time() >= t["notBefore"]:
        with lock:
            cancel(u, t, "NO LIQUIDITY")
        raise ValueError("Not enough liquidity within your slippage.")
    return jsonify(trade=t)

@app.post("/api/close/<int:trade_id>")
def close(trade_id):
    u = g.u
    t = find_trade(u, trade_id)
    if not t:
        raise ValueError("Trade not found.")
    if t["status"] == "PENDING":
        with lock:
            cancel(u, t, "MANUAL")
    elif t["status"] == "OPEN":
        on_book(u, t, get_book(t["marketId"], t["indexSet"], t["precision"]), force=True)
        if t["status"] == "OPEN":
            raise ValueError("Could not sell: round ended or not enough bids within slippage.")
    return jsonify(trade=t)

@app.get("/api/portfolio")
def portfolio():
    u = g.u
    with lock:
        trades = u["trades"]
        closed = [t["pnl"] for t in trades if t["status"] == "CLOSED"]
        return jsonify(user=u["name"], cash=u["cash"], trades=trades, bot=u["bot"], live=bool(API_KEY), summary={
            "locked": sum(t["amount"] for t in trades if t["status"] == "PENDING"),
            "profit": sum(p for p in closed if p > 0), "loss": sum(p for p in closed if p < 0),
            "realized": sum(closed),
            "unrealized": sum(t["pnl"] for t in trades if t["status"] == "OPEN")})

@app.get("/history")
def history_page():
    return app.send_static_file("history.html")

@app.get("/api/history")
def history():
    u = g.u
    with lock:
        return jsonify(user=u["name"], trades=u["trades"], events=u["events"])

@app.get("/export.csv")
def export():
    trades = g.u["trades"]
    out = io.StringIO()
    if trades:
        w = csv.DictWriter(out, fieldnames=list(dict.fromkeys(k for t in trades for k in t)))
        w.writeheader()
        w.writerows(trades)
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=trades.csv"})

@app.get("/")
def index():
    return app.send_static_file("index.html")

@app.errorhandler(Exception)
def on_error(e):
    code = getattr(e, "code", 400)
    if isinstance(e, requests.HTTPError):
        code = e.response.status_code
        msg = f"Predict API error {code}: {e.response.text[:200]}"
    else:
        msg = str(e)
    return jsonify(error=msg), code if isinstance(code, int) else 400

if __name__ == "__main__":
    print(f"Data source: {BASE}\nAccounts loaded from Neon: {len(users)}")
    print(f"API key: {len(API_KEY)} characters" if API_KEY else "API key: not set")
    print(f"Saving to Neon every {FLUSH_SECONDS:.0f}s when something changed")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # clean container stop: the batch is saved below
    feed.start()
    threading.Thread(target=monitor, daemon=True).start()
    threading.Thread(target=flusher, daemon=True).start()
    try:
        app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "5000")))
    finally:
        flush()