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
"""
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
        for uid, name, pw_hash, cash, bot in conn.execute(
                "SELECT u.id, u.username, u.password_hash, a.cash, a.bot "
                "FROM users u JOIN accounts a ON a.user_id = u.id ORDER BY u.id"):
            users[uid] = {"id": uid, "name": name, "hash": pw_hash, "cash": cash, "bot": bot,
                          "trades": [], "events": []}
        for uid, data in conn.execute("SELECT user_id, data FROM trades ORDER BY user_id, id"):
            users[uid]["trades"].append(data)
        conn.execute(
            "DELETE FROM events e USING (SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY id DESC) AS n "
            "FROM events) x WHERE e.id = x.id AND x.n > %s", (KEEP_EVENTS,))
        for uid, time_, message in conn.execute("SELECT user_id, time, message FROM events ORDER BY id"):
            users[uid]["events"].append({"time": time_, "message": message})
    return users


def create_user(name, pw_hash, cash):
    """Saves a new account right away. Raises NameTaken if the username exists."""
    try:
        with pool.connection() as conn, conn.transaction():
            uid = conn.execute("INSERT INTO users (username, password_hash) VALUES (%s, %s) RETURNING id",
                               (name, pw_hash)).fetchone()[0]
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