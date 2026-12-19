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