"""Admin console (users, sessions, audit log, roles table) and the account page (password, own sessions).

Whether a role may call an endpoint at all is decided in bot.py's guard() from rbac.ROUTES.
What this file adds is the second check: even with the permission, you may only manage users whose role
is below yours, and never your own account.  Nothing here returns another user's trades or balance.
"""
import secrets
from flask import g, jsonify, request
from werkzeug.exceptions import Forbidden, NotFound
from werkzeug.security import check_password_hash, generate_password_hash
import auth, rbac, store


def register(app, users, by_name, lock, sessions, client_ip, start_session, start_balance):
    def body():
        return request.get_json(silent=True) or {}

    def who():
        return g.u["name"], client_ip()

    def find(uid):
        u = users.get(uid)
        if not u:
            raise NotFound("No such user.")
        return u

    def manage(uid):
        """The user to act on: not yourself, and only someone whose role is below yours."""
        u = find(uid)
        if uid == g.u["id"]:
            raise Forbidden("You cannot do that to your own account. Use the Account page, or ask someone above you.")
        if not rbac.outranks(g.u["role"], u["role"]):
            raise Forbidden("You can only manage users whose role is below yours.")
        return u

    def role_for(d):
        """A role the actor is allowed to hand out."""
        role = str(d.get("role", ""))
        if role not in rbac.assignable(g.u["role"]):
            raise Forbidden("You can only give roles below your own: " + ", ".join(rbac.assignable(g.u["role"])) + ".")
        return role

    def row(u):
        mine = sessions.of_user(u["id"])
        return {"id": u["id"], "name": u["name"], "role": u["role"], "disabled": u["disabled"],
                "mustChange": u["must_change"], "sessions": len(mine),
                "lastActive": max((s["seen"] for s in mine), default=None),
                "manageable": u["id"] != g.u["id"] and rbac.outranks(g.u["role"], u["role"])}

    def session_row(s):
        owner = users.get(s["uid"]) or {}
        return {"id": s["key"][:16], "user": owner.get("name", "?"), "role": owner.get("role", ""), "ip": s["ip"],
                "agent": s["agent"], "created": s["created"], "seen": s["seen"], "current": s["key"] == g.s["key"],
                "manageable": s["uid"] != g.u["id"] and rbac.outranks(g.u["role"], owner.get("role", ""))}

    # ---------- pages ----------
    @app.get("/admin")
    def admin_page():
        return app.send_static_file("admin.html")

    @app.get("/account")
    def account_page():
        return app.send_static_file("account.html")

    # ---------- roles ----------
    @app.get("/api/admin/roles")
    def admin_roles():
        return jsonify(**rbac.catalog())

    # ---------- users ----------
    @app.get("/api/admin/users")
    def admin_users():
        with lock:
            return jsonify(users=[row(u) for u in users.values()])

    @app.post("/api/admin/users")
    def admin_create():
        d = body()
        name, role = str(d.get("username", "")).strip().lower(), role_for(d)
        if not auth.USERNAME.match(name):
            raise ValueError(auth.USERNAME_HELP)
        if name in by_name:
            raise ValueError("That username is taken.")
        temp = secrets.token_urlsafe(12)  # shown once; the person must replace it at first login
        pw_hash = generate_password_hash(temp)
        try:
            uid = store.create_user(name, pw_hash, start_balance, role, must_change=True)
        except store.NameTaken:
            raise ValueError("That username is taken.")
        with lock:
            u = users[uid] = {"id": uid, "name": name, "hash": pw_hash, "role": role, "disabled": False,
                              "must_change": True, "cash": start_balance, "bot": {}, "trades": [], "events": []}
            by_name[name] = u
        actor, ip = who()
        auth.audit("user_created", actor, name, f"role {role}", ip, now=True)
        return jsonify(user=row(u), password=temp)

    @app.post("/api/admin/users/<int:uid>/role")
    def admin_role(uid):
        u, role = manage(uid), role_for(body())
        if role != u["role"]:
            store.update_user(uid, role=role)
            old, u["role"] = u["role"], role  # takes effect on the very next request
            actor, ip = who()
            auth.audit("role_changed", actor, u["name"], f"{old} to {role}", ip, now=True)
        return jsonify(user=row(u))

    @app.post("/api/admin/users/<int:uid>/disable")
    def admin_disable(uid):
        u, disabled = manage(uid), bool(body().get("disabled"))
        if disabled != u["disabled"]:
            store.update_user(uid, disabled=disabled)
            u["disabled"] = disabled
            if disabled:
                sessions.drop_user(uid)
                with lock:
                    u["bot"].update(running=False, message="Account disabled by staff")
            actor, ip = who()
            auth.audit("user_disabled" if disabled else "user_enabled", actor, u["name"], "", ip, now=True)
        return jsonify(user=row(u))

    @app.post("/api/admin/users/<int:uid>/reset-password")
    def admin_reset(uid):
        u = manage(uid)
        temp = secrets.token_urlsafe(12)
        pw_hash = generate_password_hash(temp)
        store.update_user(uid, password_hash=pw_hash, must_change=True)
        u["hash"], u["must_change"] = pw_hash, True
        sessions.drop_user(uid)
        auth.forget(("user", u["name"]))  # also lifts a login lockout
        actor, ip = who()
        auth.audit("password_reset", actor, u["name"], "", ip, now=True)
        return jsonify(user=row(u), password=temp)

    @app.post("/api/admin/users/<int:uid>/sign-out")
    def admin_signout(uid):
        u = manage(uid)
        sessions.drop_user(uid)
        actor, ip = who()
        auth.audit("signed_out", actor, u["name"], "all sessions", ip, now=True)
        return jsonify(user=row(u))

    @app.delete("/api/admin/users/<int:uid>")
    def admin_delete(uid):
        u = manage(uid)
        if str(body().get("confirm", "")).strip().lower() != u["name"]:
            raise ValueError("Type the username to confirm.")
        store.delete_user(uid)
        sessions.drop_user(uid)
        with lock:
            users.pop(uid, None)
            by_name.pop(u["name"], None)
        actor, ip = who()
        auth.audit("user_deleted", actor, u["name"], f"role {u['role']}", ip, now=True)
        return jsonify(ok=True)

    # ---------- sessions and audit log ----------
    @app.get("/api/admin/sessions")
    def admin_sessions():
        """Your own sessions and those of users below you."""
        with lock:
            rows = [session_row(s) for s in sorted(sessions.items.values(), key=lambda s: -s["seen"])]
        return jsonify(sessions=[r for r in rows if r["current"] or r["manageable"] or r["user"] == g.u["name"]])

    @app.post("/api/admin/sessions/<sid>/revoke")
    def admin_revoke(sid):
        s = sessions.find(sid)
        owner = users.get(s["uid"]) if s else None
        if not s or not owner:
            raise NotFound("That session has already ended.")
        if s["uid"] != g.u["id"] and not rbac.outranks(g.u["role"], owner["role"]):
            raise Forbidden("You can only end sessions of users whose role is below yours.")
        sessions.drop(s["key"])
        if s["key"] == g.s["key"]:
            g.clear_cookie = True
        actor, ip = who()
        auth.audit("session_revoked", actor, owner["name"], "", ip, now=True)
        return jsonify(ok=True)

    @app.get("/api/admin/audit")
    def admin_audit():
        return jsonify(events=list(reversed(auth.log))[:300])

    # ---------- account (every signed-in user, own data only) ----------
    @app.get("/api/me")
    def me_info():
        mine = sorted(sessions.of_user(g.u["id"]), key=lambda s: -s["seen"])
        return jsonify(user=g.u["name"], role=g.u["role"], perms=rbac.permissions(g.u["role"]),
                       assignable=rbac.assignable(g.u["role"]), mustChange=g.u["must_change"],
                       sessions=[session_row(s) for s in mine])

    @app.post("/api/me/password")
    def me_password():
        u, d = g.u, body()
        current, new = str(d.get("current", ""))[:200], str(d.get("new", ""))
        key = ("pw", u["id"])
        if auth.too_many(key, 5, 900):
            return jsonify(error="Too many wrong passwords. Wait 15 minutes and try again."), 429
        if not check_password_hash(u["hash"], current):
            auth.record(key)
            return jsonify(error="Your current password is wrong."), 400
        auth.check_password(new, u["name"])
        if new == current:
            raise ValueError("Choose a password different from the current one.")
        pw_hash = generate_password_hash(new)
        store.update_user(u["id"], password_hash=pw_hash, must_change=False)
        u["hash"], u["must_change"] = pw_hash, False
        sessions.drop_user(u["id"])  # every device is signed out, including this one, which gets a fresh session
        start_session(u)
        auth.forget(key)
        auth.audit("password_changed", u["name"], u["name"], "", client_ip(), now=True)
        return jsonify(ok=True)

    @app.post("/api/me/sessions/<sid>/revoke")
    def me_revoke(sid):
        s = sessions.find(sid)
        if not s or s["uid"] != g.u["id"]:
            raise NotFound("That session has already ended.")
        sessions.drop(s["key"])
        if s["key"] == g.s["key"]:
            g.clear_cookie = True
        auth.audit("session_revoked", g.u["name"], g.u["name"], "own session", client_ip(), now=True)
        return jsonify(ok=True)

    @app.post("/api/me/sign-out-others")
    def me_others():
        sessions.drop_user(g.u["id"], keep=g.s["key"])
        auth.audit("signed_out", g.u["name"], g.u["name"], "other devices", client_ip(), now=True)
        return jsonify(ok=True)