# Security

## Secrets that must never be committed

These are excluded by `.gitignore`. Double-check they are not tracked
before pushing to a public repository.

| File | What it is | Where it belongs |
|------|-----------|------------------|
| `*firebase-adminsdk*.json` / `firebase-service-account.json` | Firebase **service account private key** (full admin access to your project) | On the Pi only, at `/etc/petmonitor/`, `chmod 600` |
| `petmonitor.toml` | Device settings incl. notification tokens / SMTP credentials | On the Pi only (copy from `.example`) |
| `dashboard/firebase-config.js` | Your Firebase web config + device id | Local; deployed to Hosting but not committed |
| `*.db` / `state.json` | Local SQLite buffer + cached thresholds | On the Pi only |

`petmonitor.toml` now also holds notification secrets — your Pushover
token/user key and especially your **email SMTP credentials** (use a Gmail
*App Password*, never your real password). It is git-ignored; keep it that
way.

If a service account key is ever exposed (committed, pushed, shared),
**rotate it immediately**: Firebase Console → Project Settings → Service
Accounts → generate a new key and delete the old one.

### The Firebase web config is NOT secret

The `apiKey`/`appId` in `dashboard/firebase-config.js` are meant to ship in
client code. They identify your project, they do not grant access. Your data
is protected by the security rules below — which is why locking the rules
down matters more than hiding the web config.

## Access model

- The **Raspberry Pi** writes data using the **service account**, which has
  admin rights and bypasses security rules.
- The **dashboard (browser)** has no privileged credentials. It must sign in
  with Email/Password, and the rules only permit authenticated access.

## Before going live

1. Email/Password sign-in is enabled and a user account exists for each
   person (Firebase Console → Authentication).
2. `firestore.rules` and `storage.rules` are deployed and require
   `request.auth != null` (they do by default in this repo).
3. The service account key exists only on the Pi, `chmod 600`, never in git.
4. `petmonitor.toml` and `dashboard/firebase-config.js` were created from
   their `.example` templates and are git-ignored.

## Reporting

This is a hobby/open-source project. If you find a security issue, please
open an issue describing the problem (without including any secrets).
