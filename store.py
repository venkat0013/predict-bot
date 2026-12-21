"""Neon (Postgres) storage: users, paper balances, bot settings, trades and the activity log."""
import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id serial PRIMARY KEY,
  username text NOT NULL UNIQUE,
  password_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS accounts (
  user_id integer PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  cash double precision NOT NULL,
  bot jsonb NOT NULL DEFAULT '{}',
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS trades (
  user_id integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  id integer NOT NULL,
  status text NOT NULL,
  market_id bigint NOT NULL,
  data jsonb NOT NULL,
  PRIMARY KEY (user_id, id));
CREATE TABLE IF NOT EXISTS events (
  id bigserial PRIMARY KEY,
  user_id integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  time text NOT NULL,
  message text NOT NULL);
CREATE INDEX IF NOT EXISTS events_user ON events (user_id, id);
ALTER TABLE users ADD COLUMN IF NOT EXISTS role text NOT NULL DEFAULT 'trader';
ALTER TABLE users ADD COLUMN IF NOT EXISTS disabled boolean NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS sessions (
  session_key text PRIMARY KEY,
  user_id integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at double precision NOT NULL,
  last_seen double precision NOT NULL,
  expires_at double precision NOT NULL,
  ip text NOT NULL DEFAULT '',
  agent text NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS sessions_user ON sessions (user_id);
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY,
  time text NOT NULL,
  actor text NOT NULL DEFAULT '',
  action text NOT NULL,
  target text NOT NULL DEFAULT '',
  ip text NOT NULL DEFAULT '',
  detail text NOT NULL DEFAULT '');
"""
KEEP_AUDIT = 5000  # newest audit rows kept
KEEP_EVENTS = 2000  # newest activity lines kept per user

pool = None


class NameTaken(Exception):
    pass


def connect(url):
    """Open the connection pool and create the tables if they do not exist yet."""
    global pool
    # Neon's pooled connection string does not support prepared statements, hence prepare_threshold=None.
    # Neon closes idle connections when the database sleeps, so every connection is checked before use.
    pool = ConnectionPool(url, min_size=1, max_size=4, timeout=60, open=False,
                          kwargs={"autocommit": True, "prepare_threshold": None},
                          check=ConnectionPool.check_connection)
    pool.open(wait=True, timeout=60)  # the first call can take a few seconds while Neon wakes up
    with pool.connection() as conn:
        for statement in SCHEMA.split(";"):
            if statement.strip():
                conn.execute(statement)


def load_users():
    """Everything saved so far, as {user id: user}. Each user holds cash, bot, trades and events."""
    users = {}
    with pool.connection() as conn:
        for uid, name, pw_hash, role, disabled, must_change, cash, bot in conn.execute(
                "SELECT u.id, u.username, u.password_hash, u.role, u.disabled, u.must_change, a.cash, a.bot "
                "FROM users u JOIN accounts a ON a.user_id = u.id ORDER BY u.id"):
            users[uid] = {"id": uid, "name": name, "hash": pw_hash, "role": role, "disabled": disabled,
                          "must_change": must_change, "cash": cash, "bot": bot, "trades": [], "events": []}
        for uid, data in conn.execute("SELECT user_id, data FROM trades ORDER BY user_id, id"):
            users[uid]["trades"].append(data)
        conn.execute(
            "DELETE FROM events e USING (SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY id DESC) AS n "
            "FROM events) x WHERE e.id = x.id AND x.n > %s", (KEEP_EVENTS,))
        for uid, time_, message in conn.execute("SELECT user_id, time, message FROM events ORDER BY id"):
            users[uid]["events"].append({"time": time_, "message": message})
    return users


def create_user(name, pw_hash, cash, role="trader", must_change=False):
    """Saves a new account right away. Raises NameTaken if the username exists."""
    try:
        with pool.connection() as conn, conn.transaction():
            uid = conn.execute("INSERT INTO users (username, password_hash, role, must_change) "
                               "VALUES (%s, %s, %s, %s) RETURNING id", (name, pw_hash, role, must_change)).fetchone()[0]
            conn.execute("INSERT INTO accounts (user_id, cash) VALUES (%s, %s)", (uid, cash))
    except psycopg.errors.UniqueViolation:
        raise NameTaken()
    return uid


def write(snapshot):
    """Saves a batch: {user id: {"cash", "bot" (json text), "trades": [(id, status, market id, json text)],
    "events": [(time, message)]}}. One transaction per user. Returns the user ids that were saved.
    Stops early (returning who was saved) when Neon cannot be reached, so the rest can be retried."""
    saved = set()
    for uid, s in snapshot.items():
        try:
            with pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
                cur.execute("INSERT INTO accounts (user_id, cash, bot) VALUES (%s, %s, %s::jsonb) "
                            "ON CONFLICT (user_id) DO UPDATE SET cash = EXCLUDED.cash, bot = EXCLUDED.bot, "
                            "updated_at = now()", (uid, s["cash"], s["bot"]))
                cur.executemany("INSERT INTO trades (user_id, id, status, market_id, data) "
                                "VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (user_id, id) DO UPDATE "
                                "SET status = EXCLUDED.status, data = EXCLUDED.data",
                                [(uid, *t) for t in s["trades"]])
                cur.executemany("INSERT INTO events (user_id, time, message) VALUES (%s, %s, %s)",
                                [(uid, *e) for e in s["events"]])
            saved.add(uid)
        except (psycopg.OperationalError, PoolTimeout):
            break  # database unreachable: keep the rest for the next try
        except Exception as e:
            print(f"Neon rejected the data of user {uid}, skipped: {e}")
            saved.add(uid)  # retrying the same data would fail forever
    return saved


def update_user(uid, **fields):
    """Saves a change to one account right away. Only role, disabled, must_change and password_hash may change."""
    if not fields or set(fields) - {"role", "disabled", "must_change", "password_hash"}:
        raise ValueError("Unsupported account change.")
    columns = ", ".join(f"{k} = %s" for k in fields)  # names come from the fixed list above
    with pool.connection() as conn:
        conn.execute(f"UPDATE users SET {columns} WHERE id = %s", (*fields.values(), uid))


def delete_user(uid):
    """Removes the account with its balance, trades, activity and sessions."""
    with pool.connection() as conn:
        conn.execute("DELETE FROM users WHERE id = %s", (uid,))


def load_sessions():
    with pool.connection() as conn:
        rows = conn.execute("SELECT session_key, user_id, created_at, last_seen, expires_at, ip, agent "
                            "FROM sessions").fetchall()
    return [{"key": k, "uid": uid, "created": c, "seen": seen, "expires": e, "ip": ip, "agent": a}
            for k, uid, c, seen, e, ip, a in rows]


def save_session(s):
    with pool.connection() as conn:
        conn.execute("INSERT INTO sessions (session_key, user_id, created_at, last_seen, expires_at, ip, agent) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_key) DO NOTHING",
                     (s["key"], s["uid"], s["created"], s["seen"], s["expires"], s["ip"], s["agent"]))


def delete_sessions(keys):
    if keys:
        with pool.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE session_key = ANY(%s)", (list(keys),))


def touch_sessions(pairs):
    """pairs: [(session key, last seen)]"""
    if pairs:
        with pool.connection() as conn, conn.cursor() as cur:
            cur.executemany("UPDATE sessions SET last_seen = %s WHERE session_key = %s", [(t, k) for k, t in pairs])


def add_audit(rows):
    if rows:
        with pool.connection() as conn, conn.cursor() as cur:
            cur.executemany("INSERT INTO audit_log (time, actor, action, target, ip, detail) "
                            "VALUES (%(time)s, %(actor)s, %(action)s, %(target)s, %(ip)s, %(detail)s)", rows)


def load_audit(limit):
    """The newest rows, oldest first. Older ones beyond KEEP_AUDIT are removed."""
    with pool.connection() as conn:
        conn.execute("DELETE FROM audit_log WHERE id <= (SELECT COALESCE(MAX(id), 0) FROM audit_log) - %s",
                     (KEEP_AUDIT,))
        rows = conn.execute("SELECT time, actor, action, target, ip, detail FROM audit_log "
                            "ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    return [dict(zip(("time", "actor", "action", "target", "ip", "detail"), r)) for r in reversed(rows)]