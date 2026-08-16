"""Behavioral tests for the OctoPrint-independent SQLite state machine.

Every terminal attempt consumes glue. Success is the only outcome that changes
the expected next side.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest


def plate_named(state, name):
    return next(plate for plate in state["plates"] if plate["name"] == name)


def finish(store, outcome, name, **payload):
    data = {"name": name, "path": name, "origin": "local"}
    data.update(payload)
    store.start_attempt(data)
    return store.finish_attempt(outcome, data, threshold=30, warning_lead=5)


def test_first_open_creates_a_selected_two_sided_plate(store):
    state = store.snapshot()

    assert state["schema_version"] == 1
    assert state["revision"] == 1
    assert state["selected_plate"]["name"] == "Build Plate 1"
    assert state["selected_plate_id"] == state["selected_plate"]["id"]
    assert state["selected_plate"]["next_side"] == "A"
    assert set(state["selected_plate"]["sides"]) == {"A", "B"}
    for side in state["selected_plate"]["sides"].values():
        assert side["cycle_count"] == 0
        assert side["lifetime_count"] == 0
        assert side["status"] == "ok"
        assert side["remaining"] == 30
        assert side["progress"] == 0
    assert state["in_flight"] is None
    assert state["history"] == []
    assert state["undo_available"] is False


def test_success_counts_used_side_and_flips_every_time(store):
    first_result = finish(store, "success", "first.gcode")
    after_first = store.snapshot()

    assert first_result["changed"] is True
    assert after_first["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert after_first["selected_plate"]["sides"]["A"]["lifetime_count"] == 1
    assert after_first["selected_plate"]["sides"]["B"]["cycle_count"] == 0
    assert after_first["selected_plate"]["next_side"] == "B"
    assert after_first["history"][0]["side"] == "A"
    assert after_first["history"][0]["outcome"] == "success"
    assert after_first["history"][0]["advanced"] is True
    assert after_first["reminder"]["status"] == "ok"

    finish(store, "success", "second.gcode")
    after_second = store.snapshot()
    assert after_second["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert after_second["selected_plate"]["sides"]["B"]["cycle_count"] == 1
    assert after_second["selected_plate"]["next_side"] == "A"
    assert after_second["history"][0]["side"] == "B"


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_unsuccessful_attempts_count_but_do_not_flip(store, outcome):
    result = finish(store, outcome, "unsuccessful.gcode")
    state = store.snapshot()

    assert result["changed"] is True
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert state["selected_plate"]["sides"]["A"]["lifetime_count"] == 1
    assert state["selected_plate"]["next_side"] == "A"
    assert state["history"][0]["outcome"] == outcome
    assert state["history"][0]["advanced"] is False


def test_calibration_and_test_files_are_ordinary_counted_attempts(store):
    finish(store, "failed", "bed-level-calibration.gcode")
    finish(store, "cancelled", "first-layer-test.gcode")
    state = store.snapshot()

    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 2
    assert state["selected_plate"]["sides"]["A"]["lifetime_count"] == 2
    assert state["selected_plate"]["next_side"] == "A"
    assert {attempt["file"] for attempt in state["history"]} == {
        "bed-level-calibration.gcode",
        "first-layer-test.gcode",
    }


def test_duplicate_start_and_terminal_events_are_idempotent(store):
    payload = {"name": "same.gcode", "path": "same.gcode", "origin": "local"}

    assert store.start_attempt(payload)["changed"] is True
    assert store.start_attempt(payload) == {"changed": False, "duplicate": True}
    assert store.finish_attempt("success", payload)["changed"] is True
    assert store.finish_attempt("success", payload) == {
        "changed": False,
        "duplicate": True,
    }
    state = store.snapshot()
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert len(state["history"]) == 1

    # A real repeat of the same file has a fresh run and still counts.
    assert store.start_attempt(payload)["changed"] is True
    store.finish_attempt("success", payload)
    state = store.snapshot()
    assert state["selected_plate"]["sides"]["B"]["cycle_count"] == 1
    assert len(state["history"]) == 2


def test_named_plates_can_be_added_selected_and_renamed(store, store_module):
    default_id = store.snapshot()["selected_plate_id"]
    textured_id = store.add_plate("  Textured PEI  ")["plate_id"]
    state = store.snapshot()

    assert state["selected_plate_id"] == textured_id
    assert state["selected_plate"]["name"] == "Textured PEI"
    assert plate_named(state, "Build Plate 1")["id"] == default_id
    with pytest.raises(store_module.TrackerError, match="already exists"):
        store.add_plate("textured pei")

    store.rename_plate(textured_id, "Smooth PEI")
    store.select_plate(default_id)
    state = store.snapshot()
    assert state["selected_plate_id"] == default_id
    assert plate_named(state, "Smooth PEI")["id"] == textured_id
    assert [item["action"] for item in state["activity"][:2]] == [
        "plate_selected",
        "plate_renamed",
    ]


def test_archiving_selected_plate_selects_a_valid_remaining_plate(store):
    default_id = store.snapshot()["selected_plate_id"]
    added_id = store.add_plate("Spare Plate")["plate_id"]
    assert store.snapshot()["selected_plate_id"] == added_id

    store.archive_plate(added_id)
    state = store.snapshot()
    assert state["selected_plate_id"] == default_id
    assert state["selected_plate"]["id"] == default_id
    assert [plate["name"] for plate in state["plates"]] == ["Build Plate 1"]
    assert state["activity"][0]["action"] == "plate_archived"


def test_last_active_plate_cannot_be_archived(store, store_module):
    with pytest.raises(store_module.TrackerError, match="last active plate"):
        store.archive_plate(store.snapshot()["selected_plate_id"])


def test_plate_changes_are_locked_while_print_is_in_flight(store, store_module):
    default_id = store.snapshot()["selected_plate_id"]
    second_id = store.add_plate("Second Plate")["plate_id"]
    store.select_plate(default_id)
    store.start_attempt({"name": "running.gcode", "path": "running.gcode"})

    with pytest.raises(store_module.TrackerError, match="current print"):
        store.select_plate(second_id)
    with pytest.raises(store_module.TrackerError, match="current print"):
        store.archive_plate(second_id)
    state = store.snapshot()
    assert state["in_flight"]["plate_id"] == default_id
    assert state["in_flight"]["side"] == "A"


def test_correcting_inflight_side_changes_where_attempt_is_counted(store):
    plate_id = store.snapshot()["selected_plate_id"]
    payload = {"name": "wrong-side.gcode", "path": "wrong-side.gcode"}
    started = store.start_attempt(payload)

    store.correct_inflight_side("B", token=started["attempt_id"], plate_id=plate_id)
    assert store.snapshot()["in_flight"]["side"] == "B"
    store.finish_attempt("success", payload)

    state = store.snapshot()
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 0
    assert state["selected_plate"]["sides"]["B"]["cycle_count"] == 1
    assert state["selected_plate"]["next_side"] == "A"


def test_glue_application_resets_cycle_only_and_dismisses_reminder(store):
    plate_id = store.snapshot()["selected_plate_id"]
    store.adjust_count(plate_id, "A", 29)
    finish(store, "failed", "due.gcode")
    due = store.snapshot()
    assert due["selected_plate"]["sides"]["A"]["cycle_count"] == 30
    assert due["selected_plate"]["sides"]["A"]["lifetime_count"] == 30
    assert due["reminder"]["status"] == "due"

    store.apply_glue(plate_id, "A")
    reset = store.snapshot()
    assert reset["selected_plate"]["sides"]["A"]["cycle_count"] == 0
    assert reset["selected_plate"]["sides"]["A"]["lifetime_count"] == 30
    assert reset["selected_plate"]["sides"]["A"]["last_glued_at"] is not None
    assert reset["reminder"] is None


def test_warning_begins_five_uses_early_and_notifies_every_attempt(store):
    plate_id = store.snapshot()["selected_plate_id"]
    store.adjust_count(plate_id, "A", 24)
    result_25 = finish(store, "failed", "warning-25.gcode")
    result_26 = finish(store, "failed", "warning-26.gcode")
    state = store.snapshot()

    assert state["selected_plate"]["sides"]["A"]["status"] == "warning"
    assert result_25["notification"]["status"] == "warning"
    assert result_26["notification"]["status"] == "warning"
    assert len(state["reminders"]) == 1
    assert state["reminder"]["status"] == "warning"


def test_due_warning_repeats_without_blocking_or_changing_side(store):
    plate_id = store.snapshot()["selected_plate_id"]
    store.adjust_count(plate_id, "A", 29)
    result_30 = finish(store, "failed", "due-30.gcode")
    result_31 = finish(store, "failed", "due-31.gcode")
    state = store.snapshot()

    assert result_30["notification"]["status"] == "due"
    assert result_31["notification"]["status"] == "due"
    assert state["selected_plate"]["next_side"] == "A"
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 31
    assert state["selected_plate"]["sides"]["A"]["status"] == "due"
    assert len(state["reminders"]) == 1


def test_undo_success_restores_counts_side_and_reminder(store, store_module):
    finish(store, "success", "undo-me.gcode")
    before = store.snapshot()
    assert before["selected_plate"]["next_side"] == "B"
    assert before["undo_available"] is True
    assert before["reminder"] is not None

    store.undo_last_attempt()
    after = store.snapshot()
    assert after["selected_plate"]["next_side"] == "A"
    assert after["selected_plate"]["sides"]["A"]["cycle_count"] == 0
    assert after["selected_plate"]["sides"]["A"]["lifetime_count"] == 0
    assert after["history"][0]["undone"] is True
    assert after["undo_available"] is False
    assert after["reminder"] is None

    with pytest.raises(store_module.TrackerError, match="no recent print attempt"):
        store.undo_last_attempt()


def test_state_and_history_survive_a_new_store_instance(tmp_path, store_module):
    path = tmp_path / "persistent.sqlite3"
    first = store_module.TrackerStore(str(path))
    first.initialize()
    first.add_plate("Spring Steel")
    finish(first, "success", "persistent.gcode")

    reopened = store_module.TrackerStore(str(path))
    reopened.initialize()
    state = reopened.snapshot(can_manage=True)
    assert state["selected_plate"]["name"] == "Spring Steel"
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert state["selected_plate"]["next_side"] == "B"
    assert state["history"][0]["file"] == "persistent.gcode"
    assert state["can_manage"] is True
    assert any(item["action"] == "print_success" for item in state["activity"])


def test_concurrent_terminal_events_do_not_lose_counts(store):
    def record(number):
        payload = {
            "name": "failed-{}.gcode".format(number),
            "path": "failed-{}.gcode".format(number),
        }
        store.finish_attempt("failed", payload)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(record, range(12)))

    state = store.snapshot(history_limit=50)
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 12
    assert state["selected_plate"]["sides"]["A"]["lifetime_count"] == 12
    assert state["selected_plate"]["next_side"] == "A"
    assert len(state["history"]) == 12


def test_validation_rejects_invalid_outcomes_sides_and_adjustments(store, store_module):
    plate_id = store.snapshot()["selected_plate_id"]

    with pytest.raises(store_module.TrackerError, match="Unknown print outcome"):
        store.finish_attempt("mystery", {"name": "bad.gcode"})
    with pytest.raises(store_module.TrackerError, match="A or B"):
        store.set_next_side(plate_id, "C")
    with pytest.raises(store_module.TrackerError, match="between -10000 and 10000"):
        store.adjust_count(plate_id, "A", 0)
    with pytest.raises(store_module.TrackerError, match="no print in progress"):
        store.correct_inflight_side("B")


def test_snapshot_settings_control_status_progress_history_and_permissions(store):
    plate_id = store.snapshot()["selected_plate_id"]
    store.adjust_count(plate_id, "A", 8)
    store.set_next_side(plate_id, "B")
    state = store.snapshot(
        threshold=10, warning_lead=2, history_limit=1, can_manage=True
    )

    side_a = state["selected_plate"]["sides"]["A"]
    assert side_a["status"] == "warning"
    assert side_a["remaining"] == 2
    assert side_a["progress"] == 80.0
    assert state["settings"]["history_limit"] == 10
    assert len(state["activity"]) <= 10
    assert state["can_manage"] is True
