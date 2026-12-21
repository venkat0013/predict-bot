"""Role-based access control: roles, permissions and which endpoint needs which permission.

To add a feature:  1. add its permission to PERMISSIONS   2. give it to the roles in ROLES
                   3. list its endpoint (the Flask function name) in ROUTES.
Nothing else needs to change. An endpoint missing from ROUTES is refused for everybody (fail closed).

Two separate questions are answered here:
  can(role, permission)      what a role may do at all
  outranks(actor, target)    whether one role may manage another user's account (strictly higher rank only)
Data ownership is separate again: trading data is always looked up through the signed-in user, never through
an id sent by the browser, so nobody can reach another user's trades with any role.
"""

PERMISSIONS = {  # name: what it allows (also shown in the admin console's Roles tab)
    "dashboard.view": "Open the dashboard, history and CSV export (own data)",
    "trade.place": "Place paper trades (own account)",
    "trade.close": "Close or cancel own trades",
    "bot.run": "Start and stop the auto bot (own account)",
    "strategies.view": "View strategies (reserved: no strategy pages exist yet)",
    "strategies.manage": "Create and edit own strategies (reserved)",
    "panel.open": "Open the admin console",
    "users.view": "See the user list",
    "users.create": "Create users",
    "users.disable": "Disable and enable users",
    "users.set_role": "Change a user's role",
    "users.reset_password": "Reset a user's password",
    "users.sign_out": "Sign a user out everywhere",
    "users.delete": "Delete users",
    "sessions.view": "See active sessions",
    "sessions.revoke": "End a user's session",
    "audit.view": "Read the audit log",
}

_TRADER = ["dashboard.view", "trade.place", "trade.close", "bot.run", "strategies.view", "strategies.manage"]
_SUPPORT = ["dashboard.view", "panel.open", "users.view", "users.reset_password", "users.sign_out",
            "sessions.view", "sessions.revoke"]

ROLES = {  # lowest to highest: the position is the rank
    "viewer": {"label": "Viewer", "perms": {"dashboard.view"}},
    "trader": {"label": "Trader", "perms": set(_TRADER)},
    "support": {"label": "Support", "perms": set(_SUPPORT)},
    "admin": {"label": "Admin", "perms": set(_TRADER + _SUPPORT +
              ["users.create", "users.disable", "users.set_role", "audit.view"])},
    "owner": {"label": "Owner", "perms": set(PERMISSIONS)},  # everything, including permissions added later
}
ORDER = list(ROLES)
SIGNUP_ROLES = ("viewer", "trader")  # the only roles the public create-account option may hand out

ROUTES = {  # Flask endpoint (function name) -> permission it needs
    # dashboard and market data
    "index": "dashboard.view", "history_page": "dashboard.view", "portfolio": "dashboard.view",
    "history": "dashboard.view", "export": "dashboard.view", "lookup": "dashboard.view",
    "market": "dashboard.view", "book_route": "dashboard.view", "series_live": "dashboard.view",
    # trading and bot
    "trade": "trade.place", "close": "trade.close", "bot_start": "bot.run", "bot_stop": "bot.run",
    # admin console
    "admin_page": "panel.open", "admin_roles": "panel.open", "admin_users": "users.view",
    "admin_create": "users.create", "admin_role": "users.set_role", "admin_disable": "users.disable",
    "admin_reset": "users.reset_password", "admin_signout": "users.sign_out", "admin_delete": "users.delete",
    "admin_sessions": "sessions.view", "admin_revoke": "sessions.revoke", "admin_audit": "audit.view",
}
PUBLIC = {"login_page", "api_login", "api_signup"}  # no login needed
SELF = {"account_page", "me_info", "me_password", "me_revoke", "me_others", "api_logout"}  # any signed-in user,
# and still open while a password change is required


def can(role, permission):
    return permission in ROLES.get(role, {}).get("perms", ())


def rank(role):
    return ORDER.index(role) + 1 if role in ROLES else 0


def outranks(actor_role, target_role):
    """Only a strictly higher role may manage another user, so admins cannot touch admins or the owner."""
    return rank(actor_role) > rank(target_role)


def assignable(actor_role):
    """Roles the actor may give out: only roles below their own."""
    return [r for r in ORDER if rank(r) < rank(actor_role)]


def permissions(role):
    return sorted(ROLES.get(role, {}).get("perms", ()))


def catalog():
    """Everything the admin console needs to draw the roles table."""
    return {"roles": [{"name": r, "label": ROLES[r]["label"], "rank": rank(r), "perms": permissions(r)} for r in ORDER],
            "permissions": PERMISSIONS}