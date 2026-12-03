#!/usr/bin/python3
# pylint: disable=too-many-lines
# pylint: disable=c-extension-no-member
import sys
import os
import os.path
import errno
import glob
import traceback
import logging
import logging.handlers
import time
from math import isfinite
from typing import List, Optional
from PyQt6 import QtGui, QtCore
from PyQt6.QtCore import Qt, QTimer, QFileSystemWatcher, pyqtSlot, QRunnable, QThreadPool
from PyQt6.QtGui import QAction, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QTabWidget,
    QWidget,
    QLabel,
    QVBoxLayout,
    QGridLayout,
    QInputDialog,
    QLineEdit,
    QPushButton,
    QComboBox,
    QGroupBox,
    QCheckBox,
    QSystemTrayIcon,
    QMenu,
    QScrollArea,
    QMessageBox,
    QSpinBox,
    QTextBrowser,
    QHBoxLayout,
    QFileDialog,
)

# Make it possible to run without installation
# pylint: disable=wrong-import-position
sys.path.insert(0, os.path.dirname(__file__) + "/..")
import legion_linux.legion
from legion_linux import graphics_mode, refresh_rate
from legion_linux.fan_curve_plot import FanCurvePlot
from legion_linux.legion import (
    LegionModelFacade,
    FanCurve,
    FanCurveEntry,
    FanCurveIO,
    FileFeature,
    IntFileFeature,
    SystemNotificationSender,
    DiagnosticMsg,
)

# Palette-based stylesheet so light and dark desktops both look right:
# only the accent colour is fixed. Font weights are never set on containers
# (Qt propagates a container font to its children, which would embolden
# every checkbox label).
APP_STYLESHEET = """
QWidget { font-size: 9.5pt; }
QScrollArea { border: none; background: transparent; }
QGroupBox {
    border: 1px solid palette(mid);
    border-radius: 6px;
    margin-top: 12px;
    padding: 12px 10px 8px 10px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    color: #2f81f7;
}
QTabWidget::pane { border: 1px solid palette(mid); border-radius: 6px; top: -1px; }
QTabBar::tab {
    padding: 7px 20px;
    margin-right: 2px;
    border: 1px solid transparent;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
}
QTabBar::tab:selected { border: 1px solid palette(mid); }
QTabBar::tab:hover { color: #2f81f7; }
QPushButton {
    min-height: 20px;
    padding: 5px 16px;
    border: 1px solid palette(mid);
    border-radius: 5px;
}
QPushButton:hover { border-color: #2f81f7; }
QPushButton:checked {
    background: #2f81f7;
    border: 1px solid #2f81f7;
    color: #ffffff;
}
QPushButton[accent="true"] {
    background: #2f81f7;
    border: 1px solid #2f81f7;
    color: #ffffff;
}
QPushButton[accent="true"]:hover { background: #1f6fe0; }
QPushButton[accent="true"]:disabled {
    background: palette(alternate-base);
    border: 1px solid palette(mid);
    color: palette(mid);
}
QLineEdit, QSpinBox, QComboBox {
    min-height: 20px;
    padding: 2px 5px;
    border: 1px solid palette(mid);
    border-radius: 4px;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #2f81f7; }
QLineEdit[mono="true"] { font-family: monospace; }
QCheckBox { spacing: 8px; padding: 2px 0; }
QLabel[role="section"] { color: palette(mid); }
QLabel[role="hint"] { color: palette(mid); }
QTextBrowser { font-family: monospace; font-size: 8.5pt; }
"""

# palette(mid) is fine for hints on a light window but too dark on a dark one,
# so the dark theme brightens the two text roles and the group borders.
DARK_STYLESHEET = (
    APP_STYLESHEET
    + """
QLabel[role="hint"], QLabel[role="section"] { color: #b3b3b3; }
QGroupBox { border-color: #4f4f4f; }
QTabWidget::pane { border-color: #4f4f4f; }
"""
)

# Captured before the theme is touched, so switching dark mode back off
# returns the window to exactly the look the desktop gave it.
THEME_ORIGINALS = None
THEME_IS_DARK = None


def dark_palette() -> QtGui.QPalette:
    """Fusion palette with dark surfaces; the stylesheet only uses palette roles."""
    palette = QtGui.QPalette()
    role = QtGui.QPalette.ColorRole
    group = QtGui.QPalette.ColorGroup
    colours = {
        role.Window: "#2b2b2b",
        role.WindowText: "#e8e8e8",
        role.Base: "#232323",
        role.AlternateBase: "#303030",
        role.ToolTipBase: "#303030",
        role.ToolTipText: "#e8e8e8",
        role.Text: "#e8e8e8",
        role.Button: "#353535",
        role.ButtonText: "#e8e8e8",
        role.BrightText: "#ffffff",
        role.Link: "#4d9bff",
        role.Highlight: "#2f81f7",
        role.HighlightedText: "#ffffff",
        role.PlaceholderText: "#9a9a9a",
        role.Mid: "#4a4a4a",
        role.Midlight: "#565656",
        role.Dark: "#1c1c1c",
        role.Shadow: "#111111",
    }
    for color_role, colour in colours.items():
        palette.setColor(color_role, QtGui.QColor(colour))
    for color_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(group.Disabled, color_role, QtGui.QColor("#6f6f6f"))
    return palette


def apply_theme(app, dark: bool):
    """Switch the whole UI to the dark theme, or back to the desktop's own theme."""
    # pylint: disable=global-statement
    global THEME_ORIGINALS, THEME_IS_DARK
    if app is None:
        return
    dark = bool(dark)
    if THEME_ORIGINALS is None:
        THEME_ORIGINALS = (app.style().objectName(), app.palette())
        # The first call must really apply, whichever theme it asks for.
        THEME_IS_DARK = not dark
    if dark == THEME_IS_DARK:
        return
    THEME_IS_DARK = dark
    style_name, light_palette = THEME_ORIGINALS
    # Replacing the style needs every native window recreated, and with the
    # window on screen that arrives as a close event: switching dark mode used
    # to shut the app down. The style is therefore picked once at start-up
    # (Fusion, which follows the palette) and only the palette and stylesheet
    # change afterwards.
    style_can_change = not any(widget.isVisible() for widget in app.topLevelWidgets())
    if dark:
        if style_can_change:
            app.setStyle("Fusion")
        app.setPalette(dark_palette())
    else:
        if style_can_change and style_name:
            app.setStyle(style_name)
        app.setPalette(light_palette)
    app.setStyleSheet(DARK_STYLESHEET if dark else APP_STYLESHEET)


# ACPI platform profile: the file legiond watches to detect power-mode
# changes (see extra/service/legiond/modules/powerstate.h). A change here
# (e.g. Fn+Q) makes legiond re-apply its fan-curve preset.
PLATFORM_PROFILE_PATH = "/sys/firmware/acpi/platform_profile"

# legiond applies its preset a fixed 3 s after the profile changes
# (set_timer(3, 0) in extra/service/legiond/legiond.c). Wait a little longer
# before re-reading so the EC has actually been updated.
LEGIOND_PROFILE_APPLY_DELAY_MS = 3500


def get_color_mode():
    # Try detecting the current color mode (dark/light)
    # As darkdetect is not a system package, make it work if
    # it is not installed
    try:
        # pylint: disable=import-outside-toplevel
        import darkdetect

        if darkdetect.theme() == "Dark":
            return "dark"
        if darkdetect.theme() == "Light":
            return "light"
    except ImportError as err:
        log.error("Error using darkdetect. Is it installed?")
        log.error(str(err))
    return "unknown"


# pylint: disable=too-few-public-methods
class QtLogHandler(QtCore.QObject):
    logBuffer = []
    logWritten = QtCore.pyqtSignal(str)

    def emit(self, msg):
        self.logBuffer.append(msg)
        if self.receivers(self.logWritten) > 0:
            while self.logBuffer:
                self.logWritten.emit(self.logBuffer.pop(0))


class QtHandler(logging.Handler):
    logWritten = QtCore.pyqtSignal(str)

    def __init__(self, level=0) -> None:
        super().__init__(level)
        self.qt_obj = QtLogHandler()

    def emit(self, record):
        msg = self.format(record)
        self.qt_obj.emit(msg)


logging.basicConfig()
log = logging.getLogger(legion_linux.legion.__name__)
qt_handler = QtHandler()
qt_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s: %(message)s"))
log.addHandler(qt_handler)
log.setLevel("INFO")


def setup_file_logging():
    """Keep a log beside the settings: a crash otherwise leaves no trace."""
    try:
        directory = legion_linux.legion.default_config_dir()
        os.makedirs(directory, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(directory, "legion_gui.log"), maxBytes=200_000, backupCount=1
        )
    except OSError as error:
        log.warning("Could not open the log file: %s", error)
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel("INFO")


class MonitorWorker(QRunnable):
    def __init__(self, model: LegionModelFacade):
        super().__init__()
        self.model = model
        self.running = False
        self.notification_sender = SystemNotificationSender()

    @pyqtSlot()
    def run(self):
        log.info("Start monitoring thread")

        # The thread itself
        while self.running:
            diag_msgs: List[DiagnosticMsg] = []
            for mon in self.model.monitors:
                try:
                    diag_msgs = diag_msgs + mon.run()
                except Exception as err:  # pylint: disable=broad-exception-caught
                    log.error(str(err))
            try:
                for msg in diag_msgs:
                    if msg.has_value and msg.filter_do_output:
                        log.info(str(msg.msg))
                        self.notification_sender.notify("Legion", msg.msg)
                    elif msg.has_value:
                        log.info("FILTERED: %s", msg.msg)
                    else:
                        log.info("FILTERED2: %s", msg.msg)
            except Exception as err:  # pylint: disable=broad-exception-caught
                log.error("Error while sending notification: %s", str(err))
            time.sleep(10.0)

        log.info("Finishing monitoring thread")


def mark_error(checkbox: QCheckBox):
    checkbox.setStyleSheet(
        "QCheckBox::indicator {background-color : red;} "
        "QCheckBox:disabled{background-color : red;} "
        "QCheckBox {background-color : red;}"
    )


def mark_error_combobox(combobox: QComboBox):
    combobox.setStyleSheet(
        "QComboBox::indicator {background-color : red;} "
        "QComboBox:disabled{background-color : red;} "
        "QComboBox {background-color : red;}"
    )


def log_error(ex: Exception):
    print("Error occurred", ex)
    print(traceback.format_exc())


BIOS_FANCURVE_HINT = (
    "This laptop's BIOS rejects fan curve writes, so only the power modes change the fans."
)

BIOS_FANCURVE_MESSAGE = (
    "Nothing was written: this BIOS rejects fan curve writes inside the firmware's fan "
    "method (the driver reports 'operation not supported').\n\n"
    "Use the power modes (Quiet / Balanced / Performance) or 'Maximum fan speed' instead; "
    "saved profiles can still be edited and loaded into the table."
)


def fancurve_write_unsupported(error) -> bool:
    """True when the driver reports that this BIOS has no fan curve write path."""
    return isinstance(error, OSError) and error.errno == errno.EOPNOTSUPP


def report_fancurve_write_error(error, parent=None):
    """Report a failed curve operation without letting an exception escape a Qt callback."""
    if fancurve_write_unsupported(error):
        # A BIOS without a write path is not something the user can fix by
        # trying again, so say it once in the tab and the status bar instead of
        # interrupting with a dialog every time a button is pressed.
        log.error(BIOS_FANCURVE_MESSAGE)
        return
    QMessageBox.warning(parent, "Fan Curve Write Failed", f"Could not apply the fan curve: {error}")


def log_ui_feature_action(widget, feature):
    text = "###"
    if hasattr(widget, "currentText"):
        text = widget.currentText()
    if hasattr(widget, "text"):
        text = widget.text()
    name = feature.name() if hasattr(feature, "name") else "###"
    log.info("Click on UI %s element for %s", text, name)


def open_web_link():
    QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://github.com/johnfanv2/LenovoLegionLinux"))


def open_star_link():
    QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://github.com/johnfanv2/LenovoLegionLinux"))


# The three power modes the overview page offers, in increasing order of power.
# The remaining firmware modes (max-power, custom) stay available in Advanced.
GRAPHICS_MODES = (
    (0, "Hybrid", "The dGPU stays powered and the apps that ask for it use it. The normal setting."),
    (1, "iGPU only", "The EC switches the dGPU off. Best battery life, but no games, CUDA or external screens."),
    (2, "Auto", "The firmware switches the dGPU off on battery and back on when the charger is plugged in."),
)

POWER_MODE_BUTTONS = (
    ("low-power", "Eco", "Lowest power draw: lowest clocks and the quietest fan curve."),
    ("balanced", "Balanced", "Default mode: full clocks with an adaptive fan curve."),
    ("performance", "Power", "Sustained maximum performance with the loudest fans."),
)


def legion_module_loaded():
    """Whether legion_laptop created its sysfs interface (it is gone after a kernel update)."""
    return os.path.exists(legion_linux.legion.LEGION_SYS_BASEPATH)


