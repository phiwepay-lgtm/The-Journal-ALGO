# Why the last journal save failed — findings and what still needs updating

Status check run against the recovery export in this repo, the live journal
(`https://indexhtml-olive-delta.vercel.app/`), the Supabase project
`ptiwrvdkxwjonhkblfqh`, Notion, Dropbox, and the GitHub account. Everything below
is traced to a specific artefact; nothing is assumed.

## 1. The trades still exist — nothing was lost

`gold-journal-recovery.json` holds **40 trades**, 1 Oct → 23 Oct 2026, net
**+$303.20 / +74.37R** (18 "win", 15 "loss", 7 "be" as stored).

`python tools/journal_recovery.py check` reproduces:

| Check | Result |
| --- | --- |
| Trades decodable | 40 (the `trades` field is a *stringified* array) |
| Duplicate ids / externalIds | none |
| Screening images | 24 base64 JPEGs, all decode, all complete, 1.76 MiB |
| Trades missing entry/exit/P&L | none |
| Pre-extension rows without timestamps | 16 (dated by `date` + local `hour` only) |
| Outcome contradicts P&L | 6 |

## 2. Root cause of the failed save: the localStorage quota, not the app logic

* The journal is a single static `index.html` that persists state with
  `localStorage.setItem('tradingJournal_pro', JSON.stringify(state.trades))`.
* Without screenshots the 40 trades are **45 KiB**. With them the value is
  **2,479,392 characters ≈ 4.73 MiB**, which is **~95 % of the ~5 MiB per-origin
  DOM-storage budget** (browsers count it as UTF-16, so 2 bytes per character).
  The same origin also holds `tradingJournal_settings` and
  `tradingJournal_setups`.
* A `setItem` over quota throws `QuotaExceededError` and writes nothing, so every
  trade logged after the budget was reached disappeared on save — matching the
  report that the trade could not be saved.
* Partial-write failure is *not* the risk: `setItem` is atomic. The lost entries
  were never written.

So the fix has two halves: **stop storing screenshots inline** (upload them to
the `tc-media` bucket and keep a path, or keep only a thumbnail), and **restore
the 40 trades** into a store that isn't a 5 MiB per-origin bucket.

## 3. The cloud backup path is still unbuilt on the client

* Supabase project `ptiwrvdkxwjonhkblfqh` (`public.tc_data`: `user_id`, `key`,
  `value jsonb`, `device_id`, `updated_at`; RLS `own rows` = `auth.uid() = user_id`;
  `storage.buckets.tc-media` exists, private, **0 objects**).
* The nine keys the app is supposed to sync — `trades`, `accounts`,
  `transactions`, `settings`, `tradingRules`, `weeklyGoals`, `dailyJournal`,
  `visionBoard`, `importLog` — were written **once, on 15 Aug 2026 21:48**, by
  device `dev_8ro8j5ux`, and every array is still `[]`.
* One auth user exists (`a1d38023-…`, confirmed, last sign-in 15 Aug 2026). It is
  the same user the rows belong to.
* Conclusion: the "Cloud backup — Not signed in" banner in the live page is
  accurate. No cloud write has ever succeeded, so cloud backup was never a
  safety net for the October trades.

## 4. The journal's own code is not in GitHub — that is the blocker for a code fix

Repos checked: `trading-journal-pro` (an older 79 KB page with
`STORAGE_KEY = 'tradingJournal_pro'`, no `externalId` / `openedAt` — i.e. **pre-extension**,
last pushed 21 Nov), `TradeLogPro_Extension_FIXED-` (extension only: bridge,
Exness importer, `journal-patch/tradelog-import.js` — the journal-side half is a
patch meant for the journal page, never applied), `trading-brain-vercel`,
`chrome-extensions`, `dark-orders-pro`. GitHub code search for
`tradingJournal_pro` and for the live page's own "No saved trades found on this
browser origin" string returns **0 results**.

The extension's contract (`import-trade` → `import-result`) needs a matching
`message` listener in the page; the live page served today has **no
`addEventListener('message')` handler and no `externalId`**, so extension-sent
trades are not landing either.

