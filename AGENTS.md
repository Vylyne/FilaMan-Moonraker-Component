# Project rules

- Keep this a drop-in Moonraker component loaded through `[filaman]`.
- Preserve the FilaMan HTTP API, Moonraker notifications, remote methods,
  per-extruder assignments, consumption reporting, and printer synchronization.
- Expose Spoolman-compatible behavior for unmodified Moonraker clients without
  running a second consumption tracker or requiring a `[spoolman]` section.
- Keep fetched reference code, credentials, and live-printer snapshots in
  `gitignored/`; do not commit them.
- Use Python's standard-library unittest runner for compatibility tests:
  `py -3.14 -m unittest discover -s tests -v`.
- Before finishing, run the tests, `py -3.14 -m compileall -q filaman.py tests scripts`,
  and `git diff --check`.
- Check that the test printer is idle before restarting Moonraker. Back up any
  existing component/configuration before changing it, and report live checks
  separately from local test results.