class EnumFeatureController:
    widget: QComboBox
    feature: FileFeature
    dependent_controllers: List
    check_after_set_time: float

    def __init__(self, widget: QComboBox, feature: FileFeature):
        self.widget = widget
        self.feature = feature
        self.dependent_controllers = []
        self.check_after_set_time = 0.1
        self.widget.currentIndexChanged.connect(self.on_ui_element_click)

    def on_ui_element_click(self):
        log_ui_feature_action(self.widget, self.feature)
        self.update_feature_from_view()

    def update_feature_from_view(self):
        # print("update_feature_from_view", self.widget.currentText())
        try:
            if self.feature.exists():
                gui_value = self.widget.currentText()
                values = self.feature.get_values()
                value = None
                for val in values:
                    if gui_value == val.name:
                        value = val.value

                if value is not None:
                    log.info("Set to value: %s", value)
                    self.feature.set(value)
                else:
                    log.info("Value for gui_value %s not found", gui_value)
            else:
                self.widget.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error_combobox(self.widget)
            log_error(ex)
        QtCore.QTimer.singleShot(200, self._deferred_readback)

    def _deferred_readback(self):
        self.update_view_from_feature()

        if self.dependent_controllers:
            for contr in self.dependent_controllers:
                contr.update_view_from_feature()

    def update_view_from_feature(self, k=0, update_items=False):
        log.info("update_view_from_feature: %d", k)
        try:
            if self.feature.exists():
                # possible values -> items
                values = self.feature.get_values()
                self.widget.blockSignals(True)
                if update_items:
                    self.widget.clear()
                    for val in values:
                        self.widget.addItem(val.name)
                self.widget.blockSignals(False)

                # value -> index
                value = self.feature.get()
                self.widget.blockSignals(True)
                for i, val in enumerate(values):
                    if value == val.value:
                        self.widget.setCurrentIndex(i)
                self.widget.blockSignals(False)
                self.widget.setDisabled(False)
            else:
                self.widget.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error_combobox(self.widget)
            log_error(ex)


class BoolFeatureController:
    checkbox: QCheckBox
    feature: FileFeature
    dependent_controllers: List
    check_after_set_time: float

    def __init__(self, checkbox: QCheckBox, feature: FileFeature):
        self.checkbox = checkbox
        self.feature = feature
        self.checkbox.clicked.connect(self.on_ui_element_click)
        self.dependent_controllers = []
        self.check_after_set_time = 0.1

    def on_ui_element_click(self):
        log_ui_feature_action(self.checkbox, self.feature)
        self.update_feature_from_view()

    def update_feature_from_view(self):
        try:
            if self.feature.exists():
                gui_value = self.checkbox.isChecked()
                self.feature.set(gui_value)
                self.checkbox.setDisabled(False)
            else:
                self.checkbox.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error(self.checkbox)
            log_error(ex)

        QtCore.QTimer.singleShot(100, self._deferred_readback)

    def _deferred_readback(self):
        try:
            if self.feature.exists():
                feature_value = self.feature.get()
                self.checkbox.setChecked(feature_value)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error(self.checkbox)
            log_error(ex)

        if self.dependent_controllers:
            for contr in self.dependent_controllers:
                contr.update_view_from_feature()

    def update_view_from_feature(self):
        try:
            if self.feature.exists():
                feature_value = self.feature.get()
                self.checkbox.setChecked(feature_value)
                self.checkbox.setDisabled(False)
            else:
                self.checkbox.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error(self.checkbox)
            log_error(ex)


class BoolFeatureTrayController:
    action: QAction
    feature: FileFeature
    dependent_controllers: List

    def __init__(self, action: QAction, feature: FileFeature):
        self.action = action
        self.feature = feature
        self.action.setCheckable(True)
        self.action.triggered.connect(self.on_ui_element_click)
        self.dependent_controllers = []

    def on_ui_element_click(self):
        log_ui_feature_action(self.action, self.feature)
        self.update_feature_from_view()

    def update_feature_from_view(self):
        try:
            if self.feature.exists():
                gui_value = self.action.isChecked()
                self.feature.set(gui_value)
                self.action.setDisabled(False)
                self.action.setCheckable(True)
            else:
                self.action.setDisabled(True)
                self.action.setCheckable(False)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log_error(ex)

        QtCore.QTimer.singleShot(100, self._deferred_readback)

    def _deferred_readback(self):
        try:
            if self.feature.exists():
                hw_value = self.feature.get()
                self.action.setChecked(hw_value)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log_error(ex)
        if self.dependent_controllers:
            for contr in self.dependent_controllers:
                contr.update_view_from_feature()

    def update_view_from_feature(self):
        try:
            if self.feature.exists():
                hw_value = self.feature.get()
                self.action.setChecked(hw_value)
                self.action.setDisabled(False)
                self.action.setCheckable(True)
            else:
                self.action.setDisabled(True)
                self.action.setCheckable(False)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log_error(ex)


class PresetTrayController:
    action: List[QAction]
    model: LegionModelFacade
    dependent_controllers: List

    def __init__(self, model: LegionModelFacade, actions: List[QAction]):
        self.actions = actions
        self.model = model
        self.dependent_controllers = []
        self.update_view_from_feature()

    def update_view_from_feature(self):
        if not self.actions:
            return
        names = list(self.model.fancurve_repo.get_names())
        for i, action in enumerate(self.actions):
            try:
                action.triggered.disconnect()
            except Exception:  # pylint: disable=broad-exception-caught
                pass
            if i >= len(names):
                # Fewer profiles than tray slots: keep the slot out of the way
                # instead of failing on a missing list entry.
                action.setText("No fan curve profile")
                action.setCheckable(False)
                action.setDisabled(True)
                continue
            name = names[i]
            action.setText(f"Apply preset {name}")
            action.setCheckable(False)
            action.setDisabled(not self.model.fancurve_repo.does_exists_by_name(name))

            # Connect function to set respective preset and
            # take current value of name into closure
            def callback(_, pname=name):
                self.on_action_click(pname)

            action.triggered.connect(callback)

    def on_action_click(self, name):
        log.info("Setting preset %s from tray action", name)
        try:
            self.model.fancurve_write_preset_to_hw(name)
        except Exception as error:  # pylint: disable=broad-exception-caught
            log_error(error)
            if fancurve_write_unsupported(error):
                for action in self.actions:
                    action.setDisabled(True)
            report_fancurve_write_error(error)


class EnumFeatureTrayController:
    action: List[QAction]
    feature: FileFeature
    dependent_controllers: List

    def __init__(self, feature: FileFeature, actions: List[QAction]):
        self.actions = actions
        self.feature = feature
        self.dependent_controllers = []
        self.update_view_from_feature(connect=True)

    def update_view_from_feature(self, connect=False):
        log.info("update_view_from_feature in EnumFeatureTrayController ")
        try:
            if self.feature.exists():
                # possible values -> items
                values = self.feature.get_values()
                current_value = self.feature.get()
                # Update each action for each possible value
                for i, action in enumerate(self.actions):
                    if i < len(values):
                        value = values[i].value
                        name = values[i].name
                        action.setVisible(True)
                        action.setText(f"Set {name}")
                        action.setCheckable(True)
                        action.setChecked(value == current_value)

                        if connect:
                            # Connect function to set respective preset and
                            # take current value of name into closure
                            def callback(_, pvalue=value):
                                self.on_action_click(pvalue)

                            action.triggered.connect(callback)
                    else:
                        # there are more actions than values, so hide it
                        action.setVisible(False)
            else:
                # feature not available: disable all actions
                for action in self.actions:
                    action.setChecked(False)
                    action.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log_error(ex)

    def on_action_click(self, value):
        log.info("Setting value %s from tray action", value)
        try:
            if self.feature.exists():
                self.feature.set(value)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            log_error(ex)
        log.info("Update view after setting inEnumFeatureTrayController ")
        QtCore.QTimer.singleShot(200, self._deferred_readback)

    def _deferred_readback(self):
        self.update_view_from_feature()
        if self.dependent_controllers:
            for contr in self.dependent_controllers:
                log.info("Update dependent view %s in EnumFeatureTrayController", str(contr))
                contr.update_view_from_feature()


def set_dependent(controller1, controller2):
    controller1.dependent_controllers.append(controller2)
    controller2.dependent_controllers.append(controller1)


class IntFeatureController:
    widget: QSpinBox
    feature: IntFileFeature

    def __init__(self, widget: QComboBox, feature: FileFeature, update_on_change=False):
        self.widget = widget
        self.feature = feature
        if update_on_change:
            self.widget.valueChanged.connect(self.on_ui_element_click)

    def on_ui_element_click(self):
        log_ui_feature_action(self.widget, self.feature)
        self.update_feature_from_view()

    def update_feature_from_view(self, wait=True):
        # print("update_feature_from_view", self.widget.currentText())
        try:
            if self.feature.exists():
                gui_value = self.widget.value()
                low, upper, _ = self.feature.get_limits_and_step()
                if low <= gui_value <= upper:
                    log.info("Set to value: %s", gui_value)
                    self.feature.set(gui_value)
                else:
                    log.info("Value for gui_value %s not ignored with limits %s and %s", gui_value, low, upper)
            else:
                self.widget.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error_combobox(self.widget)
            log_error(ex)
        if wait:
            QtCore.QTimer.singleShot(200, self._deferred_readback)
        else:
            self.update_view_from_feature()

    def _deferred_readback(self):
        self.update_view_from_feature()

    def update_view_from_feature(self, k=0, update_bounds=False):
        log.info("update_view_from_feature: %s", k)
        try:
            if self.feature.exists():
                # possible values
                low, upper, _ = self.feature.get_limits_and_step()
                if update_bounds:
                    self.widget.blockSignals(True)
                    self.widget.setMinimum(low)
                    self.widget.setMaximum(upper)
                    self.widget.blockSignals(False)

                # value -> index
                value = self.feature.get()
                self.widget.blockSignals(True)
                self.widget.setValue(value)
                self.widget.blockSignals(False)
                self.widget.setDisabled(False)
            else:
                self.widget.setDisabled(True)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            mark_error_combobox(self.widget)
            log_error(ex)


class GraphicsModeController:
    """Turn the discrete GPU on or off.

    The internal screen never moves: this laptop switches its display with
    Advanced Optimus, which Linux cannot drive. What the firmware does let us
    change is whether the embedded controller keeps the dGPU powered at all,
    and that happens immediately - in iGPU-only mode the NVIDIA GPU leaves the
    PCI bus, which is also how the state is read back here.
    """

    def __init__(self, view: "OverviewTab", igpumode_feature: IntFileFeature):
        self.view = view
        self.igpumode_feature = igpumode_feature
        for value, button in view.graphics_buttons.items():
            button.clicked.connect(lambda _checked=False, selected=value: self.select(selected))
        self.update_view()

    def select(self, value: int):
        log_ui_feature_action(self.view.graphics_buttons[value], self.igpumode_feature)
        try:
            self.igpumode_feature.set(value)
        except OSError as error:
            log_error(error)
            self.view.graphics_status_label.setStyleSheet("color: #c0392b;")
            self.view.graphics_status_label.setText(
                f"Cannot change the dGPU mode: {error.strerror or error}. Start the GUI with sudo."
            )
            return
        self.update_view()
        # The EC needs a moment to power the GPU up or down.
        QTimer.singleShot(2000, self.update_view)

    def requested_mode(self) -> Optional[int]:
        try:
            if not self.igpumode_feature.exists():
                return None
            return self.igpumode_feature.get()
        except OSError as error:
            log_error(error)
            return None

    def update_view(self):
        panel = graphics_mode.panel_gpu()
        discrete = graphics_mode.discrete_gpu()
        if discrete is None:
            self.view.graphics_state_label.setText("dGPU off - the laptop runs on the iGPU")
        else:
            self.view.graphics_state_label.setText("dGPU on - hybrid graphics")

        details = []
        if panel is not None:
            details.append(f"Internal screen: {panel['name']} ({panel['connector']}).")
        if discrete is None:
            details.append("The NVIDIA GPU is switched off and no longer on the PCI bus.")
        else:
            details.append(f"NVIDIA GPU present at {discrete['pci']}, used by the apps that ask for it.")
        self.view.graphics_detail_label.setText(" ".join(details))

        requested = self.requested_mode()
        for value, button in self.view.graphics_buttons.items():
            button.setEnabled(requested is not None)
            button.setChecked(value == requested)
        if requested is None:
            self.view.graphics_status_label.setStyleSheet("")
            self.view.graphics_status_label.setText(
                "This laptop does not expose the dGPU power switch (the igpumode attribute is missing)."
            )
            return
        label = next((text for value, text, _ in GRAPHICS_MODES if value == requested), str(requested))
        self.view.graphics_status_label.setStyleSheet("")
        self.view.graphics_status_label.setText(f"Mode: {label}.")


class LegionController:
    model: LegionModelFacade
    # fan
    lockfancontroller_controller: BoolFeatureController
    maximumfanspeed_controller: BoolFeatureController
    # other
    fnlock_controller: BoolFeatureController
    winkey_controller: BoolFeatureController
    touchpad_controller: BoolFeatureController
    camera_power_controller: BoolFeatureController
    overdrive_controller: BoolFeatureController
    batteryconservation_controller: BoolFeatureController
    always_on_usb_controller: BoolFeatureController
    instant_boot_ac_controller: BoolFeatureController
    instant_boot_usb_pd_controller: BoolFeatureController
    rapid_charging_controller: BoolFeatureController
    power_mode_controller: EnumFeatureController
    # OC/Power
    cpu_overclock: BoolFeatureController
    gpu_overclock: BoolFeatureController
    cpu_longterm_power_limit_controller: IntFeatureController
    cpu_shortterm_power_limit_controller: IntFeatureController
    cpu_peak_power_limit_controller: IntFeatureController
    cpu_cross_loading_power_limit_controller: IntFeatureController
    cpu_apu_sppt_power_limit_controller: IntFeatureController
    gpu_ctgp_power_limit_controller: IntFeatureController
    gpu_ppab_power_limit_controller: IntFeatureController
    gpu_temperature_limit_controller: IntFeatureController
    # light
    ylogo_light_controller: BoolFeatureController
    ioport_light_controller: BoolFeatureController
    # deamon and automation
    power_profiles_deamon_service_controller: BoolFeatureController
    lenovo_legion_laptop_support_service_controller: BoolFeatureController
    legion_gui_autstart_controller: BoolFeatureController

    close_to_tray_controller: BoolFeatureController
    open_closed_to_tray: BoolFeatureController
    enable_gui_monitoring_controller: BoolFeatureController
    auto_refresh_fancurve_controller: BoolFeatureController
    icon_color_mode_controller: EnumFeatureController
    dark_mode_controller: BoolFeatureController

    # tray
    batteryconservation_tray_controller: BoolFeatureTrayController
    rapid_charging_tray_controller: BoolFeatureTrayController
    fnlock_tray_controller: BoolFeatureTrayController
    touchpad_tray_controller: BoolFeatureTrayController
    always_on_usb_tray_controller: BoolFeatureTrayController
    power_mode_tray_controller: EnumFeatureTrayController
    preset_tray_controller: PresetTrayController

    def __init__(self, app: QApplication, expect_hwmon=True, use_legion_cli_to_write=False):
        self.model = LegionModelFacade(expect_hwmon=expect_hwmon, use_legion_cli_to_write=use_legion_cli_to_write)
        self.app = app
        self.view_fancurve = None
        self.view_overview = None
        self.view_otheroptions = None
        self.main_window = None
        self.log_view = None
        self.tray = None
        self.view_automation = None
        self.fancurve_error = None
        self.show_root_dialog = (not self.model.is_root_user()) and (not use_legion_cli_to_write)
        self.monitoring_threadpool = QThreadPool()
        self.monitoring_worker = MonitorWorker(None)
        self.platform_profile_path = PLATFORM_PROFILE_PATH
        self.platform_profile_watcher = QFileSystemWatcher()
        self.platform_profile_watcher.fileChanged.connect(self.on_platform_profile_changed)
        self.fancurve_refresh_timer = QTimer()
        self.fancurve_refresh_timer.setSingleShot(True)
        self.fancurve_refresh_timer.setInterval(LEGIOND_PROFILE_APPLY_DELAY_MS)
        self.fancurve_refresh_timer.timeout.connect(self.refresh_fancurve_after_profile_change)

    def init(self, read_from_hw=True):
        # connect logger output to GUI
        qt_handler.qt_obj.logWritten.connect(self.on_new_log_msg)

        # fan
        self.lockfancontroller_controller = BoolFeatureController(
            self.view_fancurve.lockfancontroller_check, self.model.lockfancontroller
        )
        self.maximumfanspeed_controller = BoolFeatureController(
            self.view_fancurve.maximumfanspeed_check, self.model.maximum_fanspeed
        )
        # other
        self.fnlock_controller = BoolFeatureController(self.view_otheroptions.fnlock_check, self.model.fn_lock)
        self.winkey_controller = BoolFeatureController(self.view_otheroptions.winkey_check, self.model.winkey)
        self.touchpad_controller = BoolFeatureController(self.view_otheroptions.touchpad_check, self.model.touchpad)
        self.camera_power_controller = BoolFeatureController(
            self.view_otheroptions.camera_power_check, self.model.camera_power
        )
        self.overdrive_controller = BoolFeatureController(self.view_otheroptions.overdrive_check, self.model.overdrive)
        self.batteryconservation_controller = BoolFeatureController(
            self.view_overview.batteryconservation_check, self.model.battery_conservation
        )
        self.rapid_charging_controller = BoolFeatureController(
            self.view_overview.rapid_charging_check, self.model.rapid_charging
        )
        self.batteryconservation_controller.dependent_controllers.append(self.rapid_charging_controller)
        self.rapid_charging_controller.dependent_controllers.append(self.batteryconservation_controller)
        self.always_on_usb_controller = BoolFeatureController(
            self.view_otheroptions.always_on_usb_check, self.model.always_on_usb_charging
        )
        self.instant_boot_ac_controller = BoolFeatureController(
            self.view_otheroptions.instant_boot_ac_check, self.model.instant_boot_ac
        )
        self.instant_boot_usb_pd_controller = BoolFeatureController(
            self.view_otheroptions.instant_boot_usb_pd_check, self.model.instant_boot_usb_pd
        )
        self.power_mode_controller = EnumFeatureController(
            self.view_otheroptions.power_mode_combo, self.model.platform_profile
        )
        self.power_buttons_controller = PowerModeButtonsController(
            self.view_overview.power_buttons,
            self.model.platform_profile,
            on_change=self.sync_max_cooling,
        )
        self.max_cooling_controller = MaxCoolingController(
            self.view_overview.max_cooling_button, self.model.platform_profile
        )

        # power limits
        self.cpu_overclock = BoolFeatureController(self.view_otheroptions.cpu_overclock_ckeck, self.model.cpu_overclock)
        self.gpu_overclock = BoolFeatureController(self.view_otheroptions.gpu_overclock_check, self.model.gpu_overclock)
        self.cpu_longterm_power_limit_controller = IntFeatureController(
            self.view_otheroptions.cpu_longterm_power_limit_spinbox, self.model.cpu_longterm_power_limit
        )
        self.cpu_shortterm_power_limit_controller = IntFeatureController(
            self.view_otheroptions.cpu_shortterm_power_limit_spinbox, self.model.cpu_shortterm_power_limit
        )
        self.cpu_peak_power_limit_controller = IntFeatureController(
            self.view_otheroptions.cpu_peak_power_limit_spinbox, self.model.cpu_peak_power_limit
        )
        self.cpu_cross_loading_power_limit_controller = IntFeatureController(
            self.view_otheroptions.cpu_cross_loading_power_limit_spinbox, self.model.cpu_cross_loading_power_limit
        )
        self.cpu_apu_sppt_power_limit_controller = IntFeatureController(
            self.view_otheroptions.cpu_apu_sppt_power_limit_spinbox, self.model.cpu_apu_sppt_power_limit
        )
        self.gpu_ctgp_power_limit_controller = IntFeatureController(
            self.view_otheroptions.gpu_ctgp_power_limit_spinbox, self.model.gpu_ctgp_power_limit
        )
        self.gpu_ppab_power_limit_controller = IntFeatureController(
            self.view_otheroptions.gpu_ppab_power_limit_spinbox, self.model.gpu_ppab_power_limit
        )
        self.gpu_temperature_limit_controller = IntFeatureController(
            self.view_otheroptions.gpu_temperature_limit_spinbox, self.model.gpu_temperature_limit
        )

        # light
        self.ylogo_light_controller = BoolFeatureController(
            self.view_otheroptions.ylogo_light_check, self.model.ylogo_light
        )
        self.ioport_light_controller = BoolFeatureController(
            self.view_otheroptions.ioport_light_check, self.model.ioport_light
        )
        # A greyed-out control that this laptop cannot offer reads like a
        # broken button, so hide it and its empty section instead.
        self.view_otheroptions.update_availability(
            {
                self.view_otheroptions.fnlock_check: self.model.fn_lock,
                self.view_otheroptions.winkey_check: self.model.winkey,
                self.view_otheroptions.touchpad_check: self.model.touchpad,
                self.view_otheroptions.camera_power_check: self.model.camera_power,
                self.view_otheroptions.overdrive_check: self.model.overdrive,
                self.view_otheroptions.always_on_usb_check: self.model.always_on_usb_charging,
                self.view_otheroptions.instant_boot_ac_check: self.model.instant_boot_ac,
                self.view_otheroptions.instant_boot_usb_pd_check: self.model.instant_boot_usb_pd,
                self.view_otheroptions.ylogo_light_check: self.model.ylogo_light,
                self.view_otheroptions.ioport_light_check: self.model.ioport_light,
            }
        )

        # services and automation
        self.power_profiles_deamon_service_controller = BoolFeatureController(
            self.view_automation.power_profiles_deamon_service_check, self.model.power_profiles_deamon_service
        )
        self.lenovo_legion_laptop_support_service_controller = BoolFeatureController(
            self.view_automation.lenovo_legion_laptop_support_service_check,
            self.model.lenovo_legion_laptop_support_service,
        )
        self.legion_gui_autstart_controller = BoolFeatureController(
            self.view_automation.legion_gui_autostart_check, self.model.legion_gui_autostart
        )
        self.close_to_tray_controller = BoolFeatureController(
            self.view_automation.close_to_tray_check, self.model.app_model.close_to_tray
        )
        self.open_closed_to_tray = BoolFeatureController(
            self.view_automation.open_closed_to_tray_check, self.model.app_model.open_closed_to_tray
        )
        self.dark_mode_controller = BoolFeatureController(
            self.view_automation.dark_mode_check, self.model.app_model.dark_mode
        )
        self.view_automation.dark_mode_check.toggled.connect(self.on_dark_mode_toggled)
        self.enable_gui_monitoring_controller = BoolFeatureController(
            self.view_automation.enable_gui_monitoring_check, self.model.app_model.enable_gui_monitoring
        )
        self.model.app_model.enable_gui_monitoring.add_callback(self.on_enable_monitoring_change)
        self.auto_refresh_fancurve_controller = BoolFeatureController(
            self.view_automation.auto_refresh_fancurve_check, self.model.app_model.auto_refresh_fancurve
        )
        self.icon_color_mode_controller = EnumFeatureController(
            self.view_automation.icon_color_mode_combobox, self.model.app_model.icon_color_mode
        )
        self.icon_color_mode_controller.update_view_from_feature(0, True)

        if read_from_hw and self.model.fancurve_io.exists():
            self._read_fancurve_from_hw()
            # fan controller
        # fan
        self.update_fancurve_gui()
        self.watch_platform_profile()
        self.update_fan_additional_gui()
        self.update_other_gui()
        self.update_power_gui(True)
        self.update_automation()
        self.view_overview.show_module_notice(legion_module_loaded())
        self.update_overview()
        self.view_fancurve.set_presets(self.model.fancurve_repo.get_names())
        self.main_window.show_root_dialog = self.show_root_dialog

    def sync_max_cooling(self):
        """Keep the Max cooling button in step with the power mode."""
        controller = getattr(self, "max_cooling_controller", None)
        if controller is not None:
            controller.update_view_from_feature()

    def init_tray(self):
        # tray/other
        self.batteryconservation_tray_controller = BoolFeatureTrayController(
            self.tray.batteryconservation_action, self.model.battery_conservation
        )
        set_dependent(self.batteryconservation_controller, self.batteryconservation_tray_controller)
        set_dependent(self.rapid_charging_controller, self.batteryconservation_tray_controller)
        self.batteryconservation_tray_controller.update_view_from_feature()

        self.rapid_charging_tray_controller = BoolFeatureTrayController(
            self.tray.rapid_charging_action, self.model.rapid_charging
        )
        set_dependent(self.batteryconservation_controller, self.rapid_charging_tray_controller)
        set_dependent(self.rapid_charging_controller, self.rapid_charging_tray_controller)
        set_dependent(self.batteryconservation_tray_controller, self.rapid_charging_tray_controller)
        self.rapid_charging_tray_controller.update_view_from_feature()

        self.fnlock_tray_controller = BoolFeatureTrayController(self.tray.fnlock_action, self.model.fn_lock)
        set_dependent(self.fnlock_tray_controller, self.fnlock_controller)
        self.fnlock_tray_controller.update_view_from_feature()

        self.touchpad_tray_controller = BoolFeatureTrayController(self.tray.touchpad_action, self.model.touchpad)
        set_dependent(self.touchpad_tray_controller, self.touchpad_controller)
        self.touchpad_tray_controller.update_view_from_feature()

        self.always_on_usb_tray_controller = BoolFeatureTrayController(
            self.tray.always_on_usb_charging_action, self.model.always_on_usb_charging
        )
        set_dependent(self.always_on_usb_tray_controller, self.always_on_usb_controller)
        self.always_on_usb_tray_controller.update_view_from_feature()

        self.power_mode_tray_controller = EnumFeatureTrayController(
            self.model.platform_profile,
            [
                self.tray.powermode1_action,
                self.tray.powermode2_action,
                self.tray.powermode3_action,
                self.tray.powermode4_action,
            ],
        )
        set_dependent(self.power_mode_tray_controller, self.power_mode_controller)
        self.power_mode_tray_controller.update_view_from_feature()

        self.preset_tray_controller = PresetTrayController(
            self.model,
            [
                self.tray.preset1_action,
                self.tray.preset2_action,
                self.tray.preset3_action,
                self.tray.preset4_action,
                self.tray.preset5_action,
                self.tray.preset6_action,
                self.tray.preset7_action,
                self.tray.preset8_action,
            ],
        )

    def update_fan_additional_gui(self):
        self.lockfancontroller_controller.update_view_from_feature()
        self.maximumfanspeed_controller.update_view_from_feature()

    def update_other_gui(self):
        self.fnlock_controller.update_view_from_feature()
        self.winkey_controller.update_view_from_feature()
        self.touchpad_controller.update_view_from_feature()
        self.camera_power_controller.update_view_from_feature()
        self.batteryconservation_controller.update_view_from_feature()
        self.rapid_charging_controller.update_view_from_feature()
        self.always_on_usb_controller.update_view_from_feature()
        self.instant_boot_ac_controller.update_view_from_feature()
        self.instant_boot_usb_pd_controller.update_view_from_feature()
        self.cpu_overclock.update_view_from_feature()
        self.gpu_overclock.update_view_from_feature()
        self.overdrive_controller.update_view_from_feature()

    def update_overview(self):
        """Refresh the overview page: power buttons, battery and refresh rate."""
        self.power_buttons_controller.update_view_from_feature()
        self.sync_max_cooling()
        self.batteryconservation_controller.update_view_from_feature()
        self.rapid_charging_controller.update_view_from_feature()
        self.view_overview.refresh_rate_controller.update_view_from_feature()
        self.view_overview.graphics_controller.update_view()
        try:
            capacity = self.model.battery_capacity_perc.get()
            on_ac = self.model.on_power_supply.get()
        except OSError as ex:
            log_error(ex)
            return
        source = "on AC power" if on_ac else "on battery"
        self.view_overview.battery_status_label.setText(f"Battery {capacity:.0f}% · {source}")

    def update_power_gui(self, update_bounds=False):
        self.power_mode_controller.update_view_from_feature(0, update_items=update_bounds)
        self.cpu_longterm_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.cpu_shortterm_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.cpu_peak_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.cpu_cross_loading_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.cpu_apu_sppt_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.gpu_ctgp_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.gpu_ppab_power_limit_controller.update_view_from_feature(update_bounds=update_bounds)
        self.gpu_temperature_limit_controller.update_view_from_feature(update_bounds=update_bounds)

    def power_gui_write_to_hw(self):
        self.cpu_longterm_power_limit_controller.update_feature_from_view(False)
        self.cpu_shortterm_power_limit_controller.update_feature_from_view(False)
        self.cpu_peak_power_limit_controller.update_feature_from_view(False)
        self.cpu_cross_loading_power_limit_controller.update_feature_from_view(False)
        self.cpu_apu_sppt_power_limit_controller.update_feature_from_view(False)
        self.gpu_ctgp_power_limit_controller.update_feature_from_view(False)
        self.gpu_ppab_power_limit_controller.update_feature_from_view(False)
        self.gpu_temperature_limit_controller.update_feature_from_view(False)
        self.update_power_gui()

    def update_fancurve_gui(self):
        exists = self.model.fancurve_io.exists()
        point_count = 0
        level_tables = None
        if exists and not self.fancurve_error:
            try:
                point_count = self.model.fancurve_io.get_point_count()
                level_tables = self.model.fancurve_io.level_tables
                if level_tables and level_tables[1] is None:
                    raise ValueError("Cannot edit RPM: the firmware fan 2 RPM ladder is unavailable")
            except (OSError, ValueError) as error:
                self.fancurve_error = str(error)
        self.view_fancurve.note_label2.setText(self.view_fancurve.default_note_text)
        self.view_fancurve.note_label2.setStyleSheet(self.view_fancurve.default_note_style)
        if self.fancurve_error:
            self.view_fancurve.note_label2.setText(
                f"Cannot read the fan curve: {self.fancurve_error}. "
                "Writing is disabled. Use Read from HW to retry; sensor monitoring remains available."
            )
            self.view_fancurve.note_label2.setStyleSheet("color: #c0392b;")
        elif self.model.fancurve_io.hwmon_path and not exists:
            self.view_fancurve.note_label2.setText(
                "Custom fan curves are not supported on this laptop. "
                "Sensor monitoring is available. See Other Options for supported settings."
            )
            self.view_fancurve.note_label2.setStyleSheet("")
        self.view_fancurve.set_fancurve(
            self.model.fan_curve,
            self.model.fancurve_io.has_minifancurve(),
            exists and not self.fancurve_error,
            has_fan_2_speed=self.model.fancurve_io.has_fan_2_speed(),
            temperature_fields=self.model.fancurve_io.temperature_fields(),
            has_acceleration_curve=self.model.fancurve_io.has_acceleration_curve(),
            point_count=point_count,
            level_tables=level_tables,
        )
        if not self.model.app_model.fan_curve_writes.get():
            self.view_fancurve.set_write_supported(False)
        self.view_fancurve.load_button.setEnabled(exists)

    def on_dark_mode_toggled(self, enabled: bool):
        # Replacing the Qt style from inside a widget's signal handler can tear
        # the style out from under the widget being painted, so switch on the
        # next event-loop turn and never let a theme error kill the window.
        def apply():
            try:
                apply_theme(QApplication.instance(), enabled)
            except Exception as error:  # pylint: disable=broad-exception-caught
                log_error(error)

        QtCore.QTimer.singleShot(0, apply)

    def update_automation(self):
        self.power_profiles_deamon_service_controller.update_view_from_feature()
        self.lenovo_legion_laptop_support_service_controller.update_view_from_feature()
        self.close_to_tray_controller.update_view_from_feature()
        self.open_closed_to_tray.update_view_from_feature()
        self.dark_mode_controller.update_view_from_feature()
        self.legion_gui_autstart_controller.update_view_from_feature()
        self.enable_gui_monitoring_controller.update_view_from_feature()
        self.auto_refresh_fancurve_controller.update_view_from_feature()
        self.icon_color_mode_controller.update_view_from_feature()

    def _read_fancurve_from_hw(self):
        try:
            self.model.read_fancurve_from_hw()
            self.fancurve_error = None
        except (OSError, RuntimeError, ValueError) as error:
            self.fancurve_error = str(error)

    def watch_platform_profile(self):
        """Watch the ACPI platform profile for external power-mode changes.

        A change there (e.g. Fn+Q) makes legiond re-apply its fan-curve preset
        after a fixed delay, so the GUI schedules a deferred re-read to pick up
        the curve the daemon actually applied.
        """
        if not self.model.fancurve_io.exists():
            return
        if not os.path.exists(self.platform_profile_path):
            return
        if self.platform_profile_path not in self.platform_profile_watcher.files():
            log.info("Watching %s for power-mode changes", self.platform_profile_path)
            self.platform_profile_watcher.addPath(self.platform_profile_path)

    def on_platform_profile_changed(self, path):
        """Schedule a fan-curve re-read once legiond has re-applied its preset."""
        # Fn+Q (or another program) changed the mode: keep the overview in sync.
        self.power_buttons_controller.update_view_from_feature()
        if not self.model.app_model.auto_refresh_fancurve.get():
            return
        log.info("Platform profile changed (%s); scheduling a fan-curve refresh", path)
        # Restarting the single-shot timer collapses a burst of writes into one
        # refresh, mirroring how legiond debounces its own apply.
        self.fancurve_refresh_timer.start()
        # inotify drops a watch whose file was replaced; re-add defensively.
        if os.path.exists(path) and path not in self.platform_profile_watcher.files():
            self.platform_profile_watcher.addPath(path)

    def refresh_fancurve_after_profile_change(self):
        """Re-read the EC fan curve after a power-mode change.

        Read-only: this never writes. It is skipped when the curve is
        unsupported or unreadable, and when the table holds unsaved edits that a
        refresh would silently discard.
        """
        if not self.model.fancurve_io.exists() or self.fancurve_error:
            return
        if self._fancurve_view_has_unsaved_edits():
            log.info("Skipping the deferred fan-curve refresh: the table has unsaved edits")
            return
        log.info("Refreshing the fan curve after a power-mode change")
        self._read_fancurve_from_hw()
        self.update_fancurve_gui()

    def _fancurve_view_has_unsaved_edits(self) -> bool:
        """Whether the table differs from the last curve read from HW or loaded.

        Trailing all-zero rows are EC padding and are ignored, since
        get_raw_fancurve() always returns a full table.
        """
        try:
            viewed = self.view_fancurve.get_raw_fancurve()
        except ValueError:
            # Unparseable entries are unsaved work; never overwrite them.
            return True
        return self._trim_fancurve_padding(viewed) != self._trim_fancurve_padding(self.model.fan_curve)

    @staticmethod
    def _trim_fancurve_padding(fan_curve: FanCurve):
        entries = list(fan_curve.entries)
        while entries and entries[-1].is_empty():
            entries.pop()
        return entries, fan_curve.enable_minifancurve

    def on_read_fan_curve_from_hw(self):
        self._read_fancurve_from_hw()
        self.update_fancurve_gui()

    def on_write_fan_curve_to_hw(self):
        if not self._read_fancurve_from_view():
            return
        try:
            self.model.write_fancurve_to_hw()
        except (OSError, RuntimeError, ValueError) as ex:
            if fancurve_write_unsupported(ex):
                # Remember it: the next start should not offer a dead editor.
                self.model.app_model.fan_curve_writes.set(False)
                self.view_fancurve.set_write_supported(False)
                if self.main_window is not None:
                    self.main_window.set_status(BIOS_FANCURVE_HINT)
            report_fancurve_write_error(ex, self.main_window)
            return
        self._read_fancurve_from_hw()
        self.update_fancurve_gui()

    def _read_fancurve_from_view(self) -> bool:
        try:
            self.model.fan_curve = self.view_fancurve.get_fancurve()
        except ValueError as ex:
            QMessageBox.warning(self.main_window, "Invalid Fan Curve", str(ex))
            return False
        return True

    def on_load_from_preset(self):
        name = self.view_fancurve.preset_combobox.currentText()
        if not name:
            QMessageBox.information(
                self.main_window,
                "No Fan Curve Profiles",
                "No profiles have been saved yet.\n\n"
                "Set up a curve in the table and click 'Save as new profile…'.",
            )
            return
        try:
            self.model.load_fancurve_from_preset(name)
        except FileNotFoundError:
            QMessageBox.warning(
                self.main_window,
                "Preset Not Found",
                f"The preset '{name}' does not exist yet.\n\n"
                "To create it, configure your desired fan curve and click 'Save to Preset'.",
            )
            return
        self.update_fancurve_gui()

    def on_save_to_preset(self):
        name = self.view_fancurve.preset_combobox.currentText()
        if not name or not self._read_fancurve_from_view():
            return
        try:
            self.model.save_fancurve_to_preset(name)
        except OSError as error:
            log_error(error)
            QMessageBox.warning(self.main_window, "Could Not Save Preset", str(error))
            return
        if self.main_window is not None:
            self.main_window.set_status(f"Fan curve saved to '{name}'.")

    def on_save_new_preset(self):
        """Store the table under a name of its own, not just the ten slots."""
        name, accepted = QInputDialog.getText(
            self.main_window, "Save Fan Curve Profile", "Profile name:"
        )
        if not accepted:
            return
        name = str(name).strip()
        if not name or "/" in name or name == "settings":
            QMessageBox.warning(
                self.main_window,
                "Invalid Name",
                "Pick a name without slashes; 'settings' is reserved.",
            )
            return
        if not self._read_fancurve_from_view():
            return
        try:
            self.model.save_fancurve_to_preset(name)
        except OSError as error:
            log_error(error)
            QMessageBox.warning(self.main_window, "Could Not Save Profile", str(error))
            return
        self.view_fancurve.set_presets(self.model.fancurve_repo.get_names())
        index = self.view_fancurve.preset_combobox.findText(name)
        if index >= 0:
            self.view_fancurve.preset_combobox.setCurrentIndex(index)
        if self.main_window is not None:
            self.main_window.set_status(f"Saved fan curve profile '{name}'.")

    def on_new_log_msg(self, msg):
        self.log_view.log_out.insertPlainText(msg + "\n")

    def save_settings(self):
        """Store the app preferences. Hardware settings are applied when clicked."""
        try:
            self.model.save_settings(skip=getattr(self, "transient_settings", None))
        except Exception as err:  # pylint: disable=broad-exception-caught
            # A write helper such as legion_cli can fail for reasons other than
            # permissions; that must not escape into the Qt event loop.
            log_error(err)
            if self.main_window is not None:
                self.main_window.set_status(f"Could not save the preferences: {err}", error=True)
            return
        if self.main_window is not None:
            self.main_window.set_status("Preferences saved.")

    def enable_settings_autosave(self):
        """Persist preferences when they change, not only on quit."""
        app_model = self.model.app_model
        for feature in (
            app_model.dark_mode,
            app_model.automatic_close,
            app_model.close_to_tray,
            app_model.open_closed_to_tray,
            app_model.enable_gui_monitoring,
            app_model.auto_refresh_fancurve,
            app_model.icon_color_mode,
            app_model.refresh_hz,
            app_model.fan_curve_writes,
        ):
            feature.add_callback(self.on_setting_changed)

    def on_setting_changed(self, _feature):
        self.save_settings()

    def apply_preferred_refresh_rate(self):
        """Restore the remembered refresh rate once the overview exists."""
        hz = self.model.app_model.refresh_hz.get()
        view = getattr(self, "view_overview", None)
        if hz and view is not None and hz in view.refresh_rate_controller.buttons:
            view.refresh_rate_controller.apply(hz)

    def app_close_and_save(self):
        self.stop_monitoring()
        self.save_settings()
        self.app.quit()

    def app_close(self):
        self.stop_monitoring()
        self.app.quit()

    def app_show(self):
        self.main_window.bring_to_foreground()

    def start_monitoring(self):
        log.info("Starting monitoring")
        if not self.monitoring_worker.running:
            self.monitoring_worker = MonitorWorker(self.model)
            self.monitoring_worker.running = True
            self.monitoring_threadpool.start(self.monitoring_worker)

    def stop_monitoring(self):
        log.info("Stopping monitoring")
        self.monitoring_worker.running = False

    def on_enable_monitoring_change(self, _):
        if self.model.app_model.enable_gui_monitoring.get():
            self.start_monitoring()
        else:
            self.stop_monitoring()


