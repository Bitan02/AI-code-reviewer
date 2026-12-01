# Deploying ReviewBot

Two ways to run ReviewBot on real pull requests. Both use the same code path
(`reviewbot.github.review_pr.review_pull_request`), so reviews look identical.

| | GitHub Action | GitHub App on Render |
|---|---|---|
| Setup | one workflow file + one secret | create an App, deploy a server |
| Runs on | GitHub's runners (free for public repos) | Render free web service |
| Comments appear as | `github-actions[bot]` | `your-app-name[bot]` |
| Fork PRs | no secrets for forks → no review (GitHub's safety rule) | works (App token, not the fork's) |
| Cold start | none | ~1 min after 15 idle minutes; redelivery covers it |

Neither one checks out or runs the PR's code. ReviewBot reads the diff through the API.

---

## A. GitHub Action (simplest)

1. Push this repository to GitHub (e.g. `Bitan02/AI-code-reviewer`).
2. In the repository you want reviewed: **Settings → Secrets and variables → Actions →
   New repository secret**: `GROQ_API_KEY`.
3. Copy [`docs/examples/reviewbot.yml`](examples/reviewbot.yml) to
   `.github/workflows/reviewbot.yml` in that repository (change the `uses:` owner if needed).
4. Open a PR. The job posts one review: a summary and inline comments.

The job is marked failed (exit 1) when the review is incomplete, so a partial review is
never a silent green tick. Budget: `budget-inr` input (default ₹10 per review).

## B. GitHub App + Render (the bot)

### 1. Create the App (github.com → Settings → Developer settings → GitHub Apps → New)
- **Webhook URL:** `https://<your-service>.onrender.com/webhook` (fill in after step 2,
  or use a placeholder and edit it later).
- **Webhook secret:** a long random string. Generate one with
  `python -c "import secrets; print(secrets.token_hex(32))"`.
- **Permissions:** Pull requests: *Read & write*; Contents: *Read-only*; Metadata: *Read-only*.
- **Subscribe to events:** *Pull request*.
- **Where can it be installed:** *Only on this account* (recommended).
- After creating it, note the **App ID** and **Generate a private key** (downloads a
  `.pem`). Keep the `.pem` outside the repo; `*.pem` is git-ignored anyway.

### 2. Deploy on Render
- Render dashboard → **New → Blueprint** → pick this repository. `render.yaml` defines the
  service (free plan, health check `/healthz`).
- Fill in the secret env vars Render asks for:
  - `GROQ_API_KEY`
  - `GITHUB_APP_ID`
  - `GITHUB_APP_PRIVATE_KEY`: paste the whole `.pem` content (multi-line is fine)
  - `GITHUB_WEBHOOK_SECRET`: same value as in the App
  - `REVIEWBOT_ALLOWED_OWNERS`: your GitHub username (comma-separated list). **Empty means
    the bot reviews nothing**: anyone can install a public App, and this stops strangers
    from spending your quota.
- Check `https://<service>.onrender.com/healthz` returns `{"ok": true, ...}`.

### 3. Install the App on a repository
App settings → **Install App** → choose the repo(s). Open a PR: the App's "Recent
Deliveries" page should show `202`, and the review appears within a few minutes
(`/status` shows recent jobs).

### 4. Turn on the redelivery sweeper (handles the free tier's sleep)
In **this** repository: Settings → Secrets and variables → Actions:
- secrets `REVIEWBOT_APP_ID` and `REVIEWBOT_APP_PRIVATE_KEY` (the `.pem` content);
- variable `REVIEWBOT_APP_DEPLOYED` = `true`.

`.github/workflows/redeliver.yml` then runs every 30 minutes and resends deliveries that
failed (for example, the one that arrived while the server was asleep).

## Cost and budget in deployment
- Groq's **free tier** has no billing, so the deployed bot cannot spend money; it is
  limited by rate limits instead (8K tokens/min, ~200K tokens/day for this model).
- The per-review cap (`REVIEWBOT_RUN_BUDGET_INR`) still applies and every review is logged.
  Render's free disk is wiped on redeploy, so the ledger there is per-deploy, not lifetime.
  The project-wide ₹500 ledger is the local one (`runs/ledger.jsonl`).

## Checking it works locally (no deployment)
```powershell
# review a real PR and print the result without posting (needs GITHUB_TOKEN and GROQ_API_KEY in .env)
uv run reviewbot pr --repo owner/name --number 1 --no-post --out runs/pr1.json

# run the webhook server locally
uv run uvicorn reviewbot.server:app --port 8000
```
