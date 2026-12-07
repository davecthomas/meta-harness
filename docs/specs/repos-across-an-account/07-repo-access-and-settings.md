# 7. Repo access and Repo settings

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs no other part.

## Problem

- A task can start in a repo its goal's operator can no longer push to, and fail late.
- An org can hide its repos from Muxxy, and nothing says why a repo is missing.
- Repo settings lists only registered repos, and the registry refuses to drop an entry an open goal names.

## What we want

### Access

Before a task starts, Muxxy checks that the goal's operator can still push to the task's repo. Muxxy asks for access
only a person can give at every level.

| Need | Button | When |
|---|---|---|
| The goal's operator can no longer push to one of its repos | Act as me, or remove the repo once part 2 lets an operator remove one | Every level |
| An org hides its repos from Muxxy | Open GitHub's page for Muxxy's app, or GitHub's own link when it sends one | Every level |

An org hides its repos from Muxxy when it enforces SAML single sign-on, or when it blocks OAuth apps it has not
approved. GitHub's answer does not reliably tell the two apart, so Muxxy asks the same way for both. It asks when
GitHub refuses a repo the operator named, or when an account in the scope shows no repos in the reachable list. The
button opens GitHub's page for Muxxy's OAuth app (`github.com/settings/connections/applications/<client id>`). There
the operator authorizes single sign-on, or asks the org to approve the app. When GitHub's answer has an
`X-GitHub-SSO` header with a link, the button opens that link.

### Repo settings

- The repo registry becomes Repo defaults. An entry only overrides a default for its repo: tracker, checks and deploy
  job. Saving no longer refuses to drop an entry an open goal names.
- Repo settings, in each user's Settings, lists the repos the user can reach.
- With no deploy job set, the field says what Muxxy uses: the one check whose name contains "deploy".
- A task's checks come from, in order: its issue or draft; the goal owner's Repo settings; Repo defaults. That is
  today's order. The screens say it, so a person can tell which checks a task will run.
- In Configuration, Repositories becomes Repo defaults, and skill import picks from the admin's reachable repos.

## Pull requests

1. **The push check and the two access needs.**
2. **Repo defaults and Repo settings.**

## Checks

- The principles tests ask both needs at every level.
- Since no test calls GitHub, a person checks the org button by hand: once against an org that enforces SAML single
  sign-on, and once against an org that blocks unapproved OAuth apps.
- A console test covers Repo settings over reachable repos.
