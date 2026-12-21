"""Password rules, login throttling, server-side sessions and the audit log.

Sessions live in memory (like everything else here) and are written to Neon when they are created or ended,
so they survive a restart. Only the last-seen times are saved in batches, to let the free database sleep.
"""
import hashlib, hmac, re, secrets, time
from collections import deque
import store

# ---------- usernames ----------  (roles and permissions live in rbac.py)
USERNAME = re.compile(r"^[a-z0-9_.-]{3,32}$")
USERNAME_HELP = "Username: 3 to 32 letters, numbers, dots, dashes or underscores."
MAX_SESSIONS = 10  # per user; the oldest one is signed out when an eleventh starts

# ---------- passwords ----------
COMMON = {"password12", "password123", "password1234", "1234567890", "12345678910", "0123456789", "qwertyuiop",
          "qwerty1234", "qwerty12345", "iloveyou12", "letmein123", "welcome123", "admin12345", "abc1234567",
          "changeme123", "passw0rd123", "1q2w3e4r5t", "trustno1234", "predictbot", "paperpaper"}

def check_password(pw, name=""):
    """Length and obvious-guess checks only (long beats complicated). Raises ValueError with a plain message."""
    if not 10 <= len(pw) <= 128:
        raise ValueError("Password needs 10 to 128 characters.")
    low = pw.lower()
    if low in COMMON or (name and name in low) or len(set(low)) < 5:
        raise ValueError("That password is too easy to guess. Use a longer, less predictable one.")

# ---------- login throttling (in memory, per process) ----------
attempts = {}

def too_many(key, limit, window):
    now = time.time()
    recent = [x for x in attempts.get(key, []) if now - x < window]
    if recent:
        attempts[key] = recent
    else:
        attempts.pop(key, None)
    return len(recent) >= limit

def record(key):
    if len(attempts) > 20000:  # a flood of made-up names must not eat the memory
        attempts.clear()
    attempts.setdefault(key, []).append(time.time())

def forget(key):
    attempts.pop(key, None)

# ---------- audit log ----------
log = deque(maxlen=500)  # newest last; what the admin console shows
queue = []  # rows waiting to be saved to Neon

def audit(action, actor="", target="", detail="", ip="", persist=True, now=False):
    """Record who did what. persist=False keeps noisy events (failed logins) in memory only.
    now=True saves to Neon immediately (admin actions); otherwise it rides along with the next batch."""
    row = {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "actor": actor, "action": action,
           "target": target, "ip": ip, "detail": detail}
    log.append(row)
    if not persist:
        return
    if now:
        try:
            store.add_audit([row])
            return
        except Exception as e:
            print("Could not save the audit log yet:", e)
    queue.append(row)

def load_audit():
    log.extend(store.load_audit(log.maxlen))

# ---------- sessions ----------
class Sessions:
    def __init__(self, secret, idle_seconds, max_seconds, lock):
        self.secret, self.idle, self.max, self.lock = secret.encode(), idle_seconds, max_seconds, lock
        self.items = {}  # key -> {"key", "uid", "created", "seen", "expires", "ip", "agent"}
        self.seen_dirty, self.pending_delete = set(), set()

    def key(self, token):
        """What is stored. The cookie holds the random token; Neon never sees it, only this keyed hash."""
        return hmac.new(self.secret, token.encode(), hashlib.sha256).hexdigest()

    def alive(self, s, now):
        return now < s["expires"] and now - s["seen"] < self.idle

    def load(self):
        now = time.time()
        for s in store.load_sessions():
            if self.alive(s, now):
                self.items[s["key"]] = s
            else:
                self.pending_delete.add(s["key"])

    def create(self, uid, ip, agent):
        token, now = secrets.token_urlsafe(32), time.time()
        s = {"key": self.key(token), "uid": uid, "created": now, "seen": now, "expires": now + self.max,
             "ip": ip[:64], "agent": agent[:200]}
        with self.lock:
            self.items[s["key"]] = s
            mine = sorted(self.of_user(uid), key=lambda x: x["created"])
        self.drop(*[x["key"] for x in mine[:-MAX_SESSIONS]])
        try:
            store.save_session(s)
        except Exception as e:  # still works until the next restart
            print("Could not save the session to Neon:", e)
        return token

    def get(self, token):
        """The live session for a cookie value, or None. Counts as activity (saved at most once a minute)."""
        if not token or len(token) > 100:
            return None
        k, now = self.key(token), time.time()
        with self.lock:
            s = self.items.get(k)
            if s and self.alive(s, now):
                if now - s["seen"] > 60:
                    s["seen"] = now
                    self.seen_dirty.add(k)
                return s
        if s:
            self.drop(k)
        return None

    def of_user(self, uid):
        with self.lock:
            return [s for s in self.items.values() if s["uid"] == uid]

    def find(self, public_id):
        """Sessions are shown with only the first 16 characters of their key."""
        with self.lock:
            return next((s for s in self.items.values() if s["key"][:16] == public_id), None)

    def drop(self, *keys):
        keys = [k for k in keys if k]
        with self.lock:
            for k in keys:
                self.items.pop(k, None)
            self.pending_delete.update(keys)
        self.delete_pending()

    def drop_user(self, uid, keep=None):
        self.drop(*[s["key"] for s in self.of_user(uid) if s["key"] != keep])

    def delete_pending(self):
        with self.lock:
            keys = list(self.pending_delete)
        if not keys:
            return
        try:
            store.delete_sessions(keys)
            with self.lock:
                self.pending_delete.difference_update(keys)
        except Exception as e:  # retried with the next batch
            print("Could not remove sessions from Neon yet:", e)

    def purge(self):
        now = time.time()
        with self.lock:
            dead = [k for k, s in self.items.items() if not self.alive(s, now)]
        self.drop(*dead)

def pending(sessions):
    return bool(queue or sessions.seen_dirty or sessions.pending_delete)

def flush(sessions):
    """Save audit rows and last-seen times, and finish removing ended sessions. Safe to call any time."""
    sessions.purge()
    with sessions.lock:
        rows, queue[:] = list(queue), []
        seen = [(k, sessions.items[k]["seen"]) for k in sessions.seen_dirty if k in sessions.items]
        sessions.seen_dirty.clear()
    try:
        store.add_audit(rows)
        store.touch_sessions(seen)
    except Exception as e:
        print("Saving sessions and audit log failed:", e)
        with sessions.lock:
            queue[0:0] = rows
            sessions.seen_dirty.update(k for k, _ in seen)
    sessions.delete_pending()