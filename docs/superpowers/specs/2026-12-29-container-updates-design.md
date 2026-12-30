# Opt-in container update check

Owner approved 2026-12-29; reduced to check-only and approved 2026-12-30.

## Why
Part of merging MediaDash into Orama Server.

## Approaches
- Update from the user's compose files (built): the updater cannot trust those files. Rejected.
- Recreate containers through the Docker API (built): review found data-loss and
  settings-fidelity faults. Rejected for now.
- **Check only. Chosen.** Show which images have updates.

## Design
- Same image; an optional compose service `orama-updater` with the Docker socket,
  `network_mode: none`, talking to the web app over a Unix socket in a volume mounted
  read-only in the web app. Commented out by default; without it nothing changes.
- Separate container because socket access is root-equivalent even for code that only reads.
- The updater sends only GET requests to Docker. It never pulls, creates, stops or deletes.
- One operation: the cached list, with a background rescan. The caller supplies nothing
  that reaches Docker.
- Per compose-labelled container: up to date, update available (registry digest differs,
  or the local tag now points at a different image), or could not check (short fixed message, no raw
  daemon text). Pinned and locally built images are reported as such.
- No update command (dropped 2026-12-30): labels cannot show how a stack was started, so a
  generated command could be wrong. Show container, image and state; the owner updates the
  way they normally do. Wording claims only what the comparison shows.
- Dashboard admin login only, same origin. TV login and other origins refused.
  No update password: nothing can be changed.

## Not in this version
Updating, restarting, rollback, image cleanup, registry logins, schedules, notifications.

## Done when
Tests use a fake Docker API and fail on any non-GET request; cover off-by-default, TV and
cross-origin refusal and each state. A live smoke test lists a throwaway project. README documents setup. VERSION unchanged.
