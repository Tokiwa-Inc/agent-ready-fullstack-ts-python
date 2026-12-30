# 0045. A check fetches nothing

Date: 2026-12-27

## Status

Accepted.

## Context

A check that downloads depends on a service that the change does not touch. When the service is
down or slow, the check fails on a correct tree. A warm cache hides the download, so it shows only
on a new machine, after a cache is cleared, or in CI.

## Decision

- **An install fetches.** `devtools/install.sh` installs both halves, the pinned gitleaks and the
  browsers it is given. `make db-images` pulls the container images of the database tiers.
- **Each tool that a check runs is pinned in the tree.** A package is in a lockfile. A release
  binary has a version and a hash, and `devtools/pinned.sh` fetches it and verifies it. It makes
  one request, to one address.
- **The commit gate runs with the network cut.** `devtools/gate.sh` reads
  `devtools/offline.env`. The file sends each proxy to a closed port on loopback, and it sets the
  offline switches of uv and pnpm. `tests/test_gate.py` holds this.
- **CI reads the same file for each check after the install.**
- **A check that finds a tool or an image absent fails.** It names the command that fetches it.
  `devtools/secrets.sh` does not download gitleaks, and the database tiers run
  `docker run --pull never`.

A dependency advisory report is a question to a live service. It is not a check of the tree, and
it does not run behind the cut.

## Considered options

- **Retry each download.** A retry hides a short outage and fails on a long one.
- **Fetch from a second address.** It hides a failing address as a retry does.
- **Cut the network in the operating system.** Linux and macOS need different tools, and some need
  privileges. A closed proxy port works for each developer. It does not stop a process that reads no
  proxy variable.

## Consequences

- A new check that needs a download fails on its first run, on each machine.
- After a change of a pinned version, run `make install` again.
- A first `make db-test` with Docker needs `make db-images`.
- An install can still fail when a registry is down.
