# Rawvault monitoring

Configure [repository Actions secrets and variables][secrets] in the steps
below. Notification credentials are available only to core or a notification
step. Feed subprocesses cannot inherit them.

1. **Set up Healthchecks.io.** Create seven checks on the [free plan][hc-plan],
   which supports up to 20. Use the same UTC cron as each ingest workflow and
   start with a two-hour grace period to cover runner delays and long ingests.
   Use each check's ping URL as the value for its corresponding Actions secret.

   To configure all seven from Windows, create a dedicated `rawvault`
   project, add the project's alert email integration, and create a read/write
   API key on the project's **Settings** page. Then run this in PowerShell
   7 from the repository and enter the key at the masked prompt.

   ```powershell
   pwsh -NoProfile -File scripts/setup_healthchecks.ps1 -Apply
   ```

   Omit `-Apply` to preview. The script creates missing checks, assigns the
   dedicated project's existing integrations to new checks, and uploads
   only the individual ping URLs to GitHub. It skips secret names already
   configured and reuses matching checks after an interrupted run. Check the
   project's **Integrations** page to confirm email routing. You can revoke
   the temporary management key after setup.
   [Healthchecks Management API][hc-management]

   | Check | UTC cron | Actions secret |
   | --- | --- | --- |
   | California Grants | `17 */6 * * *` | `HEALTHCHECKS_CA_GRANTS_OFFERED_PING_URL` |
   | openFDA | `17 */6 * * *` | `HEALTHCHECKS_OPENFDA_PING_URL` |
   | Charity Commission | `17 */6 * * *` | `HEALTHCHECKS_UK_CHARITY_COMMISSION_PING_URL` |
   | UK FHRS | `17 */6 * * *` | `HEALTHCHECKS_UK_FHRS_PING_URL` |
   | SBA 7(a)/504 | `43 4 * * *` | `HEALTHCHECKS_SBA_7A_504_PING_URL` |
   | ACRA collection 2 | `43 4 * * *` | `HEALTHCHECKS_SG_ACRA_COL2_PING_URL` |
   | EPA ECHO and FRS | `43 3 * * 0` | `HEALTHCHECKS_EPA_ECHO_FRS_PING_URL` |

   Keep `HEALTHCHECKS_PING_URL` unset for independent checks. It is a fallback
   when a feed-specific URL is absent. Check-in phases are `/start`, success
   at the check URL, and `/fail` with a short redacted reason. Unchanged runs
   send success. A missing check-in can catch a cancelled run or lost runner.
   [Healthchecks ping API][hc-api]

