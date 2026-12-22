# Firefly III (self-hosted)

Docker Compose setup for a personal [Firefly III](https://www.firefly-iii.org/) instance, with the Data Importer and the Firefly Pico mobile front end.

## Services

| Service        | Image                             | Container              | URL                         |
|----------------|-----------------------------------|------------------------|-----------------------------|
| `app`          | `fireflyiii/core` (pinned)        | `firefly_iii_core`     | https://$TS_HOST      |
| `db`           | `mariadb` (pinned)                | `firefly_iii_db`       | internal only (port 3306)   |
| `importer`     | `fireflyiii/data-importer` (pinned) | `firefly_iii_importer` | https://$TS_HOST:8181 |
| `firefly-pico` | `cioraneanu/firefly-pico:dev` (digest) | `firefly_iii_pico`     | https://$TS_HOST:8282 |
| `cron`         | built from `cron/`                | `firefly_iii_cron`     | none (backups + daily cron) |
| `assistant`    | built from `assistant/`           | started by Claude Code | none (MCP over stdio)       |
| `assistant-http` | built from `assistant/`         | `firefly-iii-assistant-http-1` | https://$TS_HOST:8383/mcp (MCP over HTTP) |

The services are only reachable from the Tailscale network, over HTTPS. Docker publishes their ports on `127.0.0.1` only, and [`tailscale serve`](https://tailscale.com/kb/1312/serve) proxies them:

```bash
tailscale serve --bg --https=443  http://127.0.0.1:8080   # Firefly III
tailscale serve --bg --https=8181 http://127.0.0.1:8181   # Data Importer
tailscale serve --bg --https=8282 http://127.0.0.1:8282   # Firefly Pico
tailscale serve --bg --https=8383 http://127.0.0.1:8383   # Assistant (MCP over HTTP)
tailscale serve --bg --https=8686 http://127.0.0.1:8686   # Chat (web page)
tailscale serve --bg --https=8787 http://127.0.0.1:8787   # Dashboard (web page)
tailscale serve --bg --https=8787 --set-path=/chat http://127.0.0.1:8686   # Chat inside the dashboard
tailscale serve status
```

This needs MagicDNS, HTTPS certificates and Serve enabled on the tailnet, and `sudo tailscale set --operator=$USER` once. The serve config persists across reboots. The importer and Pico talk to Firefly III directly over the Docker network (`http://app:8080`). If the machine name changes, update `TS_HOST` and `APP_URL` in `.env`, then `docker compose up -d`.

Persistent data lives in named Docker volumes:

- `firefly_iii_db` — MariaDB data
- `firefly_upload` — attachments uploaded to Firefly III
- `pico_data` — Firefly Pico's local database
- `importer_logs` — the Data Importer's log, also mounted read-only in `cron` so that `import.sh` can tell whether an import worked

## Files

- `docker-compose.yml` — service definitions.
- `.env` — Firefly III core configuration (app key, DB connection, timezone, mail, etc.). **Not committed**; see [First-time setup](#first-time-setup).
  It also holds what Compose passes to the other services: `TS_HOST` (the machine's Tailscale name), `FIREFLY_III_ACCESS_TOKEN` and `ENABLE_BANKING_APP_ID` (Data Importer) and the optional `HEALTHCHECK_URL`, `IMPORT_HEALTHCHECK_URL`, `KEEP_DAYS` (backups). The MariaDB container reuses `DB_DATABASE` / `DB_USERNAME` / `DB_PASSWORD`.
- `.enablebanking.pem` — Enable Banking private key for bank sync. **Not committed.**
- `import/` — data importer configs used by the daily bank import. **Not committed.**
- `.api.env` — `FIREFLY_TOKEN`, a personal access token used by the `assistant` and the PEA valuation. **Not committed.**
- `patrimoine/objectifs.json` — savings goals, written by the assistant (`set_goal`). **Not committed**.
- `patrimoine/voyage.json` — optional starting point of the dashboard's **Voyage** page, which then keeps the trip it edits in `patrimoine/cairn/voyage.json` (name, `start`, `end`, `budget`, Firefly III `tag`, optional `piggy`); `voyage.example.json` shows the format. **Not committed**.
- `patrimoine/pea.txt` — PEA positions (see [PEA valuation](#pea-valuation)); optional, the valuation is skipped without it. **Not committed**; `patrimoine/pea.example.txt` shows the format.
- `cron/` — image, schedule, import and backup scripts for the `cron` service.
- `assistant/`, `.mcp.json` — MCP server that lets Claude Code read Firefly III (see [Assistant](#assistant)).
- `update/` — new image versions: weekly e-mail and one-command update (see [Updates](#updates)).
- `watchdog/` — hourly health check and monthly restore test, both by e-mail (see [Monitoring](#monitoring)).
- `bilan/` — monthly HTML review, commented by Claude Code and e-mailed (see [Monthly review](#monthly-review)); reviews are kept in `bilans/`, **not committed**.

## First-time setup

1. Get the official example config and save it as `.env`:
   ```bash
   curl -o .env https://raw.githubusercontent.com/firefly-iii/firefly-iii/main/.env.example
   ```
2. Edit `.env`:
   - `APP_KEY` — exactly 32 random characters (e.g. `head /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | head -c 32`).
   - `DB_HOST=db`, `DB_PORT=3306`, `DB_CONNECTION=mysql`, and `DB_DATABASE` / `DB_USERNAME` / `DB_PASSWORD` matching the `db` service.
   - `TS_HOST=<machine>.<tailnet>.ts.net` (added at the end), `APP_URL=https://<TS_HOST>`, `TZ` (currently `Europe/Paris`), `TRUSTED_PROXIES=**` (needed behind `tailscale serve`).
3. Start everything (and set up `tailscale serve`, see [Services](#services)):
   ```bash
   docker compose up -d
   ```
4. Open Firefly III and register the first user (it becomes the admin).
5. For the Data Importer: in Firefly III go to **Options → Profile → OAuth → Personal Access Tokens**, create a token, and put it in `.env` as `FIREFLY_III_ACCESS_TOKEN=<token>`. Then `docker compose up -d importer`. Give each use its own token name (`Importer`, `Assistant`, `Pico`) and never revoke or replace one that is in use: whatever uses it then fails with a 401 (see [Security notes](#security-notes)).
6. For Firefly Pico: open it on port 8282 and log in with a personal access token as well.

## Day-to-day

```bash
docker compose ps                    # status
docker compose logs -f app           # follow Firefly III logs
docker compose pull && docker compose up -d   # apply the versions in docker-compose.yml
docker compose restart importer      # restart a single service
docker compose down                  # stop (volumes are kept)
```

### Updates

Every image has a fixed version in `docker-compose.yml` (Pico follows its `dev` tag, pinned by digest), so `pull` never changes anything on its own. [update/update.py](update/update.py) (standard library only, run on the host) finds and applies new versions, for this stack:

```bash
python3 update/update.py check          # what has a newer version
python3 update/update.py apply          # update, one image at a time, asking each time
```

- **Notification:** a systemd user timer ([update/firefly-update.timer](update/firefly-update.timer)) runs `check --mail` every Saturday at 08:00 and e-mails the list, once per set of versions. Enable it with `bash update/install-timer.sh`. The mail uses the `MAIL_*` settings of `.env` (set them with `bash update/configurer-mail.sh`), to `MAIL_FROM` or `BILAN_TO`.
- **`apply`:** backs Firefly III up first (`backup.sh`), edits `docker-compose.yml` (or pulls the moving tag), runs `docker compose up -d --build`, waits until every container is healthy and the web page answers, and goes back to the previous version if it does not. A successful Firefly III update is committed (`git push origin master` to send it). It finds: Firefly III and the Data Importer (GitHub releases), MariaDB (same major), Pico (new `dev` build), and new builds of the moving Redis and MariaDB tags.
- **New major versions** (MariaDB 13, Redis 8...) are only reported, never applied: read the release notes first and go one major at a time.

MariaDB has `MARIADB_AUTO_UPGRADE=1`, so its system tables are upgraded when its version changes.

### Monitoring

Two scripts in [watchdog/](watchdog/) (standard library only, run on the host by systemd user timers) tell you when something silently stops working. They mail through the `MAIL_*` settings of `.env`. Enable both with `bash watchdog/install-timers.sh`.

- [watchdog.py](watchdog/watchdog.py), every hour: every container up and healthy (Popote included), the web pages (Firefly III, importer, Pico, Popote) answering, the Firefly III, Obsidian, Popote and other-apps (`~/sauvegardes-applis/`) backups less than 30 hours old, the `popote-ia` user service (Popote's AI assistant, checked only while enabled) active with a heartbeat less than 15 minutes old, no cron job failing for more than 6 hours (`daily.sh` leaves a `backups/.state/<job>.failed` marker), disk under 85 %. It mails once per set of problems, and once more when they are gone. `python3 watchdog/watchdog.py --print` only prints.
- [restore_test.py](watchdog/restore_test.py), on the 1st of each month: loads the latest dump of `backups/` into a throwaway MariaDB and compares it with the live database; mails the result.

It cannot warn you when the machine itself is off or offline: nothing runs then. Add an external ping (for example healthchecks.io, through `HEALTHCHECK_URL` and `IMPORT_HEALTHCHECK_URL` in `.env`) if you want that.

### Scheduled jobs

The `cron` service (built from [cron/](cron/)) runs [cron/daily.sh](cron/daily.sh) when it starts and then every hour (`Europe/Paris` time). It runs, in order, each daily job that has not run in the last 20 hours:

1. [cron/import.sh](cron/import.sh): bank import (see [Bank sync](#bank-sync));
2. [cron/valuation.sh](cron/valuation.sh): PEA valuation (see [PEA valuation](#pea-valuation));
3. [cron/backup.sh](cron/backup.sh): backup (see [Backups](#backups));
4. Firefly III's cron endpoint, for recurring transactions, bill reminders and auto-budgets. Compose reads `STATIC_CRON_TOKEN` (32 characters) from `.env`.

So the machine does not need to be on at night: a day it was off is caught up a few minutes after it boots. A failed job is retried about 2 hours later (not hourly: the bank allows about 4 fetches a day). Timestamps of the last runs are in `backups/.state/`; delete one to force that job on the next hour.

Run them by hand:

```bash
docker exec firefly_iii_cron daily.sh       # whatever is due
docker exec firefly_iii_cron import.sh
docker exec firefly_iii_cron valuation.sh
docker exec firefly_iii_cron backup.sh
docker exec firefly_iii_cron sh -c 'wget -qO- http://app:8080/api/v1/cron/$STATIC_CRON_TOKEN'
docker logs firefly_iii_cron        # output of past runs
```

### Bill reminders by e-mail

Firefly III sends bill reminders through the `MAIL_*` settings in `.env` (Gmail SMTP: `smtp.gmail.com`, port 587, `tls`). `MAIL_PASSWORD` is a Google [app password](https://myaccount.google.com/apppasswords), not the account password. After changing it: `docker compose up -d app`, then use **Options → Preferences → Notifications → Send test message**.

## Bank sync

The Data Importer pulls transactions from the bank through [Enable Banking](https://enablebanking.com/) (free for your own accounts: a production application activated by linking your accounts, in "restricted mode"). Access is read-only.

Once a day (see [Scheduled jobs](#scheduled-jobs)) `import.sh` POSTs to the importer's `/autoimport`, which runs each config in `import/` (last 5 days; transactions already in Firefly III are recognised by the bank's ID and skipped). Rules are applied on import. The importer's own e-mail report is off (`ENABLE_MAIL_REPORT=false`): an import that fails, such as an expired bank consent, is caught by `import.sh` (below) and by the [monitoring](#monitoring).

The importer answers "Seems to have worked" even when an import fails, so `import.sh` reads the importer's own log (the `importer_logs` volume, mounted read-only in `cron`) and treats any `ERROR` line written during the run as a failure, except the "Zero transactions" messages an empty period produces. A failed import is retried about 2 hours later and shows in `docker logs firefly_iii_cron`. Duplicates are avoided with `duplicate_detection_method: "cell"` in the import configs: the bank's transaction ID is looked up in Firefly III before anything is added.

Setup:

1. On the Enable Banking control panel, register a **production** application with redirect URL `https://<host>:8181/eb-callback`, keep the downloaded private key as `.enablebanking.pem` (mode 644: the importer runs as `www-data`), then *Activate by linking accounts*.
2. In `.env`: `ENABLE_BANKING_APP_ID` and `AUTO_IMPORT_SECRET` (32 random characters). The importer's `CAN_POST_AUTOIMPORT`, `IMPORT_DIR_ALLOWLIST` and `ENABLE_MAIL_REPORT` are set in `docker-compose.yml`; to have the importer e-mail its own report as well, set `ENABLE_MAIL_REPORT=true` there and add the importer's mail variables (`MAIL_MAILER`, `MAIL_HOST`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_ENCRYPTION`, `MAIL_DESTINATION`, `MAIL_FROM_ADDRESS`) to the importer's `environment:` block: it no longer reads `.env` as a whole.
3. Run one import by hand in the importer UI and download its configuration into `import/<name>.json`. Set its `date_range` to `partial` and `date_range_number` to `5`, otherwise it keeps asking for the fixed dates it was downloaded with (the bank then refuses it with a misleading "more than 90 days" error).
4. Optional: `IMPORT_HEALTHCHECK_URL` in `.env` for an alert when the daily import itself fails.

**Bank consent expires** (90 days for Crédit Agricole de Paris; each bank has its own config in `import/`). The failing import shows in the monitoring mail. To renew: run an import in the importer UI again, download the new configuration and replace the file in `import/`.

## Life insurance

An asset account whose name starts with `Assurance vie` counts as an investment. Nothing syncs it (bank sync only covers payment accounts): click it on the **Patrimoine** tab and enter its value; the gap is booked as an unrealised gain or loss (category `Valorisation`). Payments into it are entered as transfers.

## PEA valuation

Optional: skipped ("No /patrimoine/pea.txt, skipping") when `patrimoine/pea.txt` does not exist, which is the right setting without a PEA. The bank only reports the PEA's cash movements, not what its holdings are worth. Each day `valuation.sh` reads the positions in `patrimoine/pea.txt` (Yahoo Finance symbol and quantity per line, plus `especes` for cash), prices them, and books the gap between that market value and the balance of the `PEA - Boursobank` account: a deposit from *Plus-values latentes* or a withdrawal to *Moins-values latentes*, category *Valorisation*, tag `valorisation`. The account balance therefore always equals the PEA's value. Contributions are still entered as usual (as transfers from the current account).

Setup:

1. In Firefly III, create an asset account named `PEA - Boursobank` (or set `PEA_ACCOUNT`), and a personal access token (**Options → Profile → OAuth**, name it `Assistant`) that you put in `.api.env` (`chmod 600`) as `FIREFLY_TOKEN=<token>`. Run `docker compose up -d cron` afterwards: the container reads `.api.env` only when it is created.
2. Copy `patrimoine/pea.example.txt` to `patrimoine/pea.txt` and enter the positions. Find each symbol by searching the ISIN on [Yahoo Finance](https://finance.yahoo.com) (Paris listings end in `.PA`); only prices in euros are accepted.
3. **Before the first run**, make sure the account's balance equals the total contributed so far, so that only real gains are booked as *Plus-values latentes*.
4. `docker compose up -d --build cron`, then `docker exec firefly_iii_cron valuation.sh`.

After buying or selling, tell the assistant (`set_pea_position`) or edit `pea.txt` yourself (quantities and `especes`). `PEA_POSITIONS` and `PEA_ACCOUNT` override the file and account name.

## Assistant

[assistant/server.py](assistant/server.py) is an [MCP](https://modelcontextprotocol.io) server that gives Claude Code access to Firefly III, so finances can be asked about and kept in plain language ("how much did I spend on restaurants this summer?", "what is my net worth?", "can I afford a 600 € trip in March?", "put last week's uncategorised transactions in the right categories"). Its tools:

| Tool | Returns |
|------|---------|
| `net_worth` | net worth, split into everyday accounts, savings, investments and debts |
| `accounts` | every asset and liability account with its balance |
| `summary` | income, spending and savings over a period |
| `by_category` | spending or income per category over a period |
| `monthly_history` | income, spending and savings per month |
| `budgets` | each budget's amount, spent and left over a period |
| `upcoming_bills` | expected bill payments in the next days |
| `search_transactions` | transactions matching a Firefly III search query |
| `pea_positions` | PEA holdings at today's prices, with weights |
| `goals` | savings goals (a target balance on an account, optional deadline) with progress, pace and estimated date |
| `set_goal` ✏️ | creates or replaces a savings goal (an account balance target or a Firefly III piggy bank) in `patrimoine/objectifs.json` |
| `remove_goal` ✏️ | deletes a savings goal |
| `set_pea_position` ✏️ | sets the quantity held of a PEA position (or the cash) in `patrimoine/pea.txt` |
| `net_worth_history` | net worth at the end of each month, by group, with what was saved and the PEA's market moves |
| `projection` | net worth year by year over the next years, and when each family debt is cleared |
| `update_transaction` ✏️ | changes a transaction's category, budget, tags, description or notes |
| `create_transaction` ✏️ | records a withdrawal, deposit or transfer (rules are applied) |
| `set_budget` ✏️ | creates a budget or changes its automatic amount and period |
| `rules` | every rule (triggers and actions), in the order Firefly III runs them |
| `preview_rule` | past transactions a rule matches, without changing anything |
| `save_rule` ✏️ | creates a rule, or replaces the triggers and actions of an existing one |
| `apply_rule` ✏️ | runs a rule on past transactions |

The ✏️ tools change data: Claude Code asks before each call (unless the tool is allowed in `/permissions`), and the server tells Claude to spell out the change first. None of them deletes anything.

`net_worth_history` measures saving as the month's net worth change minus the PEA's unrealised gains, so money borrowed from family counts against it, unlike `monthly_history`. `projection` starts from today's balances and, unless told otherwise, assumes the user keeps saving the median of the last 12 months, paying into the PEA and repaying debts at the last 12 months' pace, with a 5 % yearly PEA return, 1.5 % on cash and savings and 2 % inflation. Each of these can be changed in the question ("and if I put 100 € a month in the PEA?").

Rules are how transactions get filed for good: they run on every new transaction, imports included. The groups run in order, so rules in a later group (such as *Budgets*, which sets a budget from the category) see what the earlier ones set.

Spending and income figures leave out the `Dette …` and `PEA …` accounts, so family debt adjustments and PEA valuations do not count as income or spending.

Claude Code starts it from [.mcp.json](.mcp.json) when a session opens in this directory (approve the `firefly` server on first use; `/mcp` shows its status). It runs in the `assistant` container on the Docker network, with `FIREFLY_TOKEN` from `.api.env` (see [PEA valuation](#pea-valuation)), and is rebuilt on each start, so changes to `server.py` apply to the next session. The `assistant` profile keeps `docker compose up` from starting it.

### Remote access

The `assistant-http` service runs the same server over streamable HTTP, always on, so any device on the tailnet can use it: `claude mcp add --transport http firefly https://$TS_HOST:8383/mcp`. It exposes the same tools, writes included, and has no authentication of its own: the tailnet is the only protection. Do not put it behind Tailscale Funnel. It is not usable from claude.ai connectors, which need a public URL.

### Dashboard

**Cairn** ([dashboard/app.py](dashboard/app.py)) is a web app in the spirit of Finary: https://$TS_HOST:8787. Its logo (a cairn of four pebbles) and icons are in `dashboard/static/` (`logo.svg`, `favicon.svg`, `icon-maskable.svg` and the PNGs made from it); `manifest.webmanifest` lets a phone install it on the home screen ("Add to Home Screen"). The name appears in `index.html`, `static/js/main.js` (page titles) and the manifest. It has eight tabs (sidebar on a computer, tab bar on a phone):

The menu has six sections, each datum shown in one place only; a section with several pages shows them as tabs under its title (every page keeps its own route, e.g. `#/invest`):

| Section | Tabs | Routes |
|---|---|---|
| Accueil | — | `overview` |
| Patrimoine | Comptes · Placements (PEA, life insurance) | `assets`, `invest` |
| Budget | Mois · Abonnements | `budget`, `recurring` |
| Transactions | — | `transactions` |
| Projets | Tirelires · Stratégie · Voyage | `goals`, `future`, `trip` |
| Bilans | — | `review` |

Speed: the Dockerfile bundles the page's modules and stylesheet with esbuild (`dist/`, three requests at load, hashed names under `/a/` cached for good); the server keeps connections open (HTTP/1.1) and the service worker serves the app from the device first. Without `dist/` (tests, development) the sources in `static/` are served as they are.

- **Accueil**: net worth with a hoverable curve (6 months, 1 year, 2 years), a few automatic insights ("À retenir"), the alerts and the next four payments. The **Personnaliser** button chooses which of these cards show and in what order (kept on the device).
- **Patrimoine › Comptes**: total of the assets, debts and the runway (cash and savings in months of average spending), allocation by asset class, how the assets evolved class by class, and one card per class (everyday accounts, savings, investments, debts) listing its accounts with sparklines and changes. Any Firefly asset account shows up there: `Dette …` names are debts, `PEA …` names are investments, a `savingAsset` role is savings.
- **Budget › Mois**: income, spending and saving of a month against the previous 3 months, a cash-flow diagram (Sankey: income sources, then Firefly budgets such as Vie courante or Loisirs, then categories), the budgets' limits (✎ changes a budget: its name, the limit Firefly III sets every month, and the limit of the month shown alone; « ＋ Budget » creates one, « Archiver » hides one), spending per category and income per source, and a **pace** curve: the month's cumulative spending day by day against the previous month. A category opens the Transactions tab filtered on it.
- **Transactions**: the transactions of a month, a preset period (30 days, 3, 6 or 12 months, since January) or two chosen dates, searchable (every word, ignoring case and accents, in the label, category, budget, accounts and notes; an amount such as `12,5` finds 12.50 €), filterable by category, budget and type, grouped by day (150 rows first, then « Afficher plus »), with the raw label, accounts and notes on click. « Modifier ou supprimer » changes any of its label, amount, date, category, budget and notes, or deletes it (only that split when the group has several). « Modifier la catégorie » lets you change its category and budget, and optionally create a Firefly rule (`description_contains`, in the group "Catégorisation automatique") that files the next ones the same way (a box offers to file the uncategorised transactions of the last 12 months that match too, up to 200, after showing how many and how much); PEA valuations are never touched. The donut, the budgets and the Sankey of the Budget tab, and the alerts, open this tab already filtered.
- **Bilans**: the monthly review of [Monthly review](#monthly-review) read in the page: headline, key figures, highlights, spending per category against the 3 previous months, budgets, largest expenses, the transactions still without a category (the ones filed since the review was written are dropped) with the suggested category and a button that applies it, one by one or all at once (it never replaces an existing category), net worth curve, advice and upcoming bills, with a link to the e-mail version. It reads `bilans/` (mounted read-only).
- **Patrimoine › Placements**: the life insurance contracts (value typed in, see [Life insurance](#life-insurance)); the PEA's value (positions of `patrimoine/pea.txt` at Yahoo Finance prices, mounted read-only, plus cash), the money paid in (non-"Valorisation" transfers to the `PEA …` accounts), the gain and its percentage, the yearly return (XIRR, from 3 months of history), dividends and fees (PEA transactions whose category contains "dividende", or "frais", "courtage" or "commission"; they are not counted as deposits), the return without the deposits, the same deposits simulated in an index ETF (`PEA_BENCHMARK`, default `CW8.PA`, label `PEA_BENCHMARK_LABEL`; Yahoo prices; both Yahoo hosts are tried, and when neither answers the last price seen is shown, marked "cours du jj/mm", until the dashboard restarts), value against contributions over time, positions with their day change, their purchase price and gain since purchase when the line of `pea.txt` carries `pru=PRICE` before its comment (sortable by value, gain or day; the assistant's `set_pea_position` takes `cost_price` for it), the allocation, a **dividends** card (what the last 12 months paid, and the same payments expected a year later, an estimate from last year only), a detail window per line (click a position: figures and price over 1 month, 1 year or 5 years, `GET /api/history`, only for symbols of `pea.txt`), and a **diversification** card (by asset class, zone or sector) read from `patrimoine/repartition.json` (see `repartition.example.json`; a line it does not describe is shown as "Non classé"). Without positions it shows how to add the first ones.
- **Copier pour une IA** (the two-sheets button in the header, or the search palette): a Markdown summary of the situation to paste into any AI for an occasional question (`GET /api/summary?parts=…`, `dashboard/summary.py`): accounts and net worth, income and spending of the last 6 complete months, budgets and subscriptions, piggy banks and trip, investments, profile and the dashboard's recommendations. Each part can be left out; the transactions of the last 60 days, whose bank labels carry names, are left out unless ticked. A question can be added under the text. Nothing is sent anywhere by the dashboard: the text is copied (or handed to the phone's share sheet).
- **On a phone** (under 760 px): one-line header, the three key figures side by side, the Transactions filters folded behind « Filtres », dialogs as bottom sheets, six equal tabs at the bottom.
- **Refunds and moves between own accounts**: a deposit is income only in the categories `INCOME_CATEGORIES` of `dashboard/firefly.py` (Salaire, Aide familiale, Ventes…) or with no category; a deposit in any other category (a friend paying their share, BlaBlaCar, « Remboursements ») is money given back: it is taken off the spending of its own category, the rest off the total (`figures.split_refunds`; Budget shows them under « Remboursements déduits »; the assistant's `summary` and `monthly_history` follow the same rule). Moves between the user's own accounts are put right after each import by `dashboard/owntransfers.py` (`POST /api/own-transfers`, called by `cron/daily.sh`; `{"action":"run","dry":true}` only lists): Livret A ⇄ current account (the Livret A is not synced; recognised by the bank's wording) become transfers, and a move between two synced banks (current account → Boursobank) imported on both sides becomes one transfer.
- **Assistant** (button at the bottom right, on every tab): the chat of the next section inside the page, with suggestions that depend on the open tab and the page and month being viewed sent as context. It posts to `/chat/ask` on the same origin: `tailscale serve --bg --https=8787 --set-path=/chat http://127.0.0.1:8686` routes that path to the chat service (the prefix is stripped), so the chat's own page on :8686 keeps working. It has the same tools as the chat, writes included, and asks before changing anything; the page forgets its cached data after each answer (and redraws the Voyage page). **History**: every conversation is kept by the chat service (one JSON file per conversation in `~/.local/state/firefly-chat/conversations/`, with its Claude session id, the 200 most recent kept), so the clock button of the panel lists them on any device, reopens one and continues it; the open one is picked up again after a reload. The history shows the question as typed, without the page context sent with it. API: `GET /chat/conversations`, `GET|DELETE /chat/conversations/<id>`, `POST /chat/ask` with `conversation` (and `text`, the question to show). The assistant sees the whole app: `dashboard_view` returns what any tab shows (overview, budgets, transactions, flow, alerts, recurring, goals, PEA and a line's history, monthly reviews, search, trip) and `dashboard_action` does what its forms do (piggy banks, categorising, adding, editing or deleting a transaction, budgets and their limits, bills, the trip); each question starts with what the user is looking at (tab, month, range, Transactions filters). Every write of the assistant, through Firefly III or its files, makes the dashboard drop its cache. Its `trip` and `trip_update` tools read and change the trip through the dashboard's own API (`DASHBOARD_URL`, default `http://dashboard:8787`), so it sees exactly what the Voyage page shows and edits it like its forms.
- **Projets › Voyage**: budget and follow-up of a trip, **entirely edited on the page**: « Créer un voyage » / « ✎ Modifier le voyage » (destination, dates, budget, Firefly III tag, piggy bank chosen or created; changing the tag renames it in Firefly III; « Nouveau voyage » starts over keeping the envelopes; « Supprimer »), « ＋ Enveloppe » and a click on an envelope (name, budget, type 🧳 booking / 📍 on the spot, tags, categories, accommodation, order, delete; « Créer les enveloppes habituelles » when there is none), a click on an expense (move it to an envelope — the page sets the envelope's tag, or category, in Firefly III — take it out of the trip, or put it back), « ＋ Dépense » (a trip expense recorded in Firefly III with the trip's and the envelope's tags) and « 🐷 Mettre de côté » (money into or out of the trip's piggy bank). `patrimoine/voyage.json` is only the starting point until something is saved. Counted: withdrawals dated within the trip (recurring bills left out) plus everything carrying the trip's Firefly III tag, whatever the date — tag flights, hotels and activities booked in advance. The page changes with the phase (`GET /api/trip`). *Before*: a countdown, what is still to finance (budget minus what is already paid minus what the trip's piggy bank holds, and the monthly amount until departure; a flight paid from the current account is not counted twice), one bar paid / saved / missing, what is booked and what may still be (`to_book`), the daily allowance on the spot, and a "before leaving" list (envelopes to book, money to put aside, spending in no envelope). *During*: what today still allows, what is spent on the spot against the plan, a projected total, and a bar per day against the daily budget. *After*: the cost against the budget and the cost per day. The expenses are listed by day with each day's total (12 first, then « Tout afficher »), bookings apart. Optional `enveloppes` split the budget (flights, accommodation, meals…): each has a budget and the `tags` and/or Firefly III `categories` whose expenses it takes (tag first, then category; the rest shows as « Non classé »). An envelope with only tags is a *booking* (🧳: paid once, no daily share, « À réserver » until something carries its tag); one with categories is spent *on the spot* (📍). The daily allowance only comes from the on-the-spot envelopes plus the part of the budget in no envelope, so an unbooked hotel is not counted as daily money. A booking envelope is **settled** as soon as something is paid in it (flights bought: nothing more to pay, its unused budget shows as « économisés » and is no longer asked to be saved); « Il reste des achats » keeps it open. **Accommodation** (the envelope marked `"nuits": true`, else the one named hébergement / hôtel / logement): a « Hébergement » card shows every night of the trip (paid, booked to pay, not booked), the nights left to book with what the budget still allows per night, and the stays; « Ajouter un hébergement » (or a click on a night) records a stay with its place, check-in, check-out, total price, whether it is paid on the spot, and the Firefly III payments of the trip that paid it (so the paid part is never typed). Once stays are recorded, the accommodation is expected to cost what they still owe plus, while nights are missing, the rest of its budget. The trip, its envelopes, the stays, the open envelopes and the expenses taken out live in the dashboard's only file of its own, `patrimoine/cairn/voyage.json` (mounted writable at `/data`, written atomically through `POST /api/trip`, actions `save_trip`, `delete_trip`, `save_envelope`, `move_envelope`, `delete_envelope`, `assign`, `exclude`, `add_expense`, `save_stay`, `delete_stay`, `envelope`; the stays of the older `voyage-plan.json` are picked up). The "still to finance" figure uses this forecast rather than the whole budget.
- **Projets › Stratégie**: planning rather than reporting. A *simulator* projects net worth month by month from the monthly saving (presets: 6-month average, last 3 complete months, last month), the share paid into the PEA, the yield of savings accounts and of the PEA, the horizon and an optional inflation correction (2 %/year); a band shows a prudent and an optimistic case (savings yield ∓0.5 point, PEA yield ∓3 points), and the headline splits the growth between contributions and returns. *Goals and piggy banks* are the active Firefly III piggy banks (plus, read-only, the account-balance goals of `patrimoine/objectifs.json`): progress, pace since the end of the month 3 months ago (the same window and figures as the assistant's `goals` tool), estimated arrival, and the monthly amount needed to meet the deadline, compared with the saving capacity. Piggy banks are created, edited, filled, emptied and deleted on the page (`POST /api/piggy`, which calls the Firefly III API), so Firefly III stays the single source of truth shared with the assistant (`piggy_bank_overview`, `set_piggy_bank`, `move_piggy_bank_money`); money put in a piggy bank stays on its account, and an account cannot give more than it holds beyond what other piggy banks already reserve. *Levers* show the average of the top expense categories and let you pick a 10, 20 or 30 % cut that is added to the simulated monthly saving.
- **Budget › Abonnements**: upcoming bill payments and monthly and yearly cost of the subscriptions (Firefly bills). A click on a bill or a payment edits it (name, amount or min/max, frequency, one due date) or deletes it; « ＋ Abonnement » adds one. These forms, like the Budget ones and the full transaction editor, go through `POST /api/transaction` (`update`, `delete`), `/api/budget` (`save`, `archive`) and `/api/bill` (`save`, `delete`) in `dashboard/manage.py`.

**Alerts** of the overview: budgets near or over their limit, bills due soon, thin runway, expenses far above the usual of their category (50 € minimum, 3 × the median, last 14 days), a subscription whose last payment changed price, an account whose piggy banks reserve more than its balance (opens Avenir, where each piggy bank of that account says so), and transactions without a category. **Search** (`Ctrl+K`, `/`) covers pages, categories, budgets and transactions; the eye button blurs every amount (private mode, kept on the device). The **theme** button (bottom of the sidebar, or the search palette) cycles automatic (follows the system), light and dark, kept on the device. **Keyboard**: `?` lists the shortcuts; `g` then `o p b t l a m r` changes page, `←` `→` change month on Budget and Transactions, `h` hides the amounts, `n` adds a transaction, and every transaction row opens with Enter or Space. **Touch**: swipe sideways to move between pages, pull down at the top to refresh, swipe a sheet or dialog down to close it (not on charts, form controls, scrolling areas or the assistant).

It reads the Firefly III API with the token of `.api.env`. A malformed query parameter (month, dates, period) is answered 400 with a message, a Firefly III failure 502; write bodies must be a JSON object without `NaN` or `Infinity`. The page sends one request per URL however many cards need it at the same time, and the server's cache keeps at most 400 keys (least recently used forgotten). The page carries a Content-Security-Policy: scripts only from the dashboard itself, plus the inline theme snippet of `index.html` allowed by its hash (computed at each request, so editing that snippet needs nothing else). Curves use monotone interpolation, so a line never shows a peak or dip that is not in the data. Changes "over 6 months / 1 year / 2 years" start from the net worth at the end of the month before the first one shown (`start` in `/api/data` for the oldest month). Its only writes are piggy banks (tirelires), the category/budget of a transaction with its optional rule, and new transactions typed by hand (the **＋** button, `n`, or the search palette: amount, label, date, everyday account, optional category and budget; Firefly III's rules still run on them), through the Firefly III API: `POST /api/piggy` and `POST /api/transaction` need a JSON body, an `X-Requested-With: dashboard` header and a same-site `Origin`, and validates the account, amount and date; the `patrimoine` folder is mounted read-only. The services are only reachable from the Tailscale network, over HTTPS. Docker publishes their ports on `127.0.0.1` only, and [`tailscale serve`](https://tailscale.com/kb/1312/serve) proxies them:

```bash
docker compose up -d --build dashboard
tailscale serve --bg --https=8787 http://127.0.0.1:8787
tailscale serve --bg --https=8787 --set-path=/chat http://127.0.0.1:8686   # the assistant, inside the page
```

#### Dashboard code and tests

The server is standard-library Python split by subject in `dashboard/`: `app.py` (HTTP server and routes), `firefly.py` (API access and shared helpers), `figures.py` (monthly figures, budgets, bills), `transactions.py` (search, categorising, quick add, rules, alerts), `invest.py` (PEA, Yahoo Finance), `goals.py` (goals and piggy banks), `reviews.py` (monthly reviews) and `ttlcache.py`. A module reaches another through its name (`firefly.api(...)`), never `from x import y`, so a test can replace a function in one place (`mock.patch.object(firefly, "api", ...)`) and every module sees it. The Dockerfile copies every `*.py`.

The page is plain ES modules (no build step) in `dashboard/static/js/`, served by `app.py` from `/js/`: `main.js` (entry: router, loading), one module per tab (`overview`, `assets`, `budget`, `transactions`, `invest`, `future`, `recurring`, `review`, `chat`), `edit.js` (transaction editor), `search.js`, `privacy.js`, `theme.js` (light/dark/auto), `keys.js` (shortcuts and their help), `layout.js` (overview cards), `line.js` (holding detail), `gestures.js` (touch), `tabs.js` (phone tab bar: four tabs and a "Plus" sheet), `state.js` (shared state, written through its setters because modules cannot reassign imports), `dom.js`, `format.js`, `consts.js`, `api.js`, and **`logic.js`**, the pure decisions of the page (projections, alerts, insights, year-over-year, sorting, CSV) with no DOM or fetch. When a module is added or removed, update `MODULES` in `static/sw.js` (a test checks it).

```bash
dashboard/tests/run.sh          # Python (host) + JavaScript (Docker, no network)
LINT=1 dashboard/tests/run.sh   # plus ESLint: undefined names, assignments to imports, unused variables
E2E=1 dashboard/tests/run.sh    # plus the end-to-end check below (the dashboard must be running)
```

`tests/test_app.py` covers the server (cache, figures, piggy-bank validation, and the real HTTP handler: Host and Origin checks, gzip, ETag, errors); `tests/js/*.test.mjs` cover `format.js` and `logic.js` with node's built-in runner.

`tests/e2e/e2e.sh` drives the **running** dashboard in headless Chrome (Playwright in Docker): every tab, month and range switch, search and filters, sorting, the simulator, the CSV export. It fails on any JavaScript error, on a page that scrolls sideways at 390 px, and on any difference with a recorded baseline of what the pages show. To check a refactor, record first and compare after: `dashboard/tests/e2e/e2e.sh --save`, change the code, rebuild (`docker compose up -d --build dashboard`), then `dashboard/tests/e2e/e2e.sh`. The baseline (`tests/e2e/baseline.json`) holds your figures, so keep it private, and record a new one when your data changes (a new transaction or month is a legitimate difference).

### Chat

[chat/app.py](chat/app.py) is a web page to ask the assistant questions from any browser on the tailnet, phone included: https://$TS_HOST:8686. Each question runs `claude -p` on the host (the Claude Code login, no API key) with only the `assistant-http` MCP server and no built-in tools; the conversation continues through the Claude session id kept by the page. It listens on 127.0.0.1 and has no login of its own: the tailnet is the only protection, and it can use the write tools, so Claude is told to ask for confirmation before changing anything. Install it like the timers:

```bash
systemctl --user link $PWD/chat/firefly-chat.service
systemctl --user enable --now firefly-chat.service
tailscale serve --bg --https=8686 http://127.0.0.1:8686
```

Set `CHAT_ALLOWED_HOSTS` in the unit to your `TS_HOST`.

## Monthly review

Every month, [bilan/bilan.sh](bilan/bilan.sh) e-mails an HTML review of the month that just ended: key figures (income, spending, what was really saved, net worth), spending per category against the 3 months before, largest expenses, budgets, net worth over 6 months, uncategorised transactions with a suggested category, bills due next month, and where the current pace leads in 5 years.

1. [bilan/data.py](bilan/data.py) gathers every figure from Firefly III, in the `assistant` container with the [assistant](#assistant)'s helpers.
2. Claude Code reads them and writes the comments only (summary, highlights, things to check, suggested categories, advice), as JSON following [bilan/schema.json](bilan/schema.json). Its instructions are in [bilan/prompt.md](bilan/prompt.md).
3. [bilan/render.py](bilan/render.py) lays both out as an e-mail (tables and inline styles, with a plain-text version), and [bilan/send_mail.py](bilan/send_mail.py) sends it through the `MAIL_*` settings in `.env`, to `MAIL_FROM` or `BILAN_TO` if set.

The figures, comments and e-mail are kept in `bilans/YYYY-MM.*` (git-ignored).

Claude gets no tools at all, only the figures in its prompt: it cannot change data.

It runs on the host, not in a container, so it uses the Claude subscription of the logged-in user. A systemd user timer starts it every day at 10:00, or at login if the machine was off then. It does nothing once the month's review exists, so a missed month or a failed run is caught up the next day.

Setup (once):

1. Install Claude Code in `~/.local/bin` (`curl -fsSL https://claude.ai/install.sh | bash`) and log in once (`claude`).
2. Enable the timer (the units stay in the repository; they expect it in `~/server/firefly-iii`):
   ```bash
   systemctl --user link ~/server/firefly-iii/bilan/firefly-bilan.service
   systemctl --user enable --now ~/server/firefly-iii/bilan/firefly-bilan.timer
   ```
3. Once, for this and the other user timers ([update](#updates), [watchdog](#monitoring)) to run without a login session: `sudo loginctl enable-linger $USER`. Their e-mails need the `MAIL_*` settings of `.env`.

By hand: `bilan/bilan.sh` (last month), `bilan/bilan.sh 2026-09` (another month), `FORCE=1 bilan/bilan.sh` (rebuild an existing review), `NO_MAIL=1 bilan/bilan.sh` (no e-mail). Logs: `journalctl --user -u firefly-bilan`.

## Backups

Each day (see [Scheduled jobs](#scheduled-jobs)) `backup.sh`:

1. dumps the database to `backups/firefly_YYYY-MM-DD.sql.gz` and, only when the `firefly_upload` volume holds at least one attachment, archives it to `backups/uploads_YYYY-MM-DD.tar.gz` (no file, no archive);
2. checks that the files can be read back (`gzip -t`, `tar t`), and keeps 14 days (`KEEP_DAYS` in `.env`).

`backups/`, `*.sql` and `*.sql.gz` are git-ignored. The backups are local, on the same disk as the data: they protect against a mistake or a bad update, not against the loss of the machine. Copy `backups/` somewhere else now and then (USB drive, another computer).

### Failure alerts (optional)

Add a healthchecks.io ping URL to `.env`:

```
HEALTHCHECK_URL=https://hc-ping.com/<uuid>
```

`backup.sh` reports its exit code to it after every run. Backups run whenever the machine is on (see [Scheduled jobs](#scheduled-jobs)), not at a fixed time, so on healthchecks.io use a **simple** schedule: period 1 day, grace time 2 days. You get an e-mail when a run fails, or when no backup has happened for 3 days. Apply with `docker compose up -d cron`.

### Restore

Firefly III, database, from a local dump:

```bash
gunzip -c backups/firefly_YYYY-MM-DD.sql.gz \
  | docker exec -i firefly_iii_db sh -c 'mariadb -u"$MYSQL_USER" -p"$MYSQL_PASSWORD" "$MYSQL_DATABASE"'
```

`python3 watchdog/restore_test.py --print` does a dry run of this every month (latest dump loaded into a throwaway database).

Attachments (only if an `uploads_*.tar.gz` exists for that day; none is made while there are no attachments):

```bash
docker run --rm -v firefly-iii_firefly_upload:/data -v "$PWD/backups":/backup alpine \
  tar xzf /backup/uploads_YYYY-MM-DD.tar.gz -C /data
```

(The volume prefix depends on the Compose project name; check it with `docker volume ls`.)

## Security notes

- Secrets live only in the git-ignored `.env`. Never put them back in `docker-compose.yml`.
- Ports 8080, 8181 and 8282 are bound to `127.0.0.1`: they are not reachable from the LAN, only through `tailscale serve`. Keep it that way.
- Every container drops all Linux capabilities and cannot gain new ones (`cap_drop: ALL` and `no-new-privileges` through the `x-hardened` block of `docker-compose.yml`); each service adds back only what its entrypoint needs (`cap_add`). If a new image refuses to start after an update, a missing capability is the first thing to check in `docker logs`.
- The repository is public: it must never contain a secret. `.env`, `.api.env`, `*.pem`, `import/`, `patrimoine/` and `backups/` are git-ignored; check `git status` before each push. The Tailscale host name appears in older commits, which is harmless: the services only answer on the tailnet.
- The host: SSH accepts keys only (`PasswordAuthentication no`, no root login, in `/etc/ssh/sshd_config.d/10-cle-seule.conf`) and `ufw` allows only Tailscale and the local network. Keep a working key before changing that file, or the machine can only be reached with a keyboard.
- `.enablebanking.pem` is mode 644 because the importer runs as `www-data` inside its container, and `.env` also reaches the Firefly III container (importer token). Both are accepted trade-offs of a single-user machine.
- Personal access tokens (`.api.env`, and `FIREFLY_III_ACCESS_TOKEN` in `.env`) can be revoked in Firefly III (Options > Profile > OAuth). Revoking one breaks what uses it: the importer, the assistant and the PEA valuation. The nightly import then fails and shows up in `docker logs firefly_iii_cron` and in the monitoring mail.