class FanCurveEntryView:
    def __init__(self, point_id, layout):
        self.point_id_label = QLabel(f"{point_id}")
        self.point_id_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fan_speed1_edit = self._make_edit()
        self.fan_speed2_edit = self._make_edit()
        self.cpu_lower_temp_edit = self._make_edit()
        self.cpu_upper_temp_edit = self._make_edit()
        self.gpu_lower_temp_edit = self._make_edit()
        self.gpu_upper_temp_edit = self._make_edit()
        self.ic_lower_temp_edit = self._make_edit()
        self.ic_upper_temp_edit = self._make_edit()
        self.accel_edit = self._make_edit()
        self.decel_edit = self._make_edit()
        self.edits = (
            self.fan_speed1_edit,
            self.fan_speed2_edit,
            self.cpu_lower_temp_edit,
            self.cpu_upper_temp_edit,
            self.gpu_lower_temp_edit,
            self.gpu_upper_temp_edit,
            self.ic_lower_temp_edit,
            self.ic_upper_temp_edit,
            self.accel_edit,
            self.decel_edit,
        )

        layout.setColumnMinimumWidth(point_id, 62)
        layout.addWidget(self.point_id_label, 0, point_id)
        layout.addWidget(self.fan_speed1_edit, 1, point_id)
        layout.addWidget(self.fan_speed2_edit, 2, point_id)
        layout.addWidget(self.cpu_lower_temp_edit, 3, point_id)
        layout.addWidget(self.cpu_upper_temp_edit, 4, point_id)
        layout.addWidget(self.gpu_lower_temp_edit, 5, point_id)
        layout.addWidget(self.gpu_upper_temp_edit, 6, point_id)
        layout.addWidget(self.ic_lower_temp_edit, 7, point_id)
        layout.addWidget(self.ic_upper_temp_edit, 8, point_id)
        layout.addWidget(self.accel_edit, 9, point_id)
        layout.addWidget(self.decel_edit, 10, point_id)

    @staticmethod
    def _make_edit():
        # Narrow, right-aligned monospace boxes keep the ten points readable
        # as a table instead of a wall of full-width inputs.
        edit = QLineEdit()
        edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        edit.setMinimumWidth(52)
        edit.setMaximumWidth(68)
        edit.setProperty("mono", True)
        return edit

    def set(self, entry: FanCurveEntry):
        self.fan_speed1_edit.setText(str(entry.fan1_speed))
        self.fan_speed2_edit.setText(str(entry.fan2_speed))
        self.cpu_lower_temp_edit.setText(str(entry.cpu_lower_temp))
        self.cpu_upper_temp_edit.setText(str(entry.cpu_upper_temp))
        self.gpu_lower_temp_edit.setText(str(entry.gpu_lower_temp))
        self.gpu_upper_temp_edit.setText(str(entry.gpu_upper_temp))
        self.ic_lower_temp_edit.setText(str(entry.ic_lower_temp))
        self.ic_upper_temp_edit.setText(str(entry.ic_upper_temp))
        self.accel_edit.setText(str(entry.acceleration))
        self.decel_edit.setText(str(entry.deceleration))

    def set_disabled(self, value: bool, has_fan_2_speed: bool, temperature_fields, has_acceleration_curve: bool):
        self.fan_speed1_edit.setDisabled(value)
        self.fan_speed2_edit.setDisabled(value or not has_fan_2_speed)
        for name in FanCurveIO.temperature_files:
            getattr(self, f"{name}_edit").setDisabled(value or name not in temperature_fields)
        self.accel_edit.setDisabled(value or not has_acceleration_curve)
        self.decel_edit.setDisabled(value or not has_acceleration_curve)

    def get(self) -> FanCurveEntry:
        try:
            fan1_speed = float(self.fan_speed1_edit.text())
            fan2_speed = float(self.fan_speed2_edit.text())
            cpu_lower_temp = int(self.cpu_lower_temp_edit.text())
            cpu_upper_temp = int(self.cpu_upper_temp_edit.text())
            gpu_lower_temp = int(self.gpu_lower_temp_edit.text())
            gpu_upper_temp = int(self.gpu_upper_temp_edit.text())
            ic_lower_temp = int(self.ic_lower_temp_edit.text())
            ic_upper_temp = int(self.ic_upper_temp_edit.text())
            acceleration = int(self.accel_edit.text())
            deceleration = int(self.decel_edit.text())
        except (ValueError, OverflowError) as ex:
            raise ValueError(
                f"Invalid value in fan curve point {self.point_id_label.text()}: all fields must be numbers."
            ) from ex
        if not (isfinite(fan1_speed) and isfinite(fan2_speed)):
            raise ValueError(
                f"Invalid value in fan curve point {self.point_id_label.text()}: fan speeds must be finite numbers."
            )
        # The acceleration/deceleration range is checked in
        # FanCurveTab.get_fancurve() instead: trailing all-zero entries
        # are EC padding (issue #493) that is never written to hardware
        # (trimmed in FanCurveIO.write_fan_curve, issue #511), so their
        # unused acceleration/deceleration values must not be validated.
        return FanCurveEntry(
            fan1_speed=fan1_speed,
            fan2_speed=fan2_speed,
            cpu_lower_temp=cpu_lower_temp,
            cpu_upper_temp=cpu_upper_temp,
            gpu_lower_temp=gpu_lower_temp,
            gpu_upper_temp=gpu_upper_temp,
            ic_lower_temp=ic_lower_temp,
            ic_upper_temp=ic_upper_temp,
            acceleration=acceleration,
            deceleration=deceleration,
        )


class PresetComboBox(QComboBox):
    """Profile list that re-reads its folder every time it is opened."""

    def __init__(self, refresh, parent=None):
        super().__init__(parent)
        self.refresh = refresh

    def showPopup(self):
        self.refresh()
        super().showPopup()


class FanCurveTab(QWidget):
    # Cleared once the firmware refuses a write; this BIOS may have no write path.
    writes_supported = True

    def __init__(self, controller: LegionController):
        super().__init__()
        self.controller = controller
        self.entry_edits = []
        self._updating_preview = False
        self.init_ui()

        self.controller.view_fancurve = self

    def set_fancurve(
        self,
        fancurve: FanCurve,
        has_minifancurve: bool,
        enabled: bool,
        *,
        has_fan_2_speed: bool,
        temperature_fields,
        has_acceleration_curve: bool,
        point_count: int,
        level_tables,
    ):
        self._updating_preview = True
        self.minfancurve_check.setDisabled(not has_minifancurve or not enabled)
        available = {
            "fan_speed2": has_fan_2_speed,
            "accel": has_acceleration_curve,
            "decel": has_acceleration_curve,
        }
        for name in FanCurveIO.temperature_files:
            available[name] = name in temperature_fields
        for name, (label, edits) in self.optional_rows.items():
            label.setVisible(available[name])
            for edit in edits:
                edit.setVisible(available[name])
        empty_entry = FanCurveEntry(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        for index, entry_view in enumerate(self.entry_edits):
            entry_view.set(empty_entry)
            entry_view.set_disabled(
                not enabled or index >= point_count, has_fan_2_speed, temperature_fields, has_acceleration_curve
            )
        for i, entry in enumerate(fancurve.entries):
            if i >= len(self.entry_edits):
                break
            self.entry_edits[i].set(entry)
        self.load_button.setDisabled(not enabled)
        self.write_button.setDisabled(not enabled or point_count <= 0 or not self.writes_supported)
        if not self.writes_supported:
            self.write_button.setToolTip(BIOS_FANCURVE_HINT)

        self.minfancurve_check.setChecked(fancurve.enable_minifancurve)
        self._updating_preview = False
        self.curve_plot.set_capabilities(
            point_count, temperature_fields, has_fan_2_speed, level_tables, enabled and point_count > 0
        )

    def on_entry_changed(self):
        if not self._updating_preview:
            self.curve_plot.update()

    def get_raw_fancurve(self) -> FanCurve:
        entries = [entry_view.get() for entry_view in self.entry_edits]
        return FanCurve(name="unknown", entries=entries, enable_minifancurve=self.minfancurve_check.isChecked())

    def get_fancurve(self) -> FanCurve:
        fancurve = self.get_raw_fancurve()
        entries = fancurve.entries
        # Trailing all-zero entries are EC padding (issue #493) and are
        # never written to hardware (trimmed in FanCurveIO.write_fan_curve,
        # issue #511). Only range-check acceleration/deceleration on the
        # writable prefix, otherwise padding entries with
        # acceleration/deceleration = 0 block every write of a preset or
        # hardware read that ships padding rows.
        writable_size = len(entries)
        while writable_size > 0 and entries[writable_size - 1].is_empty():
            writable_size -= 1
        if self.controller.model.fancurve_io.has_acceleration_curve():
            for index, entry in enumerate(entries[:writable_size]):
                if not 2 <= entry.acceleration <= 5 or not 2 <= entry.deceleration <= 5:
                    raise ValueError(
                        f"Invalid value in fan curve point {index + 1}: "
                        "acceleration and deceleration time must be between 2 and 5 "
                        "(the fan controller rejects other values)."
                    )
        return fancurve

    def create_fancurve_entry_view(self, layout, point_id):
        self.entry_edits.append(FanCurveEntryView(point_id, layout))

    def set_write_supported(self, supported: bool):
        """Leave monitoring in place when the firmware cannot accept a curve."""
        self.writes_supported = supported
        if supported:
            return
        self.write_button.setDisabled(True)
        self.write_button.setToolTip(BIOS_FANCURVE_HINT)
        # An editor that can never be applied is worse than no editor: hide it
        # and keep the live fan/temperature readout and what does work.
        for widget in (self.fancurve_group, self.plot_group, self.button2_group):
            widget.setVisible(False)
        self.note_label2.setText(
            BIOS_FANCURVE_HINT + " Change cooling with the power modes (Eco / Balanced / Power "
            "on the Overview tab, or Fn+Q); the fans above follow them."
        )
        self.note_label2.setStyleSheet("")

    def update_fan_status(self):
        """Show live fan speeds and temperatures, so the fans are visible working."""
        io = getattr(getattr(self.controller, "model", None), "fancurve_io", None)
        hwmon = getattr(io, "hwmon_path", None)
        if not isinstance(hwmon, str) or not hwmon:
            self.fan_status_label.setText("Fan speeds are not available on this laptop.")
            return

        def read(name):
            try:
                with open(os.path.join(hwmon, name), "r", encoding="utf-8") as handle:
                    return int(handle.read().strip())
            except (OSError, ValueError):
                return None

        readings = []
        for name, label in (("fan1_input", "Fan 1"), ("fan2_input", "Fan 2")):
            rpm = read(name)
            if rpm is not None:
                readings.append(f"{label} {rpm} rpm")
        for name, label in (("temp1_input", "CPU"), ("temp2_input", "GPU")):
            milli = read(name)
            if milli:
                readings.append(f"{label} {milli // 1000} °C")
        self.fan_status_label.setText("   ·   ".join(readings) if readings else "Fan speeds unavailable.")

    def set_presets(self, presets):
        self.preset_combobox.clear()
        for preset in presets:
            self.preset_combobox.addItem(preset)

    def refresh_presets(self):
        """Re-read the profile folder, keeping the current selection if it exists."""
        combo = self.preset_combobox
        selected = combo.currentText()
        self.set_presets(self.controller.model.fancurve_repo.get_names())
        index = combo.findText(selected)
        if index >= 0:
            combo.setCurrentIndex(index)

    def init_ui(self):
        # pylint: disable=too-many-statements
        self.fancurve_group = QGroupBox("Fan Curve Table")
        self.layout = QGridLayout()
        self.layout.setVerticalSpacing(4)
        self.layout.setHorizontalSpacing(6)
        self.point_id_label = QLabel("Point")
        self.fan_speed1_label = QLabel("Fan 1 [rpm]")
        self.fan_speed2_label = QLabel("Fan 2 [rpm]")
        self.cpu_lower_temp_label = QLabel("CPU low [°C]")
        self.cpu_upper_temp_label = QLabel("CPU high [°C]")
        self.gpu_lower_temp_label = QLabel("GPU low [°C]")
        self.gpu_upper_temp_label = QLabel("GPU high [°C]")
        self.ic_lower_temp_label = QLabel("IC low [°C]")
        self.ic_upper_temp_label = QLabel("IC high [°C]")
        self.accel_label = QLabel("Accel. [s]")
        self.decel_label = QLabel("Decel. [s]")
        self.row_labels = (
            self.point_id_label,
            self.fan_speed1_label,
            self.fan_speed2_label,
            self.cpu_lower_temp_label,
            self.cpu_upper_temp_label,
            self.gpu_lower_temp_label,
            self.gpu_upper_temp_label,
            self.ic_lower_temp_label,
            self.ic_upper_temp_label,
            self.accel_label,
            self.decel_label,
        )
        for row, label in enumerate(self.row_labels):
            self.layout.addWidget(label, row, 0)
        for i in range(1, 11):
            self.create_fancurve_entry_view(self.layout, i)

        # Rows the firmware does not expose are hidden instead of shown as a
        # block of dead, greyed-out zeros: the table then only lists fields
        # that actually accept input on this laptop.
        self.optional_rows = {
            "fan_speed2": (self.fan_speed2_label, [view.fan_speed2_edit for view in self.entry_edits]),
            "accel": (self.accel_label, [view.accel_edit for view in self.entry_edits]),
            "decel": (self.decel_label, [view.decel_edit for view in self.entry_edits]),
        }
        for name in FanCurveIO.temperature_files:
            self.optional_rows[name] = (
                getattr(self, f"{name}_label"),
                [getattr(view, f"{name}_edit") for view in self.entry_edits],
            )

        self.load_button = QPushButton("Read from HW")
        self.write_button = QPushButton("Apply to HW")
        self.write_button.setProperty("accent", True)
        self.write_button.setToolTip(
            "Write the table to the embedded controller (the only action that changes the fans)."
        )
        self.note_label = QLabel("Toggling the power mode (Fn + Q) replaces the curve with the firmware default.")
        self.note_label.setProperty("role", "hint")
        self.note_label.setWordWrap(True)
        self.load_button.clicked.connect(self.controller.on_read_fan_curve_from_hw)
        self.write_button.clicked.connect(self.controller.on_write_fan_curve_to_hw)
        action_bar = QHBoxLayout()
        action_bar.addWidget(self.load_button)
        action_bar.addWidget(self.write_button)
        action_bar.addStretch()
        action_bar.addWidget(self.note_label, 2)
        table_layout = QVBoxLayout()
        table_layout.addLayout(action_bar)
        table_layout.addLayout(self.layout)
        self.fancurve_group.setLayout(table_layout)

        self.curve_plot = FanCurvePlot(self.entry_edits, self)
        for entry_view in self.entry_edits:
            for field in entry_view.edits:
                field.textChanged.connect(self.on_entry_changed)
        self.plot_group = QGroupBox("Fan Curve Preview")
        plot_layout = QVBoxLayout()
        plot_layout.addWidget(self.curve_plot)
        plot_hint = QLabel(
            "Drag a dot for speed or horizontally to shift both temperature bounds; "
            "drag a square to edit only the lower bound. Only Apply to HW writes."
        )
        plot_hint.setProperty("role", "hint")
        plot_hint.setWordWrap(True)
        plot_layout.addWidget(plot_hint)
        self.plot_group.setLayout(plot_layout)

        self.controller_group = QGroupBox("Fan Controller")
        controller_layout = QVBoxLayout()
        self.minfancurve_check = QCheckBox("Minifancurve if too cold")
        self.minfancurve_check.setToolTip(
            "When enabled, the embedded controller switches to a built-in 4-point fan curve "
            "after staying cool for several minutes. Uncheck and click Apply to HW to keep "
            "your full fan curve active at all temperatures."
        )
        self.lockfancontroller_check = QCheckBox("Lock fan controller, sensors and current fan speed")
        self.maximumfanspeed_check = QCheckBox("Maximum fan speed (often only in custom power mode)")
        controller_layout.addWidget(self.minfancurve_check)
        controller_layout.addWidget(self.lockfancontroller_check)
        controller_layout.addWidget(self.maximumfanspeed_check)
        self.controller_group.setLayout(controller_layout)

        self.button2_group = QGroupBox("Fan Curve Presets")
        self.button2_layout = QGridLayout()
        self.save_to_preset_button = QPushButton("Save to Preset")
        self.load_from_preset_button = QPushButton("Load from Preset")
        self.save_new_preset_button = QPushButton("Save as new profile…")
        self.save_to_preset_button.clicked.connect(self.controller.on_save_to_preset)
        self.load_from_preset_button.clicked.connect(self.controller.on_load_from_preset)
        self.save_new_preset_button.clicked.connect(self.controller.on_save_new_preset)
        self.preset_combobox = PresetComboBox(self.refresh_presets, self)
        self.button2_group.setLayout(self.button2_layout)
        self.button2_layout.addWidget(self.preset_combobox, 0, 0, 1, 2)
        self.button2_layout.addWidget(self.save_to_preset_button, 1, 0)
        self.button2_layout.addWidget(self.load_from_preset_button, 1, 1)
        self.button2_layout.addWidget(self.save_new_preset_button, 2, 0, 1, 2)

        in_action_row = QHBoxLayout()
        in_action_row.addWidget(self.controller_group, 1)
        in_action_row.addWidget(self.button2_group, 0)

        self.fan_status_label = QLabel("Fans: reading…")
        self.fan_status_label.setProperty("role", "hint")
        self.fan_status_label.setWordWrap(True)

        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.fan_status_label, 0)
        self.main_layout.addWidget(self.plot_group, 0)
        self.main_layout.addWidget(self.fancurve_group, 0)
        self.main_layout.addLayout(in_action_row)

        self.note_label2 = QLabel(
            "Greyed out settings are not available on this laptop; red marks an unexpected "
            "error while talking to the hardware."
        )
        self.note_label2.setStyleSheet("color: palette(mid);")
        self.default_note_text = self.note_label2.text()
        self.default_note_style = self.note_label2.styleSheet()
        self.note_label2.setWordWrap(True)
        self.main_layout.addWidget(self.note_label2, 0)

        self.setLayout(self.main_layout)

        # Keep the readout live: the fans are the only cooling feedback this
        # BIOS offers, and it makes them follow power-mode changes visibly.
        self.status_timer = QtCore.QTimer(self)
        self.status_timer.timeout.connect(self.update_fan_status)
        self.status_timer.start(1500)
        self.update_fan_status()


class PowerModeButtonsController:
    """Eco/Balanced/Power buttons: the everyday power-mode switch."""

    def __init__(self, buttons, feature: FileFeature, on_change=None):
        self.buttons = buttons
        self.feature = feature
        self.on_change = on_change
        for value, button in buttons.items():
            button.clicked.connect(lambda _checked=False, v=value: self.apply(v))

    def apply(self, value: str):
        log.info("Setting power mode %s", value)
        try:
            self.feature.set(value)
        except OSError as ex:
            log_error(ex)
        QtCore.QTimer.singleShot(300, self.update_view_from_feature)

    def update_view_from_feature(self):
        enabled = self.feature.exists()
        current = None
        if enabled:
            try:
                current = self.feature.get()
            except OSError as ex:
                log_error(ex)
                enabled = False
        for value, button in self.buttons.items():
            button.setDisabled(not enabled)
            button.setChecked(value == current)
        if self.on_change is not None:
            self.on_change()


MAX_COOLING_MODE = "max-power"
MAX_COOLING_FALLBACK = "balanced"


class MaxCoolingController:
    """One click for the loudest fans, one click back to the mode you had."""

    def __init__(self, button: QPushButton, feature: FileFeature):
        self.button = button
        self.feature = feature
        self.previous = None
        self.button.clicked.connect(self.on_click)
        self.update_view_from_feature()

    def is_available(self) -> bool:
        """Whether the firmware offers the max-power mode at all."""
        try:
            return any(value.value == MAX_COOLING_MODE for value in self.feature.get_values())
        except (OSError, ValueError, AttributeError) as error:
            log.warning("Cannot list the power modes: %s", error)
            return False

    def on_click(self):
        if not self.is_available():
            self.button.setChecked(False)
            return
        try:
            if self.button.isChecked():
                current = self.feature.get()
                self.previous = current if current != MAX_COOLING_MODE else MAX_COOLING_FALLBACK
                log.info("Max cooling on: %s -> %s", current, MAX_COOLING_MODE)
                self.feature.set(MAX_COOLING_MODE)
            else:
                target = self.previous or MAX_COOLING_FALLBACK
                log.info("Max cooling off: back to %s", target)
                self.feature.set(target)
        except OSError as error:
            log_error(error)
            self.button.setChecked(not self.button.isChecked())
        QtCore.QTimer.singleShot(300, self.update_view_from_feature)

    def update_view_from_feature(self):
        available = self.feature.exists() and self.is_available()
        self.button.setDisabled(not available)
        if not available:
            self.button.setChecked(False)
            self.button.setToolTip("This firmware does not offer a max-power mode.")
            return
        try:
            current = self.feature.get()
        except OSError as error:
            log_error(error)
            self.button.setDisabled(True)
            return
        self.button.setChecked(current == MAX_COOLING_MODE)
        target = self.previous or MAX_COOLING_FALLBACK
        self.button.setToolTip(
            f"Fans at their loudest. Click again to return to {target}."
            if current == MAX_COOLING_MODE
            else "Switch to max-power for the loudest fans; click again to return to the current mode."
        )


class RefreshRateButtonsController:
    """Refresh-rate buttons for the built-in panel (KDE Plasma only)."""

    def __init__(self, layout: QHBoxLayout, status_label: QLabel, on_change=None):
        self.layout = layout
        self.status_label = status_label
        self.on_change = on_change
        self.buttons = {}
        self.update_view_from_feature()

    def _rebuild(self, rates):
        for button in self.buttons.values():
            self.layout.removeWidget(button)
            button.deleteLater()
        self.buttons = {}
        for hz in rates:
            button = QPushButton(f"{hz} Hz")
            button.setCheckable(True)
            button.setMinimumHeight(30)
            button.clicked.connect(lambda _checked=False, value=hz: self.apply(value))
            self.buttons[hz] = button
            self.layout.addWidget(button, 1)

    def apply(self, hz: int):
        try:
            applied = refresh_rate.set_refresh(hz)
        except refresh_rate.RefreshRateError as ex:
            log_error(ex)
            self.status_label.setStyleSheet("color: #c0392b;")
            self.status_label.setText(f"Could not change the refresh rate: {ex}")
            self.update_view_from_feature()
            return
        self.status_label.setStyleSheet("")
        self.status_label.setText(f"Refresh rate set to {applied} Hz.")
        self.update_view_from_feature()
        if self.on_change is not None:
            self.on_change(applied)

    def update_view_from_feature(self):
        try:
            current_panel = refresh_rate.panel()
        except refresh_rate.RefreshRateError as ex:
            self.status_label.setStyleSheet("")
            self.status_label.setText(str(ex))
            return
        if current_panel is None or not current_panel.modes:
            self.status_label.setText("No switchable display was found.")
            return
        rates = refresh_rate.panel_rates(current_panel)
        if sorted(rates) != sorted(self.buttons):
            self._rebuild(rates)
        current = current_panel.current.hz if current_panel.current is not None else None
        for hz, button in self.buttons.items():
            button.setChecked(hz == current)


class OverviewTab(QWidget):
    """The everyday page: graphics, power mode, battery and display."""

    def __init__(self, controller: "LegionController"):
        super().__init__()
        self.controller = controller
        self.power_buttons = {}
        self.init_graphics_ui()
        self.init_power_ui()
        self.init_battery_ui()
        self.init_display_ui()
        self.init_ui()
        self.refresh_rate_controller = RefreshRateButtonsController(
            self.hz_layout, self.display_status_label, on_change=self.remember_refresh_rate
        )
        self.graphics_controller = GraphicsModeController(self, controller.model.igpumode)
        controller.view_overview = self

    def init_graphics_ui(self):
        self.graphics_group = QGroupBox("Graphics")
        self.graphics_layout = QVBoxLayout()
        self.graphics_group.setLayout(self.graphics_layout)

        self.graphics_state_label = QLabel("")
        self.graphics_state_label.setStyleSheet("font-size: 16pt;")
        self.graphics_layout.addWidget(self.graphics_state_label)

        self.graphics_detail_label = QLabel("")
        self.graphics_detail_label.setProperty("role", "hint")
        self.graphics_detail_label.setWordWrap(True)
        self.graphics_layout.addWidget(self.graphics_detail_label)

        button_row = QHBoxLayout()
        self.graphics_buttons = {}
        for value, label, tooltip in GRAPHICS_MODES:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setMinimumHeight(44)
            button.setToolTip(tooltip)
            self.graphics_buttons[value] = button
            button_row.addWidget(button, 1)
        self.graphics_layout.addLayout(button_row)

        note = QLabel(
            "The internal screen stays on the iGPU: this laptop switches its display with Advanced Optimus, which "
            "Linux cannot drive, and its firmware has no MUX switch, so there is no dGPU-only display mode to "
            "pick here. What the switch below changes is whether the dGPU is powered; to run one program on the "
            "dGPU, launch it with legion_dgpu.py (e.g. as a Steam launch option)."
        )
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        self.graphics_layout.addWidget(note)

        self.graphics_status_label = QLabel("")
        self.graphics_status_label.setProperty("role", "hint")
        self.graphics_status_label.setWordWrap(True)
        self.graphics_layout.addWidget(self.graphics_status_label)

    def init_power_ui(self):
        self.power_group = QGroupBox("Power mode")
        self.power_layout = QVBoxLayout()
        self.power_group.setLayout(self.power_layout)
        button_row = QHBoxLayout()
        for value, label, tooltip in POWER_MODE_BUTTONS:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setMinimumHeight(34)
            button.setToolTip(tooltip)
            self.power_buttons[value] = button
            button_row.addWidget(button, 1)
        self.power_layout.addLayout(button_row)
        self.max_cooling_button = QPushButton("Max cooling")
        self.max_cooling_button.setCheckable(True)
        self.max_cooling_button.setMinimumHeight(30)
        self.max_cooling_button.setToolTip(
            "Switch to max-power for the loudest fans; click again to return to the previous mode."
        )
        self.power_layout.addWidget(self.max_cooling_button)
        hint = QLabel("Eco, Balanced and Power pick the fan curve preset as well. Fn+Q switches the mode too.")
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        self.power_layout.addWidget(hint)

    def init_battery_ui(self):
        self.battery_group = QGroupBox("Battery")
        self.battery_layout = QVBoxLayout()
        self.battery_group.setLayout(self.battery_layout)
        self.batteryconservation_check = QCheckBox("Conservation mode (stops charging at about 60 %)")
        self.batteryconservation_check.setToolTip(
            "Holding the battery below full keeps it cool and slows ageing while the laptop stays plugged in."
        )
        self.rapid_charging_check = QCheckBox("Rapid charging (faster, more heat)")
        self.battery_status_label = QLabel("")
        self.battery_status_label.setProperty("role", "hint")
        self.battery_layout.addWidget(self.batteryconservation_check)
        self.battery_layout.addWidget(self.rapid_charging_check)
        self.battery_layout.addWidget(self.battery_status_label)

    def init_display_ui(self):
        self.display_group = QGroupBox("Display")
        self.display_layout = QVBoxLayout()
        self.display_group.setLayout(self.display_layout)
        self.hz_layout = QHBoxLayout()
        self.display_layout.addLayout(self.hz_layout)
        self.display_status_label = QLabel(
            "For a keyboard shortcut, bind legion_hz.py toggle in your desktop's shortcut settings."
        )
        self.display_status_label.setProperty("role", "hint")
        self.display_status_label.setWordWrap(True)
        self.display_layout.addWidget(self.display_status_label)

    def remember_refresh_rate(self, hz: int):
        """Keep the chosen rate so the next start restores it."""
        self.controller.model.app_model.refresh_hz.set(hz)

    def init_ui(self):
        self.notice_label = QLabel("")
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(False)
        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.notice_label)
        self.main_layout.addWidget(self.graphics_group)
        self.main_layout.addWidget(self.power_group)
        self.main_layout.addWidget(self.battery_group)
        self.main_layout.addWidget(self.display_group)
        self.main_layout.addStretch()
        self.setLayout(self.main_layout)

    def show_module_notice(self, loaded: bool):
        if loaded:
            self.notice_label.setVisible(False)
            return
        self.notice_label.setText(
            "The legion_laptop kernel module is not loaded, so the fan, power-limit and most battery "
            "controls are unavailable. After a kernel update rebuild it with: "
            "sudo dkms autoinstall && sudo modprobe legion_laptop"
        )
        self.notice_label.setStyleSheet("color: #c0392b;")
        self.notice_label.setVisible(True)

class OtherOptionsTab(QWidget):
    def __init__(self, controller: LegionController):
        super().__init__()
        self.controller = controller
        self.init_power_ui()
        self.init_option_checks()
        self.init_bootlogo_ui()
        self.init_ui()
        self.controller.view_otheroptions = self

    def init_ui(self):
        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.options_group, 0)
        self.main_layout.addWidget(self.bootlogo_group, 0)
        # Overclocking and the power limits go last: they are the settings that
        # can make the laptop unstable, so they should not sit in the way.
        self.main_layout.addWidget(self.power_group, 1)
        self.main_layout.addStretch()
        self.setLayout(self.main_layout)

    def init_option_checks(self):
        # Grouped by what the setting affects instead of one long list of
        # checkboxes: the list was hard to scan and had no visual hierarchy.
        self.options_group = QGroupBox("Options")
        self.options_layout = QGridLayout()
        self.options_layout.setVerticalSpacing(3)
        self.options_group.setLayout(self.options_layout)

        # Each section keeps its own controls so a section whose controls are
        # all missing on this laptop can be hidden together with its label.
        self.sections = []

        def section(text):
            label = QLabel(text)
            label.setProperty("role", "section")
            layout.addWidget(label, next_row[0], 0, 1, 2)
            next_row[0] += 1
            self.sections.append((label, []))

        def add(check):
            layout.addWidget(check, next_row[0], 0, 1, 2)
            next_row[0] += 1
            self.sections[-1][1].append(check)

        layout = self.options_layout
        next_row = [0]

        self.fnlock_check = QCheckBox(
            "Fn Lock (special F1-F12 functions without pressing Fn; same as Fn + Esc)"
        )
        self.winkey_check = QCheckBox("Win Key enabled")
        self.touchpad_check = QCheckBox("Touchpad enabled (same as Fn + F10)")
        self.camera_power_check = QCheckBox("Camera enabled")
        section("Keyboard and input")
        add(self.fnlock_check)
        add(self.winkey_check)
        add(self.touchpad_check)
        add(self.camera_power_check)

        self.overdrive_check = QCheckBox("Display Overdrive enabled")
        section("Display")
        add(self.overdrive_check)

        self.always_on_usb_check = QCheckBox("USB charging stays on when suspended")
        section("Charging")
        add(self.always_on_usb_check)

        self.instant_boot_ac_check = QCheckBox("Power on when the AC adapter is connected")
        self.instant_boot_usb_pd_check = QCheckBox("Power on when a USB-PD charger is connected")
        section("Instant Boot")
        add(self.instant_boot_ac_check)
        add(self.instant_boot_usb_pd_check)

        self.ylogo_light_check = QCheckBox("Y-Logo/Lid LED light")
        self.ioport_light_check = QCheckBox("IO-Port/Rear LEDs light")
        section("Lights")
        add(self.ylogo_light_check)
        add(self.ioport_light_check)

        row = next_row[0]
        self.options_layout.setRowStretch(row, 1)

    def update_availability(self, feature_for_widget):
        """Hide controls this laptop does not expose instead of greyed-out dead rows."""
        for label, widgets in self.sections:
            any_available = False
            for widget in widgets:
                available = feature_for_widget[widget].exists()
                widget.setVisible(available)
                any_available = any_available or available
            label.setVisible(any_available)

    def init_bootlogo_ui(self):
        self.bootlogo_group = QGroupBox("Boot Logo")
        self.bootlogo_layout = QVBoxLayout()
        self.bootlogo_group.setLayout(self.bootlogo_layout)
        self.bootlogo_checkbox = QCheckBox("Enable Boot Logo")
        self.bootlogo_checkbox.clicked.connect(self.on_bootlogo_toggled)
        self.bootlogo_layout.addWidget(self.bootlogo_checkbox)
        self.select_image_btn = QPushButton("Select Image")
        self.select_image_btn.clicked.connect(self.on_select_image)
        self.bootlogo_layout.addWidget(self.select_image_btn)
        self.update_bootlogo_view()

    def update_bootlogo_view(self):
        is_on, _w, _h = self.controller.model.get_boot_logo_status()
        self.bootlogo_checkbox.setChecked(is_on)

    def on_bootlogo_toggled(self):
        if self.bootlogo_checkbox.isChecked():
            self.on_select_image()
        else:
            try:
                self.controller.model.restore_boot_logo()
                QMessageBox.information(self, "Success", "Boot Logo restored.")
            except Exception as e:  # pylint: disable=broad-exception-caught
                QMessageBox.critical(self, "Error", f"Restore failed: {e}")
            self.update_bootlogo_view()

    def on_select_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select Image", "", "Images (*.png *.jpg *.bmp)")
        if path:
            try:
                self.controller.model.enable_boot_logo(path)
                QMessageBox.information(self, "Success", f"Boot Logo enabled with {path}.")
            except Exception as e:  # pylint: disable=broad-exception-caught
                QMessageBox.critical(self, "Error", f"Enable failed: {e}")
                self.bootlogo_checkbox.setChecked(False)
            self.update_bootlogo_view()

    def init_power_ui(self):
        # pylint: disable=too-many-statements
        self.power_group = QGroupBox("Overclocking and power limits (advanced)")
        self.power_all_layout = QVBoxLayout()
        self.power_group.setLayout(self.power_all_layout)

        self.power_layout = QGridLayout()
        self.power_all_layout.addLayout(self.power_layout, 0)

        self.power_mode_label = QLabel("Power mode (all firmware modes, incl. max power/custom):")
        self.power_mode_combo = QComboBox()
        self.power_layout.addWidget(self.power_mode_label, 0, 0)
        self.power_layout.addWidget(self.power_mode_combo, 0, 1)

        self.cpu_overclock_ckeck = QCheckBox("CPU Overclock")
        self.power_layout.addWidget(self.cpu_overclock_ckeck, 1, 0)

        self.gpu_overclock_check = QCheckBox("GPU Overclock")
        self.power_layout.addWidget(self.gpu_overclock_check, 1, 1)

        self.cpu_longterm_power_limit_spinbox_label = QLabel("CPU Long Term Power Limit [W]")
        self.cpu_longterm_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.cpu_longterm_power_limit_spinbox_label, 3, 0)
        self.power_layout.addWidget(self.cpu_longterm_power_limit_spinbox, 3, 1)

        self.cpu_shortterm_power_limit_spinbox_label = QLabel("CPU Short Term Power Limit [W]")
        self.cpu_shortterm_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.cpu_shortterm_power_limit_spinbox_label, 4, 0)
        self.power_layout.addWidget(self.cpu_shortterm_power_limit_spinbox, 4, 1)

        self.cpu_peak_power_limit_spinbox_label = QLabel("CPU Peak Power Limit [W]")
        self.cpu_peak_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.cpu_peak_power_limit_spinbox_label, 5, 0)
        self.power_layout.addWidget(self.cpu_peak_power_limit_spinbox, 5, 1)

        self.cpu_cross_loading_power_limit_spinbox_label = QLabel("CPU Cross Loading Power Limit [W]")
        self.cpu_cross_loading_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.cpu_cross_loading_power_limit_spinbox_label, 6, 0)
        self.power_layout.addWidget(self.cpu_cross_loading_power_limit_spinbox, 6, 1)

        self.cpu_apu_sppt_power_limit_spinbox_label = QLabel("CPU APU SPPT Power Limit [W]")
        self.cpu_apu_sppt_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.cpu_apu_sppt_power_limit_spinbox_label, 7, 0)
        self.power_layout.addWidget(self.cpu_apu_sppt_power_limit_spinbox, 7, 1)

        self.gpu_ctgp_power_limit_spinbox_label = QLabel("GPU cTGP Power Limit [W]")
        self.gpu_ctgp_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.gpu_ctgp_power_limit_spinbox_label, 8, 0)
        self.power_layout.addWidget(self.gpu_ctgp_power_limit_spinbox, 8, 1)

        self.gpu_ppab_power_limit_spinbox_label = QLabel("GPU PPAB Power Limit [W]")
        self.gpu_ppab_power_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.gpu_ppab_power_limit_spinbox_label, 9, 0)
        self.power_layout.addWidget(self.gpu_ppab_power_limit_spinbox, 9, 1)

        self.gpu_temperature_limit_spinbox_label = QLabel("GPU Temperature Limit [°C]")
        self.gpu_temperature_limit_spinbox = QSpinBox()
        self.power_layout.addWidget(self.gpu_temperature_limit_spinbox_label, 10, 0)
        self.power_layout.addWidget(self.gpu_temperature_limit_spinbox, 10, 1)

        # Units in the spin boxes and a bounded width keep the values easy to
        # read instead of full-width boxes whose meaning is only in the label.
        for spinbox, suffix in (
            (self.cpu_longterm_power_limit_spinbox, " W"),
            (self.cpu_shortterm_power_limit_spinbox, " W"),
            (self.cpu_peak_power_limit_spinbox, " W"),
            (self.cpu_cross_loading_power_limit_spinbox, " W"),
            (self.cpu_apu_sppt_power_limit_spinbox, " W"),
            (self.gpu_ctgp_power_limit_spinbox, " W"),
            (self.gpu_ppab_power_limit_spinbox, " W"),
            (self.gpu_temperature_limit_spinbox, " °C"),
        ):
            spinbox.setSuffix(suffix)
            spinbox.setMaximumWidth(130)
        self.power_layout.setColumnStretch(2, 1)

        self.power_load_button = QPushButton("Read from HW")
        self.power_write_button = QPushButton("Apply to HW")
        self.power_write_button.setProperty("accent", True)
        self.power_load_button.clicked.connect(self.controller.update_power_gui)
        self.power_write_button.clicked.connect(self.controller.power_gui_write_to_hw)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.power_load_button)
        buttons.addWidget(self.power_write_button)
        self.power_all_layout.addLayout(buttons)

        self.power_note_label = QLabel(
            "Advanced: raising these can make the laptop unstable or hotter, and the firmware resets them "
            "when the power mode changes. Only change them if you know the values you want."
        )
        self.power_note_label.setProperty("role", "hint")
        self.power_note_label.setWordWrap(True)
        self.power_all_layout.addWidget(self.power_note_label)


class AutomationTab(QWidget):
    def __init__(self, controller: LegionController):
        super().__init__()
        self.controller = controller
        self.init_ui()
        self.controller.view_automation = self

    def init_ui(self):
        self.options_group = QGroupBox("Services")
        self.services_layout = QVBoxLayout()
        self.options_group.setLayout(self.services_layout)

        self.power_profiles_deamon_service_check = QCheckBox("Power Profiles Daemon enabled")
        self.services_layout.addWidget(self.power_profiles_deamon_service_check)

        self.lenovo_legion_laptop_support_service_check = QCheckBox("Lenovo Legion Laptop Support Daemon enabled")
        self.services_layout.addWidget(self.lenovo_legion_laptop_support_service_check)

        self.tray_group = QGroupBox("Application and tray")
        self.tray_layout = QVBoxLayout()
        self.tray_group.setLayout(self.tray_layout)

        self.legion_gui_autostart_check = QCheckBox("Start the GUI automatically on session login")
        self.tray_layout.addWidget(self.legion_gui_autostart_check)

        self.close_to_tray_check = QCheckBox("Closing the window keeps the GUI in the tray")
        self.tray_layout.addWidget(self.close_to_tray_check)

        self.open_closed_to_tray_check = QCheckBox("Start minimized to the tray")
        self.tray_layout.addWidget(self.open_closed_to_tray_check)

        self.dark_mode_check = QCheckBox("Dark mode")
        self.dark_mode_check.setToolTip("Switch the window to a dark theme straight away; stored with the other settings.")
        self.tray_layout.addWidget(self.dark_mode_check)

        self.icon_color_mode_label = QLabel("Tray icon color (takes effect on the next start)")
        self.tray_layout.addWidget(self.icon_color_mode_label)
        self.icon_color_mode_combobox = QComboBox()
        self.tray_layout.addWidget(self.icon_color_mode_combobox)

        self.monitoring_group = QGroupBox("Monitoring")
        self.monitoring_layout = QVBoxLayout()
        self.monitoring_group.setLayout(self.monitoring_layout)

        self.enable_gui_monitoring_check = QCheckBox("Monitor temperatures and fans while the GUI runs")
        self.monitoring_layout.addWidget(self.enable_gui_monitoring_check)

        self.auto_refresh_fancurve_check = QCheckBox(
            "Re-read the fan curve when the power mode changes (after legiond applies it)"
        )
        self.monitoring_layout.addWidget(self.auto_refresh_fancurve_check)

        self.note_label = QLabel(
            'These are experimental. Press "Save" or "Save and Quit" to store the settings.'
        )
        self.note_label.setProperty("role", "hint")
        self.note_label.setWordWrap(True)

        self.note_openrc_label = QLabel(
            "OpenRC services are available but must be enabled manually; they are installed "
            "automatically on Gentoo-based distributions. The files are in extra/service."
        )
        self.note_openrc_label.setProperty("role", "hint")
        self.note_openrc_label.setWordWrap(True)

        self.note_label2 = QLabel("")

        top_row = QHBoxLayout()
        top_row.addWidget(self.options_group, 1)
        top_row.addWidget(self.tray_group, 1)
        self.main_layout = QVBoxLayout()
        self.main_layout.addLayout(top_row)
        self.main_layout.addWidget(self.monitoring_group, 0)
        self.main_layout.addWidget(self.note_label, 0)
        self.main_layout.addWidget(self.note_openrc_label, 0)
        self.main_layout.addWidget(self.note_label2, 0)
        self.main_layout.addStretch()
        self.setLayout(self.main_layout)


# pylint: disable=too-few-public-methods


class LogTab(QWidget):
    def __init__(self, controller):
        super().__init__()
        controller.log_view = self
        self.init_ui()

    def init_ui(self):
        self.log_out = QTextBrowser(self)

        layout = QVBoxLayout()
        layout.addWidget(self.log_out)
        self.setLayout(layout)


# pylint: disable=too-few-public-methods
class AboutTab(QWidget):
    def __init__(self, _):
        super().__init__()
        self.init_ui()

    def init_ui(self):
        # pylint: disable=line-too-long
        logo = QLabel()
        pixmap = QtGui.QPixmap(get_resource_path("legion_logo.png"))
        if not pixmap.isNull():
            logo.setPixmap(pixmap.scaledToHeight(96, Qt.TransformationMode.SmoothTransformation))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("Lenovo Legion Linux")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 16pt; font-weight: 600;")

        about_label = QLabel(
            "Unofficial, reverse-engineered fan, power-mode and sensor control.<br><br>"
            "Please give a star to the repository to show that it is useful: "
            '<a href="https://github.com/johnfanv2/LenovoLegionLinux">github.com/johnfanv2/LenovoLegionLinux</a>'
        )
        about_label.setTextFormat(Qt.TextFormat.RichText)
        about_label.setOpenExternalLinks(True)
        about_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        about_label.setWordWrap(True)

        layout = QVBoxLayout()
        layout.addStretch()
        layout.addWidget(logo)
        layout.addWidget(title)
        layout.addWidget(about_label)
        layout.addStretch()
        self.setLayout(layout)


