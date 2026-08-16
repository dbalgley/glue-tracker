# Contributing

Thanks for helping improve Build Plate Glue Tracker. Small, focused changes with tests are easiest to review.

## Local setup

The plugin supports Python 3.7 and newer and targets OctoPrint 1.11.8. Use a virtual environment so development dependencies do not affect a printer installation.

```console
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[test]"
pytest
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.

The unit tests deliberately exercise the storage layer without requiring a running OctoPrint server. For plugin-level changes, also test manually on a disposable OctoPrint 1.11.8 instance and describe what you checked in the pull request. Do not use a production printer for initial validation.

## Behavior that changes must preserve

- A terminal attempt consumes one use from the plate and side captured for that attempt.
- Success consumes a use and flips to the opposite side.
- Failure and cancellation consume a use without flipping.
- Calibration and test jobs are not special-cased; their terminal attempts count.
- Glue warnings are advisory and repeat while a side remains near or past its limit.
- Plate names are unique after trimming surrounding whitespace.
- Storage updates that affect counters and history are atomic.

If you intentionally change one of these rules, update the tests, README, and changelog in the same pull request.

## Pull requests

1. Create a topic branch from the current default branch.
2. Add or update tests for observable behavior.
3. Run `pytest` locally.
4. Update `CHANGELOG.md` under **Unreleased** when the change affects users.
5. Explain manual OctoPrint testing accurately; it is fine to say it was not performed.

Do not commit virtual environments, generated distributions, printer logs, API keys, or tracker databases.

## Reporting bugs

Include the OctoPrint version, Python version, plugin version, terminal print outcome, selected plate and side, and the expected versus observed counter/flip behavior. Remove printer names, paths, tokens, and any other sensitive information from logs before sharing them.

