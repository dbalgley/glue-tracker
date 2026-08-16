"""OctoPrint adapter for the Build Plate Glue Tracker state store."""

import os
import queue
import threading

import flask
import octoprint.plugin
from flask_login import current_user
from octoprint.access.permissions import Permissions

from .store import TrackerError, TrackerStore


TERMINAL_EVENTS = ("PrintDone", "PrintFailed", "PrintCancelled")
TRACKED_EVENTS = ("PrintStarted",) + TERMINAL_EVENTS


class BuildPlateGlueTrackerPlugin(
        octoprint.plugin.SettingsPlugin,
        octoprint.plugin.AssetPlugin,
        octoprint.plugin.TemplatePlugin,
        octoprint.plugin.StartupPlugin,
        octoprint.plugin.ShutdownPlugin,
        octoprint.plugin.EventHandlerPlugin,
        octoprint.plugin.BlueprintPlugin):

    def __init__(self):
        self._tracker_store = None
        self._store_lock = threading.RLock()
        self._event_queue = queue.Queue()
        self._worker = None
        self._stopping = threading.Event()

    def get_settings_defaults(self):
        return dict(threshold=30, warning_lead=5, notifications=True, history_limit=50)

    def get_assets(self):
        return dict(js=["js/buildplategluetracker.js"], css=["css/buildplategluetracker.css"])

    def get_template_configs(self):
        return [
            dict(type="navbar", custom_bindings=False),
            dict(type="tab", name="Build Plate Glue", custom_bindings=False,
                 template="buildplategluetracker_tab.jinja2"),
            dict(type="settings", name="Build Plate Glue Tracker", custom_bindings=False,
                 template="buildplategluetracker_settings.jinja2"),
        ]

    def is_blueprint_csrf_protected(self):
        return True

    def is_blueprint_protected(self):
        return True

    def is_template_autoescaped(self):
        return True

    def _store(self):
        with self._store_lock:
            if self._tracker_store is None:
                path = os.path.join(self.get_plugin_data_folder(), "tracker.sqlite3")
                self._tracker_store = TrackerStore(path)
                self._tracker_store.initialize()
            return self._tracker_store

    @staticmethod
    def _integer(value, default, minimum, maximum):
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = default
        return max(minimum, min(value, maximum))

    @staticmethod
    def _boolean(value, default=True):
        if isinstance(value, str):
            value = value.strip().lower()
            if value in ("false", "0", "no", "off"):
                return False
            if value in ("true", "1", "yes", "on"):
                return True
        return default if value is None else bool(value)

    def _normalize_settings(self, values):
        values = values or {}
        threshold = self._integer(values.get("threshold"), 30, 1, 10000)
        return {
            "threshold": threshold,
            "warning_lead": self._integer(
                values.get("warning_lead"), 5, 0, max(0, threshold - 1)),
            "notifications": self._boolean(values.get("notifications"), True),
            "history_limit": self._integer(
                values.get("history_limit"), 50, 10, 500),
        }

    def get_settings_version(self):
        return 1

    def _settings_snapshot(self):
        defaults = self.get_settings_defaults()
        values = {
            key: self._settings.get([key], merged=True)
            if self._settings is not None else default
            for key, default in defaults.items()
        }
        return self._normalize_settings(values)

    def on_settings_save(self, data):
        values = self._settings_snapshot()
        if isinstance(data, dict):
            values.update(data)
        sanitized = self._normalize_settings(values)
        octoprint.plugin.SettingsPlugin.on_settings_save(self, sanitized)
        if self._tracker_store is not None:
            self._push_state()

    @staticmethod
    def _authenticated():
        value = getattr(current_user, "is_authenticated", False)
        return bool(value() if callable(value) else value)

    @staticmethod
    def _can_manage():
        return bool(Permissions.SETTINGS.can())

    def _state(self, can_manage=None):
        settings = self._settings_snapshot()
        return self._store().snapshot(
            threshold=settings["threshold"],
            warning_lead=settings["warning_lead"],
            notifications=settings["notifications"],
            history_limit=settings["history_limit"],
            can_manage=can_manage,
        )

    def on_after_startup(self):
        self._store()
        self._start_worker()
        self._logger.info("Build Plate Glue Tracker is ready")

    def _start_worker(self):
        with self._store_lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._stopping.clear()
            self._worker = threading.Thread(target=self._event_loop,
                                            name="build-plate-glue-tracker", daemon=True)
            self._worker.start()

    def on_shutdown(self):
        self._stopping.set()
        self._event_queue.put(None)
        if self._worker is not None:
            self._worker.join(timeout=3)
        with self._store_lock:
            self._tracker_store = None

    def on_event(self, event, payload):
        # Event handlers are on OctoPrint's serial event queue, so only enqueue here.
        if event not in TRACKED_EVENTS:
            return
        self._start_worker()
        self._event_queue.put((event, dict(payload or {})))

    def _event_loop(self):
        while not self._stopping.is_set():
            item = self._event_queue.get()
            if item is None:
                break
            event, payload = item
            try:
                if event == "PrintStarted":
                    result = self._store().start_attempt(payload)
                else:
                    settings = self._settings_snapshot()
                    if event == "PrintDone":
                        outcome = "success"
                    elif event == "PrintCancelled" or str(
                            payload.get("reason", "")).lower() == "cancelled":
                        outcome = "cancelled"
                    else:
                        outcome = "failed"
                    result = self._store().finish_attempt(
                        outcome,
                        payload,
                        threshold=settings["threshold"],
                        warning_lead=settings["warning_lead"],
                    )
                if result.get("changed"):
                    self._push_state(result.get("notification"))
            except Exception:
                self._logger.exception("Could not process %s", event)
            finally:
                self._event_queue.task_done()

    def _push_state(self, notification=None):
        state = self._state()
        # Permission is request-specific and cannot be represented in a broadcast.
        state.pop("can_manage", None)
        message = {"type": "state", "state": state}
        if notification and self._settings_snapshot().get("notifications", True):
            message["notification"] = notification
        self._plugin_manager.send_plugin_message(self._identifier, message)

    @octoprint.plugin.BlueprintPlugin.route("/state", methods=["GET"])
    def blueprint_state(self):
        if not self._authenticated():
            return flask.jsonify(error="authentication required"), 401
        return flask.jsonify(self._state(can_manage=self._can_manage()))

    @octoprint.plugin.BlueprintPlugin.route("/command", methods=["POST"])
    def blueprint_command(self):
        if not self._authenticated():
            return flask.jsonify(error="authentication required"), 401
        if not self._can_manage():
            return flask.jsonify(error="SETTINGS permission required"), 403
        body = flask.request.get_json(silent=True)
        if not isinstance(body, dict):
            return flask.jsonify(error="a JSON object is required"), 400
        command = body.get("command")
        data = {}
        for nested in (body.get("payload"), body.get("data")):
            if isinstance(nested, dict):
                data.update(nested)
        data.update({key: value for key, value in body.items()
                     if key not in ("command", "payload", "data")})
        try:
            result = self._run_command(command, data)
            state = self._state(can_manage=True)
            if result.get("changed"):
                self._push_state(result.get("notification"))
            return flask.jsonify(state=state, notification=result.get("notification"))
        except TrackerError as exc:
            return flask.jsonify(error=str(exc)), 400
        except (TypeError, ValueError):
            return flask.jsonify(error="one or more command values are invalid"), 400

    def _run_command(self, command, data):
        store = self._store()
        if command == "add_plate":
            return store.add_plate(data.get("name"))
        if command == "select_plate":
            return store.select_plate(data.get("plate_id"))
        if command == "rename_plate":
            return store.rename_plate(data.get("plate_id"), data.get("name"))
        if command == "archive_plate":
            return store.archive_plate(data.get("plate_id"))
        if command == "set_next_side":
            return store.set_next_side(data.get("plate_id"), data.get("side"))
        if command == "apply_glue":
            return store.apply_glue(data.get("plate_id"), data.get("side"))
        if command == "adjust_count":
            return store.adjust_count(
                data.get("plate_id"), data.get("side"), data.get("delta"))
        if command == "correct_inflight_side":
            return store.correct_inflight_side(
                data.get("side"), token=data.get("token"),
                plate_id=data.get("plate_id"))
        if command == "undo_last_attempt":
            return store.undo_last_attempt()
        if command == "dismiss_reminder":
            return store.dismiss_reminder(data.get("reminder_id"))
        raise TrackerError("unknown tracker command")