2. **Choose push channels.** Sign in to [ntfy][ntfy-web-app], subscribe to a
   topic, and reserve it with other users' access set to **Deny all**. Topic
   reservations on hosted ntfy.sh require a [paid plan][ntfy-pricing].
   Create a publishing access token under **Account → Access tokens**.
   Set `NTFY_TOPIC_URL` and `NTFY_TOKEN` for
   [authenticated publishing][ntfy-publish]. Use separate subscriber access
   for your phone and browser. Urgent alerts use priority 5 and link to the
   Actions run. Digests use priority 2.
   Install [Pushover][pushover-clients], sign in on your phone, and register
   a **Rawvault** [application][pushover-app]. Add the dashboard's User Key
   as `PUSHOVER_USER_KEY` and the app's API token as `PUSHOVER_APP_TOKEN` for
   [Emergency delivery][pushover-api] when ntfy is unavailable or unset.
   Pushover retries every five minutes until acknowledgement or one hour.
   You can also use [Healthchecks' Pushover integration][hc-pushover] for
   missed schedules. For silent digest
   fallback, send `/newbot` to BotFather, open your bot's chat and send
   `/start`. Read `message.chat.id` from the bot's private `getUpdates`
   response and set `TELEGRAM_CHAT_ID`. Set `TELEGRAM_BOT_TOKEN` to the bot
   token from BotFather. With ntfy configured, a successful ntfy delivery
   satisfies the alert. To use Pushover for every urgent alert, leave the
   ntfy topic unset and use Telegram for the optional digest. Set the Actions
   variable `RAWVAULT_ALERT_EXCLUDED_FEEDS` to a comma-separated list if more
   known endpoint failures need suppression. `fcc_uls` is already excluded
   from urgent endpoint paging and stays visible in the audit. Endpoint
   alerts compare each new run with the previous available audit. Start a
   fresh audit dispatch when testing alerts for a new break.
   [Telegram Bot API][telegram]

3. **Enable notifications on each device.** On Android, subscribe to the
   topic in ntfy and allow notifications. Open Android's app notification
   settings and enable sound on the high-priority channel. If available and
   desired, let that channel override Do Not Disturb. For Pushover, allow
   notifications and use its alarm sound option if your device allows alarms
   through Do Not Disturb. On iOS, allow notifications and sounds under
   **Settings → Notifications → ntfy** and allow the app in your Focus if
   desired. ntfy priority 5 requests urgent delivery. For alerts that must
   sound through Silent mode or Focus, enable **Critical Alerts** in the
   iOS notification settings for Pushover and follow its Emergency sound
   settings. On Windows, open the ntfy web app in Edge or Chrome, subscribe,
   grant site notification permission, and optionally install it as a PWA.
   Under **Settings → System → Notifications**, enable the browser or PWA.
   Keep the PWA running or leave a supported browser session active. Pushover
   also offers a desktop web client.
   [ntfy mobile][ntfy-mobile] · [ntfy web and PWA][ntfy-web] ·
   [Pushover Critical Alerts][pushover-critical] · [Pushover clients][pushover-clients]

4. **Choose dashboard hosting.** The daily workflow reads the compacted
   metadata rebuilt from private R2. It uses the existing `VAULT_STORAGE_MODE`,
   `VAULT_CLOUD_BUCKET`, and `VAULT_CLOUD_REGION` variables and the
   `VAULT_CLOUD_ENDPOINT`, `VAULT_CLOUD_ACCESS_KEY_ID`, and
   `VAULT_CLOUD_SECRET_ACCESS_KEY` secrets. By default, download
   `rawvault-status` from the run summary under **Artifacts**. Signed-in users
   with repository read access can download it, including readers of a public
   repository. For Cloudflare hosting, create a dedicated Worker in your
   chosen account and set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_WORKER_NAME`
   as Actions variables. Create a token scoped to that account with Workers
   Scripts edit access and save it as `CLOUDFLARE_API_TOKEN`. For private
   viewing, enroll the account in Zero Trust before publishing, open
   **Workers & Pages → your Worker → Access → Protect this Worker behind
   Access → All traffic**, and apply an authentication policy that allows
   your identity. The [Zero Trust Free plan][cf-free] supports up to 50 users.
   Test the URL in a signed-out window before sharing it. If you opt into a
   public GitHub Pages site instead, choose **Settings → Pages → Source →
   GitHub Actions**, use `actions/upload-pages-artifact` with `status_site/`
   as the path, and call `actions/deploy-pages` in a dedicated job with
   `pages: write` and `id-token: write`. The supplied workflow uses the
   standard Actions artifact when Cloudflare deployment is unconfigured.
   [Actions artifact access][artifacts] · [Workers Static Assets][cf-assets] ·
   [Protect Workers with Access][cf-access] · [GitHub Pages workflows][pages]

5. **Test the intended channels and dashboard.** With the chosen provider's
   credentials set in your local shell environment, send one test alert.

   ```sh
   uv run python -m rawvault.alerts test
   ```

   Append `--dry-run` to preview without credentials or a network request.
   In GitHub Actions, manually run **Daily archive report** once after
   configuring secrets to check the artifact or Worker URL. A manual run
   skips the digest. Scheduled reports send one silent digest at 07:30 UTC
   (13:00 IST) on the first attempt. CI transport tests use mocked requests.

## Reading the dashboard

The page and JSON include operational metadata only. `last_checked_at` is
the latest durable check. `last_success_at` is the latest completed poll
without a feed error or quarantine. `last_changed_at` advances when archive
content changes. Check, success, and change can occur at different times.
Quiet polls without a ledger heartbeat may leave the displayed check time
unchanged. The workflow link points to the most recent recorded Actions run
and stays blank until a durable event includes one.

Sizes sum the latest archived blob for each resource in the feed. The
previous size is the preceding archived snapshot when content changed. A
first capture has no baseline. A zero baseline can show a byte delta and no
percentage. The SHA-256 prefix denotes the latest changed resource. The
30-day history shows UTC days with durable runs. `status_size_swing_pct` in
`config/settings.yaml` controls the size-swing flag and defaults to 20%.
Explicitly expected drops do not raise that flag. On a machine with a local
or rebuilt catalog, `uv run rawvault build-status-page` writes the two
gitignored files under `status_site/`.

[secrets]: https://github.com/mailshreyanshp/rawvault/settings/secrets/actions
[hc-plan]: https://healthchecks.io/pricing/
[hc-api]: https://healthchecks.io/docs/http_api/
[hc-management]: https://healthchecks.io/docs/api/
[hc-pushover]: https://healthchecks.io/integrations/add_pushover/
[ntfy-web-app]: https://ntfy.sh/app
[ntfy-pricing]: https://ntfy.sh/#pricing
[ntfy-publish]: https://docs.ntfy.sh/publish/
[ntfy-mobile]: https://docs.ntfy.sh/subscribe/phone/
[ntfy-web]: https://docs.ntfy.sh/subscribe/pwa/
[pushover-api]: https://pushover.net/api
[pushover-app]: https://pushover.net/apps/build
[pushover-critical]: https://blog.pushover.net/posts/2024/1/sms
[pushover-clients]: https://pushover.net/clients
[telegram]: https://core.telegram.org/bots/api#getupdates
[artifacts]: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts
[cf-assets]: https://developers.cloudflare.com/workers/static-assets/get-started/
[cf-access]: https://developers.cloudflare.com/workers/configuration/cloudflare-access/
[cf-free]: https://www.cloudflare.com/plans/zero-trust-services/
[pages]: https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages
