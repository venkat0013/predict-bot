# Deploying to your own server with GitHub Actions

Every push to `main` copies the code to your server over SSH, rebuilds the Docker image there and restarts
the app. You can also run it by hand from the repo's **Actions** tab. The app's passwords live in a `.env`
file on the server, not in GitHub.

## One-time setup

**1. Add four secrets to GitHub** (repo > Settings > Secrets and variables > Actions > New repository secret)

| Secret | Value |
| --- | --- |
| `SSH_HOST` | the server's IP address |
| `SSH_PORT` | the SSH port (22 if you did not change it) |
| `SSH_USER` | the username on the server |
| `SSH_KEY` | the whole private key file, including the `-----BEGIN` and `-----END` lines |

The matching public key must already be in `~/.ssh/authorized_keys` on the server.

**2. Create the app's settings file on the server** (once)

```bash
ssh -p <port> <user>@<ip>
mkdir -p ~/predict-bot && nano ~/predict-bot/.env     # paste the contents of _env and fill it in
chmod 600 ~/predict-bot/.env
```

At minimum fill in `DATABASE_URL` (the Neon pooled connection string), `SESSION_SECRET` and
`PREDICT_API_KEY`. Set `COOKIE_SECURE=1` if people open the app over https, and keep it `0` for plain http.
`APP_BIND` decides who can reach the app: `127.0.0.1:5000` only from the server itself (use this with a web
server or proxy in front), `0.0.0.0:5000` from anywhere.

**3. Push to `main`.** The deploy runs in the Actions tab and ends with "The app is up".

The server user needs permission to run `docker` (be in the `docker` group, or be root).

## Roles, permissions and the admin console

Five roles, lowest to highest. Everyone, whatever the role, sees only their own trades, history and balance.

| Role | Can do |
|---|---|
| Viewer | Dashboard, history and CSV export (own data). Cannot trade or run the bot |
| Trader | Viewer plus paper trading, the auto bot and (reserved) strategies |
| Support | Dashboard plus the admin console: user list, reset passwords, sign users out, end sessions. Cannot trade |
| Admin | Trader plus Support plus create users, disable/enable, change roles, read the audit log |
| Owner | Everything, including deleting users |

Staff can only manage users whose role is **below** their own, can only hand out roles below their own, and can never
change their own account. So admins cannot touch other admins or the owner, and the owner cannot be removed by anyone.
Accounts made with "Create account" on the login page get `DEFAULT_ROLE` (viewer or trader).

**Where it lives.** `rbac.py` is the whole rulebook: `PERMISSIONS`, `ROLES` and `ROUTES` (endpoint to permission).
Every request is checked in `guard()` in `bot.py` against that table, on the server. An endpoint that is not in the
table is refused for everyone. The admin console's **Roles** tab draws the table from the same data.

**Adding a feature later:** add a permission in `rbac.py`, give it to roles, list the new endpoint in `ROUTES`.
(`strategies.view` and `strategies.manage` already exist for when strategy pages are added; nothing uses them yet.)

**Making the first owner.** Add `OWNER_USERNAME=<an existing username>` to `~/predict-bot/.env` on the server and run
`cd ~/predict-bot && docker compose up -d`. That account becomes owner because no owner exists yet. Then remove the
line. To start from nothing, set a new `OWNER_USERNAME` together with `OWNER_PASSWORD`; it is temporary and must be
changed at first login. Existing accounts become traders (anyone made admin earlier stays admin).

**Sessions.** A login lasts until `SESSION_IDLE_MINUTES` without activity (default 8 hours) or `SESSION_MAX_DAYS`
(default 14), whichever comes first. Changing or resetting a password, disabling an account or signing someone out
ends the affected sessions. Everyone can see and end their own sessions on `/account`.

**Audit log.** Logins, sign-ups, role changes, disabling, resets, deletes, session endings and password changes are
saved to Neon and shown in the console (Admin and Owner). Failed logins and refused requests are kept in memory only
(last 500), so a flood cannot fill the database.

**Login protection.** 5 wrong passwords for one username in 15 minutes (or 20 from one address in 10) blocks further
attempts for a while; a password reset lifts it. Passwords need 10 or more characters and may not contain the username
or be a very common one. The cookie is `HttpOnly`, `SameSite=Lax` and, with `COOKIE_SECURE=1`, `Secure` with the
`__Host-` prefix. Requests that change anything must come from the app's own pages. Responses carry security headers.

**Behind a web server or proxy:** set `TRUST_PROXY=1` so the app sees each visitor's real address, and make sure the
proxy passes `X-Forwarded-For`, `X-Forwarded-Proto` and `Host`. Use `COOKIE_SECURE=1` whenever people use https.

The tables for roles, sessions and the audit log are created automatically at the next start. Everyone has to log in
once more, because the old login cookies no longer exist.

## Good to know

- **One copy only.** Docker stops the old container before starting the new one, and the stop gets 40 seconds
  so the app can save its latest data to Neon first. A deploy takes about a minute of downtime.
- **Change a setting:** edit `~/predict-bot/.env` on the server, then run
  `cd ~/predict-bot && docker compose up -d` (Docker restarts the app and it saves first).
- **See the logs:** `cd ~/predict-bot && docker compose logs -f bot`
- **Roll back:** in the Actions tab open an older successful run and click **Re-run all jobs**.
- **The server must stay awake.** The bot only trades while the machine runs. If your InstaBox machine pauses
  when idle, the bot stops trading until it wakes. Check InstaBox's documentation for keeping a machine awake.
- **Host key:** the workflow trusts the server's key the first time it connects on every run. To pin it,
  add the output of `ssh-keyscan -p <port> <ip>` as a secret and write it to `~/.ssh/known_hosts` instead.
- **Build fails with `CERTIFICATE_VERIFY_FAILED`:** the server's network re-signs https traffic with its own
  certificate. The deploy already copies the server's trusted certificates into the image (`ca/` folder). If it
  still fails, run on the server `openssl s_client -connect pypi.org:443 -servername pypi.org </dev/null 2>/dev/null | openssl x509 -noout -issuer -dates`
  and `date`, and check the issuer name and that the clock is right.