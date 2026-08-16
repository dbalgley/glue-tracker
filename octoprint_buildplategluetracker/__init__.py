"""OctoPrint Build Plate Glue Tracker plugin entry point."""

__plugin_name__ = "Build Plate Glue Tracker"
__plugin_version__ = "0.1.0"
__plugin_description__ = (
    "Track glue use and automatic side changes for named two-sided build plates."
)
__plugin_author__ = "Build Plate Glue Tracker contributors"
__plugin_license__ = "MIT"
__plugin_pythoncompat__ = ">=3.7,<4"


def __plugin_load__():
    """Load the OctoPrint-dependent implementation lazily.

    Keeping OctoPrint imports out of package import time lets the storage engine be
    tested without installing the full OctoPrint application.
    """

    from .plugin import BuildPlateGlueTrackerPlugin

    global __plugin_implementation__
    __plugin_implementation__ = BuildPlateGlueTrackerPlugin()