## 5. Data-quality items to fix while restoring

Six trades whose stored `outcome` contradicts their P&L (the journal's own
"auto-detected result" reads P&L, so these rows will display inconsistently):

| id | date | P&L | stored outcome | should be |
| --- | --- | --- | --- | --- |
| 1792540880730 | 2026-10-07 | −4.78 | be | loss |
| 1792537970958 | 2026-10-06 | 0.00 | loss | be |
| 1792537186436 | 2026-10-05 | −4.72 | be | loss |
| 1792534958378 | 2026-10-02 | −5.81 | win | loss |
| 1792534697194 | 2026-10-02 | 0.00 | win | be |
| 1792534058521 | 2026-10-02 | −4.70 | win | loss |

Also normalise the symbol casing (`GOLD XAU/USD` on 24 rows vs `Gold XAU/USD` on
16) so pair filters don't split the same instrument in two.

## 6. Supabase auth needs one change before cloud restore works from the live site

`get_auth_config` for the project:

* `site_url = http://localhost:3000`, `uri_allow_list = ""`.
* Email confirmation is on (`mailer_autoconfirm = false`), captcha is on.

Email-link sign-in or recovery initiated from `indexhtml-olive-delta.vercel.app`
will redirect to `localhost:3000` until that domain is added to **Site URL /
Redirect URLs**. The OTP-code flow works without it. This is the one project-side
setting that blocks "sign in on the journal page → restore".

## 7. What still needs updating (ordered)

1. **Restore the 40 trades now** (no dependency on any of the above):
   `python tools/journal_recovery.py restore` prints a console snippet for the
   journal page that merges the export into `localStorage['tradingJournal_pro']`
   without overwriting existing rows. Do it on the browser profile that holds the
   journal. If it still throws `QuotaExceededError`, run
   `... slim --out journal-recovery-slim.json` (45 KiB, screenshots stripped) and
   restore that first.
2. **Move screenshots out of localStorage**: `tc-media` bucket already exists with
   per-user policies; store `screenshotPath` instead of a data URL. Until then
   each new trade with a screenshot costs ~100 KB of a 5 MiB budget.
3. **Commit the journal source to GitHub** (this is the real fix and can't be
   done from here): the live page is unversioned, so the `import-trade` listener,
   the cloud-save client, and the screenshot-upload change cannot be reviewed or
   deployed. A single `journal/` folder in this repo, deployed to Vercel, would
   unblock it.
4. **Finish the cloud backup client**: sign in on the page and write the nine
   `tc_data` keys (currently all `[]` from 15 Aug). Add the journal domain to
   Supabase Redirect URLs first (§6). Until that exists, cloud is not a backup.
5. **Apply `tradelog-import.js` to the journal page** so extension/MT5 imports
   produce closed rows (`exit`, `pnl`, `r`) instead of `—` / `+$0.00` / `Open`.
6. **Fix the six outcome contradictions** and the pair-name casing during restore.

## 8. Things checked that are *not* the problem

* Dropbox: account is connected and **empty** (recursive listing returns no
  entries) — no backup copy there.
* Notion: the "Trading Journal" page only embeds the live URL plus two child
  pages; no trade data.
* Vercel: the connector token is denied (`list_projects` → access denied), so
  deployment state could not be inspected from here. The site itself serves
  fine.
* `vercel.json` in this repo declares a **Next.js** project with
  `outputDirectory: .next`, but this repo contains no Next.js app (Python +
  Vite under `Trading Journal Analyszer /`). If that config is attached to a
  project it will build nothing usable.

## 9. Local analysis of the recovered trades

`journal_trades.csv` (generated, 40 rows) loads cleanly into **both** local
analyzers (`Trading Journal Analyszer /trade-journal` `load_journal`, and
`.../trade-journal-learning` `load_journal`): 40 rows, `rows_dropped = 0`,
`PL_R` sum 74.37.

`trade-journal` overview: 15 wins / 18 losses / 7 breakeven (the outcome field is
consistent here — it is computed from `PL_R`), win rate 37.5 %, total 74.37R,
profit factor 5.13, best 7.06R, worst −1.00R.
