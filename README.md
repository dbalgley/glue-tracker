# OctoPrint Build Plate Glue Tracker

Build Plate Glue Tracker is an OctoPrint plugin for keeping a simple, durable record of glue use on two-sided build plates. It is designed around one physical rule: after a successful print, flip the selected plate for the next print.

## Behavior

- Add and select named two-sided build plates from a dropdown.
- Track sides A and B independently for each plate.
- Count every terminal print attempt against the glue on the side that was active when that attempt began.
- Flip to the other side only after a successful print.
- Count failed and cancelled prints, but keep the same side selected afterward.
- Count calibration and test files exactly like any other G-code job.
- Warn whenever the active side is approaching or has reached its glue limit. Warnings are advisory and never block a print.
- Record glue application per side and restart that side's current glue cycle.
- Keep a history suitable for undoing or correcting an accidental action.

The default glue threshold is 30 uses per side. The default warning lead is 5, so the approaching-due warning begins at use 25. A due warning is shown from use 30 onward. Because warnings are advisory, they continue to appear whenever the affected side is used or selected until glue application is recorded.

### Print outcomes

| Terminal outcome | Active side use increases | Next side changes |
| --- | :---: | :---: |
| Successful | Yes | Yes |
| Failed | Yes | No |
| Cancelled | Yes | No |

For example, if Plate 1 starts on side A, a failed print increments A and leaves A active. A later successful print increments A and makes B the next side.

## Compatibility

The initial release targets OctoPrint 1.11.8 and Python 3.7 or newer. It uses OctoPrint's plugin entry-point mechanism and stores tracker state in the plugin's data area rather than in the installation directory.

## Install for development

Create and activate a virtual environment, then run:

```console
python -m pip install -e ".[test]"
pytest
```

To try the plugin in OctoPrint, install this checkout into the same Python environment as OctoPrint and restart OctoPrint:

```console
python -m pip install -e .
```

Once the project is published on GitHub, its repository URL can also be supplied to OctoPrint's Plugin Manager. A release URL should point at a tagged, reviewed revision rather than a moving development branch.

## Using the tracker

1. Open the Build Plate Glue Tracker interface and add a plate with a unique name.
2. Select the physical plate you have installed and confirm its next side.
3. Start the print. The plugin associates that attempt with the selected plate and side.
4. When the attempt reaches a terminal outcome, the plugin records one glue use. On success it advances to the opposite side; on failure or cancellation it does not.
5. When you reapply glue, record that action for the correct plate side to begin a fresh cycle.

Plate selection is locked while a job is running, so the attempt remains associated with the plate and side captured at its start. If the physical side is different, use the in-flight side correction before the job finishes.

## Data and recovery

Tracker state and history are persisted in SQLite. Back up the plugin data directory along with the rest of your OctoPrint configuration. Stop OctoPrint or use a SQLite-aware backup method before copying a live database.

If an event is recorded against the wrong plate or side, use the interface's correction or undo action rather than editing the database directly. Database files are implementation details and may change between releases.

## Development status

This project is in its initial development stage. Automated tests cover the pure storage and packaging behavior; they are not a claim of testing against a live printer or a live OctoPrint server. Before relying on it operationally, verify event handling and the interface on a non-critical printer running OctoPrint 1.11.8.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and [CHANGELOG.md](CHANGELOG.md) for release notes.

## License

MIT. See [LICENSE](LICENSE).