# pylint: disable=too-few-public-methods
class Tabs(QTabWidget):
    def __init__(self, controller):
        super().__init__()
        # setup controller
        self.controller = controller
        self.controller.tabs = self

        # setup tabs: overview first, everything that can bite in Advanced
        self.tabs = (
            ("Overview", OverviewTab(controller)),
            ("Fan Curve", FanCurveTab(controller)),
            ("Advanced", OtherOptionsTab(controller)),
            ("Automation", AutomationTab(controller)),
            ("Log", LogTab(controller)),
            ("About", AboutTab(controller)),
        )

        for tab_name, tab in self.tabs:
            area = QScrollArea()
            area.setWidget(tab)
            area.setWidgetResizable(True)
            self.addTab(area, tab_name)

        self.currentChanged.connect(self.on_tab_changed)

    def on_tab_changed(self, index: int):
        # Re-read battery/refresh rate when the overview is opened, since they
        # change behind the GUI's back (charge level, KDE display settings).
        if index == 0 and self.controller.view_overview is not None:
            self.controller.update_overview()


class QClickLabel(QLabel):
    clicked = QtCore.pyqtSignal()

    # pylint: disable=invalid-name
    def mousePressEvent(self, _):
        self.clicked.emit()


# pylint: disable=too-few-public-methods


class MainWindow(QMainWindow):
    controller: LegionController

    def __init__(self, controller: LegionController, icon: QtGui.QIcon):
        super().__init__()
        # setup controller
        self.controller = controller
        self.controller.main_window = self

        # Set a minimum size to the window (the fan curve table needs ~1000 px)
        self.setMinimumSize(1000, 640)
        apply_theme(QApplication.instance(), self.controller.model.app_model.dark_mode.get())

        # window layout
        self.setWindowTitle("LenovoLegionLinux")
        self.icon = icon
        self.setWindowIcon(self.icon)

        # header message
        self.header_msg = QClickLabel()
        # self.header_msg.clicked.connect(open_star_link)
        self.set_header_msg(self.header_link_text())

        # tabs
        self.tabs = Tabs(controller)

        # bottom buttons
        self.quit_button = QPushButton("Quit")
        self.quit_button.clicked.connect(controller.app_close)
        # Hardware settings apply when they are clicked; this only stores the
        # app's own preferences, so the label says exactly that.
        self.ok_button = QPushButton("Save preferences")
        self.ok_button.setProperty("accent", True)
        self.ok_button.setToolTip("Store the automation and tray preferences. Hardware settings apply immediately.")
        self.ok_button.clicked.connect(controller.save_settings)
        self.ok_quit_button = QPushButton("Save preferences and quit")
        self.ok_quit_button.clicked.connect(controller.app_close_and_save)
        self.status_label = QLabel("")
        self.status_label.setProperty("role", "hint")
        self.button_layout = QHBoxLayout()
        self.button_layout.setContentsMargins(0, 6, 0, 0)
        self.button_layout.addWidget(self.status_label, 1)
        # Push to the right with strecht
        self.button_layout.addStretch()
        self.button_layout.addWidget(self.quit_button)
        self.button_layout.addWidget(self.ok_button)
        self.button_layout.addWidget(self.ok_quit_button)

        # main layout
        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.header_msg)
        self.main_layout.addWidget(self.tabs, 1)
        self.main_layout.addLayout(self.button_layout)

        # use main layout for main window
        self.main_widget = QWidget()
        self.main_widget.setLayout(self.main_layout)

        # set main widget
        self.setCentralWidget(self.main_widget)

        # display of root warning message
        self.show_root_dialog = False
        self.onstart_timer = QtCore.QTimer()
        self.onstart_timer.singleShot(0, self.on_start)

        # timer to automatically close window during testing in CI
        self.close_timer = QTimer()

    def set_status(self, text: str, error: bool = False):
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #c0392b;" if error else "")

    def set_header_msg(self, text: str):
        self.header_msg.setText(text)
        self.header_msg.setOpenExternalLinks(True)
        self.header_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)

    @staticmethod
    def header_link_text():
        # One short, fixed line instead of a rotating full-width banner: the
        # random "give a star" message was the first thing the window showed
        # and read like an advert.
        return (
            '<span style="color: #8a8a8a; font-size: 8.5pt;">Lenovo Legion on Linux</span>'
            '<span style="color: #8a8a8a; font-size: 8.5pt;"> &nbsp;·&nbsp; </span>'
            '<a href="https://github.com/johnfanv2/LenovoLegionLinux" style="font-size: 8.5pt;">'
            "Star the repository on GitHub</a>"
        )

    def on_start(self):
        if self.show_root_dialog:
            QMessageBox.critical(self, "Error", "The program must be run as root!")

        if self.controller.model.app_model.open_closed_to_tray.get():
            self.hide_to_tray()

    # pylint: disable=invalid-name
    def closeEvent(self, event):
        # Overide the close event of pyqt
        log.info("Received close event")
        if self.controller.model.app_model.close_to_tray.get():
            log.info("Ignore close event and hide to tray instead.")
            event.ignore()
            self.hide_to_tray()
        else:
            log.info("Accept close event and close.")
            # Closing the window is the normal way out, so it must save too.
            try:
                self.controller.app_close_and_save()
            except Exception as error:  # pylint: disable=broad-exception-caught
                log_error(error)
            event.accept()

    def close_after(self, milliseconds: int):
        # single shot: if the close is ignored (close to tray) retrying
        # every interval would only log forever and never exit
        self.close_timer.setSingleShot(True)
        self.close_timer.timeout.connect(self.close)
        self.close_timer.start(milliseconds)

    def bring_to_foreground(self):
        self.setWindowFlag(QtCore.Qt.WindowType.Window)
        self.setWindowFlags(self.windowFlags() & (~QtCore.Qt.WindowType.Tool))
        self.setWindowState(
            self.windowState() & ~QtCore.Qt.WindowState.WindowMinimized | QtCore.Qt.WindowState.WindowActive
        )
        self.activateWindow()
        self.show()

    def hide_to_tray(self):
        if not self.controller.model.is_root_user():
            # do not hide to tray when running as root because
            # a program run as root cannot usually
            # show a tray icon
            self.setWindowFlag(QtCore.Qt.WindowType.Tool)
            self.hide()


class LegionTray:
    def __init__(self, icon, main_window: QMainWindow, controller: LegionController):
        self.tray = QSystemTrayIcon(icon, main_window)
        self.tray.setIcon(icon)
        self.tray.setVisible(True)
        self.controller = controller

        self.menu = QMenu()

        def add_action(text):
            act = QAction(text)
            self.menu.addAction(act)
            return act

        # title
        self.title = QAction("Legion")
        self.title.setEnabled(False)
        self.menu.addAction(self.title)
        # ---
        self.menu.addSeparator()
        # open
        self.open_action = QAction("Show")
        self.open_action.triggered.connect(self.controller.app_show)
        self.menu.addAction(self.open_action)
        # quit
        self.quit_action = QAction("Quit")
        self.quit_action.triggered.connect(self.controller.app_close)
        self.menu.addAction(self.quit_action)
        self.tray.setContextMenu(self.menu)
        self.tray.show()
        # ---
        self.menu.addSeparator()
        self.batteryconservation_action = QAction("Conservation Mode")
        self.menu.addAction(self.batteryconservation_action)
        self.rapid_charging_action = QAction("Rapid Charging")
        self.menu.addAction(self.rapid_charging_action)
        self.fnlock_action = QAction("Fn Lock")
        self.menu.addAction(self.fnlock_action)
        self.touchpad_action = QAction("Touchpad Enabled")
        self.menu.addAction(self.touchpad_action)
        self.always_on_usb_charging_action = QAction("Always On USB Charging")
        self.menu.addAction(self.always_on_usb_charging_action)
        # ---
        self.menu.addSeparator()
        self.preset1_action = add_action("preset")
        self.preset2_action = add_action("preset")
        self.preset3_action = add_action("preset")
        self.preset4_action = add_action("preset")
        self.preset5_action = add_action("preset")
        self.preset6_action = add_action("preset")
        self.preset7_action = add_action("preset")
        self.preset8_action = add_action("preset")
        # ---
        self.menu.addSeparator()
        self.powermode1_action = add_action("powermode")
        self.powermode2_action = add_action("powermode")
        self.powermode3_action = add_action("powermode")
        self.powermode4_action = add_action("powermode")
        # ---
        self.menu.addSeparator()
        self.star_action = QAction("Help giving a star to the github repo (click here)")
        self.star_action.triggered.connect(open_star_link)
        self.menu.addAction(self.star_action)

    def show_message(self, title):
        self.tray.setToolTip(title)
        self.tray.showMessage(title, title)

    def show(self):
        self.tray.show()


def get_resource_path(name):
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), name)
    return path


# Disable linter error since this is simplier than refactored into lookup table
# with less branches
# pylint: disable=too-many-branches
def get_icon_path(controller):
    icon_color = "color"
    if controller.model.app_model.icon_color_mode.get() == "always-color":
        icon_color = "color"
    elif controller.model.app_model.icon_color_mode.get() == "always-light":
        icon_color = "light"
    elif controller.model.app_model.icon_color_mode.get() == "always-dark":
        icon_color = "dark"
    elif controller.model.app_model.icon_color_mode.get() == "automatic":
        color_mode = get_color_mode()
        log.info("Using color mode: %s", color_mode)
        if color_mode == "dark":
            icon_color = "dark"
        elif color_mode == "light":
            icon_color = "light"
        else:
            icon_color = "color"
    elif controller.model.app_model.icon_color_mode.get() == "automatic-inverted":
        color_mode = get_color_mode()
        log.info("Using color mode: %s", color_mode)
        if color_mode == "dark":
            icon_color = "light"
        elif color_mode == "light":
            icon_color = "dark"
        else:
            icon_color = "color"

    log.info("Using icon_color %s", icon_color)
    if icon_color == "dark":
        log.info("Using icon legion_logo_dark")
        icon_path = get_resource_path("legion_logo_dark.png")
    elif icon_color == "light":
        log.info("Using icon legion_logo_light")
        icon_path = get_resource_path("legion_logo_light.png")
    else:
        log.info("Using icon legion_logo")
        icon_path = get_resource_path("legion_logo.png")
    return icon_path


def apply_commandline_settings(app_model, argv):
    """Apply the GUI command line flags on top of the loaded settings.

    Returns the names of the settings it touched: those are per-run overrides
    and must not be written back to the settings file.
    """
    overridden = set()
    if "--automaticclose" in argv:
        overridden.update({"automatic_close", "close_to_tray"})
        app_model.automatic_close.set(True)
        # the whole point of this flag is to terminate on its own, so a
        # saved "close to tray" setting must not be able to defeat it:
        # closeEvent() would otherwise ignore the close and the process
        # would never exit, hanging the smoke test
        app_model.close_to_tray.set(False)
    if "--close_to_tray" in argv:
        overridden.add("close_to_tray")
        app_model.close_to_tray.set(True)
    if "--open_closed_to_tray" in argv:
        overridden.add("open_closed_to_tray")
        app_model.open_closed_to_tray.set(True)
    return overridden


def main():
    setup_file_logging()

    # Set the desktop file name
    # This make the window icon appear on wayland
    QGuiApplication.setDesktopFileName("legion_gui.desktop")

    app = QApplication(sys.argv)
    # One style for both themes: Fusion honours the palette, so dark mode can be
    # switched at runtime without recreating the window (see apply_theme).
    app.setStyle("Fusion")

    use_legion_cli_to_write = "--use_legion_cli_to_write" in sys.argv
    expect_hwmon = bool(glob.glob(legion_linux.legion.FanCurveIO.hwmon_dir_pattern))
    controller = LegionController(app, expect_hwmon=expect_hwmon, use_legion_cli_to_write=use_legion_cli_to_write)

    # Load savable settings from file if exists
    controller.model.load_settings()
    controller.enable_settings_autosave()

    # Overwrite settings from commandline args; these stay out of the saved file
    controller.transient_settings = apply_commandline_settings(controller.model.app_model, sys.argv)

    # Overwrite settings by rules
    if controller.model.is_root_user():
        # When GUI is run as root it usually cannot display
        # a icon in the tray due to security of XServer,
        # so disable opening or closing minimized in tray,
        # otherwise there is no way to close the program
        # except sending a kill signal
        #
        # https://forum.qt.io/topic/78464/system-tray-icon-missing-when-running-as-root/5
        controller.model.app_model.open_closed_to_tray.set(False)
        controller.model.app_model.close_to_tray.set(False)

    # Resources
    icon_path = get_icon_path(controller)
    icon = QtGui.QIcon(icon_path)
    # Set tray icon to the window icon
    # Can't be use since tray icon is a svg
    # Only support png and ico
    # (maybe if PyQT6 introduce svg support)
    # QGuiApplication.setWindowIcon(icon)

    # Main Windows
    main_window = MainWindow(controller, icon)
    controller.init(read_from_hw=expect_hwmon)
    controller.apply_preferred_refresh_rate()

    # Monitoring callback is registered in init(), which runs after
    # load_settings(), so start the worker now if the setting is enabled
    if controller.model.app_model.enable_gui_monitoring.get():
        controller.start_monitoring()

    # Tray
    tray = LegionTray(icon, main_window, controller)
    tray.show()
    controller.tray = tray
    controller.init_tray()

    # Start Windows
    if controller.model.app_model.automatic_close.get():
        main_window.close_after(3000)
    main_window.show()

    # Run
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
