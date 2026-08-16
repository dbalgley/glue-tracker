"""Lightweight contract test for the OctoPrint adapter.

The real OctoPrint application is intentionally not a test dependency. Small
module stubs verify that the adapter imports, dispatches events, and calls the
public TrackerStore API that ships in the same wheel.
"""

import importlib
import sys
import types


def install_octoprint_stubs(monkeypatch):
    flask = types.ModuleType("flask")
    flask.jsonify = lambda *args, **kwargs: kwargs or args
    flask.request = types.SimpleNamespace(get_json=lambda silent=True: {})
    monkeypatch.setitem(sys.modules, "flask", flask)

    flask_login = types.ModuleType("flask_login")
    flask_login.current_user = types.SimpleNamespace(is_authenticated=True)
    monkeypatch.setitem(sys.modules, "flask_login", flask_login)

    plugin_module = types.ModuleType("octoprint.plugin")

    class SettingsPlugin:
        @staticmethod
        def on_settings_save(instance, data):
            return None

    class AssetPlugin:
        pass

    class TemplatePlugin:
        pass

    class StartupPlugin:
        pass

    class ShutdownPlugin:
        pass

    class EventHandlerPlugin:
        pass

    class BlueprintPlugin:
        @staticmethod
        def route(*args, **kwargs):
            return lambda function: function

    for mixin in (
        SettingsPlugin,
        AssetPlugin,
        TemplatePlugin,
        StartupPlugin,
        ShutdownPlugin,
        EventHandlerPlugin,
        BlueprintPlugin,
    ):
        setattr(plugin_module, mixin.__name__, mixin)

    octoprint = types.ModuleType("octoprint")
    octoprint.plugin = plugin_module
    monkeypatch.setitem(sys.modules, "octoprint", octoprint)
    monkeypatch.setitem(sys.modules, "octoprint.plugin", plugin_module)

    permissions = types.ModuleType("octoprint.access.permissions")
    permissions.Permissions = types.SimpleNamespace(
        SETTINGS=types.SimpleNamespace(can=lambda: True)
    )
    monkeypatch.setitem(sys.modules, "octoprint.access", types.ModuleType("octoprint.access"))
    monkeypatch.setitem(sys.modules, "octoprint.access.permissions", permissions)


class PluginManager:
    def __init__(self):
        self.messages = []

    def send_plugin_message(self, identifier, message):
        self.messages.append((identifier, message))


class Logger:
    def __init__(self):
        self.errors = []

    def info(self, *args):
        pass

    def exception(self, *args):
        self.errors.append(args)


def test_adapter_uses_canonical_store_and_maps_terminal_events(
    tmp_path, monkeypatch
):
    install_octoprint_stubs(monkeypatch)
    sys.modules.pop("octoprint_buildplategluetracker.plugin", None)
    module = importlib.import_module("octoprint_buildplategluetracker.plugin")

    plugin = module.BuildPlateGlueTrackerPlugin()
    plugin._settings = None
    plugin._identifier = "buildplategluetracker"
    plugin._plugin_manager = PluginManager()
    plugin._logger = Logger()
    plugin.get_plugin_data_folder = lambda: str(tmp_path)

    assert [item["type"] for item in plugin.get_template_configs()] == [
        "navbar",
        "tab",
        "settings",
    ]
    initial = plugin._state(can_manage=True)
    default_id = initial["selected_plate_id"]
    plugin._run_command("add_plate", {"name": "Textured PEI"})
    plugin._run_command("select_plate", {"plate_id": default_id})

    failed = {"name": "failed.gcode", "path": "failed.gcode", "origin": "local"}
    plugin.on_event("PrintStarted", failed)
    plugin._event_queue.join()
    plugin.on_event("PrintFailed", failed)
    plugin._event_queue.join()
    state = plugin._state()
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 1
    assert state["selected_plate"]["next_side"] == "A"

    successful = {"name": "done.gcode", "path": "done.gcode", "origin": "local"}
    plugin.on_event("PrintStarted", successful)
    plugin._event_queue.join()
    plugin.on_event("PrintDone", successful)
    plugin._event_queue.join()
    state = plugin._state()
    assert state["selected_plate"]["sides"]["A"]["cycle_count"] == 2
    assert state["selected_plate"]["next_side"] == "B"
    assert plugin._plugin_manager.messages
    assert plugin._logger.errors == []

    plugin.on_shutdown()
