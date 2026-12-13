from contextlib import ContextDecorator
from functools import wraps
from typing import override

from hstd_py_lib.indent_logging import IndentedConfigInit, IndentLogger
from PyQt6.QtCore import (
    QCoreApplication,
    QDynamicPropertyChangeEvent,
    QEvent,
    QObject,
    QTimerEvent,
    pyqtBoundSignal,
)
from PyQt6.QtGui import (
    QContextMenuEvent,
    QDropEvent,
    QFocusEvent,
    QInputEvent,
    QInputMethodEvent,
    QKeyEvent,
    QMouseEvent,
    QMoveEvent,
    QPaintEvent,
    QResizeEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import QWidget


def describe_qobject(obj):
    if isinstance(obj, QObject):
        name = obj.objectName()
        cls = obj.metaObject().className()
        return f"{cls}(name={name!r})"
    return repr(obj)


class _EventSpy(QObject):
    def __init__(self, logger: IndentLogger, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.logger = logger

    def _describe_receiver(self, obj: QObject) -> str:
        details = [
            describe_qobject(obj),
            f"id={id(obj):#x}",
            # f"class={obj.metaObject().className()}",
        ]

        if isinstance(obj, QWidget):
            window = obj.window()
            details.extend(
                [
                    # f"focus={obj.hasFocus()}",
                    # f"focus_policy={obj.focusPolicy().name}",
                    f"geometry={obj.geometry().getRect()}",
                    # f"window=({describe_qobject(window)} id={id(window):#x})",
                ]
            )

        return " ".join(details)

    def _describe_event(self, obj: QObject, event: QEvent) -> str:
        details = [
            f"event_class={type(event).__name__}",
            # f"spontaneous={event.spontaneous()}",
            # f"accepted={event.isAccepted()}",
        ]

        if isinstance(event, QInputEvent):
            details.extend(
                [
                    f"modifiers={event.modifiers()!r}",
                    f"timestamp={event.timestamp()}",
                    f"device={event.device()!r}",
                ]
            )

        match event:
            case QMouseEvent():
                details.extend(
                    [
                        f"position={event.position()}",
                        f"scene_position={event.scenePosition()}",
                        f"global_position={event.globalPosition()}",
                        f"button={event.button().name}",
                        f"buttons={event.buttons()!r}",
                    ]
                )

            case QWheelEvent():
                details.extend(
                    [
                        f"position={event.position()}",
                        f"global_position={event.globalPosition()}",
                        f"angle_delta={event.angleDelta()}",
                        f"pixel_delta={event.pixelDelta()}",
                        f"phase={event.phase().name}",
                        f"inverted={event.inverted()}",
                        f"buttons={event.buttons()!r}",
                    ]
                )

            case QKeyEvent():
                details.extend(
                    [
                        f"key={event.key()}",
                        f"text={event.text()!r}",
                        f"auto_repeat={event.isAutoRepeat()}",
                        f"count={event.count()}",
                        f"native_scan_code={event.nativeScanCode()}",
                        f"native_virtual_key={event.nativeVirtualKey()}",
                    ]
                )

            case QFocusEvent():
                details.extend(
                    [
                        f"reason={event.reason().name}",
                        f"got_focus={event.gotFocus()}",
                        f"lost_focus={event.lostFocus()}",
                    ]
                )

            case QMoveEvent():
                details.extend(
                    [
                        f"position={event.pos()}",
                        f"old_position={event.oldPos()}",
                    ]
                )

            case QResizeEvent():
                details.extend(
                    [
                        f"size={event.size()}",
                        f"old_size={event.oldSize()}",
                    ]
                )

            case QPaintEvent():
                details.extend(
                    [
                        f"rect={event.rect().getRect()}",
                        f"region_bounds={event.region().boundingRect().getRect()}",
                        f"region_rect_count={event.region().rectCount()}",
                    ]
                )

            case QTimerEvent():
                details.append(f"timer_id={event.timerId()}")

            case QDynamicPropertyChangeEvent():
                property_name = bytes(event.propertyName()).decode()
                details.extend(
                    [
                        f"property={property_name!r}",
                        f"value={obj.property(property_name)!r}",
                    ]
                )

            case QContextMenuEvent():
                details.extend(
                    [
                        f"reason={event.reason().name}",
                        f"position={event.pos()}",
                        f"global_position={event.globalPos()}",
                        f"modifiers={event.modifiers()!r}",
                    ]
                )

            case QDropEvent():
                details.extend(
                    [
                        f"position={event.position()}",
                        f"mime_formats={event.mimeData().formats()!r}",
                        f"proposed_action={event.proposedAction().name}",
                        f"drop_action={event.dropAction().name}",
                        f"possible_actions={event.possibleActions()!r}",
                        f"modifiers={event.modifiers()!r}",
                        f"buttons={event.buttons()!r}",
                    ]
                )

            case QInputMethodEvent():
                details.extend(
                    [
                        f"preedit={event.preeditString()!r}",
                        f"commit={event.commitString()!r}",
                        f"replacement_start={event.replacementStart()}",
                        f"replacement_length={event.replacementLength()}",
                        f"attributes={event.attributes()!r}",
                    ]
                )

        return f"{event.type().name}({' '.join(details)})"

    @override
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        self.logger.debug(
            f"EVENT {self._describe_receiver(obj)} {self._describe_event(obj, event)}"
        )
        return False


class QtTrace(ContextDecorator, IndentLogger):
    def __init__(self, log_config: IndentedConfigInit):
        super().__init__(log_config=log_config)
        self._event_spy = _EventSpy(self)
        self._old_emit = pyqtBoundSignal.emit
        self._old_connect = pyqtBoundSignal.connect
        self._wrapped_slots = {}

    def _wrap_slot(self, slot):
        if slot in self._wrapped_slots:
            return self._wrapped_slots[slot]

        @wraps(slot)
        def wrapper(*args, **kwargs):
            target = getattr(slot, "__self__", None)
            self.debug(
                f"SLOT {slot!r} target={describe_qobject(target)} "
                f"args={args!r} kwargs={kwargs!r}"
            )
            return slot(*args, **kwargs)

        self._wrapped_slots[slot] = wrapper
        return wrapper

    def __enter__(self):
        app = QCoreApplication.instance()
        app.installEventFilter(self._event_spy)

        self._old_emit = pyqtBoundSignal.emit
        self._old_connect = pyqtBoundSignal.connect

        def traced_emit(bound_signal, *args):
            sender = getattr(bound_signal, "instance", None)
            self.debug(
                f"SIGNAL sender={describe_qobject(sender)} "
                f"signal={bound_signal.signal} args={args!r}"
            )
            return self._old_emit(bound_signal, *args)

        def traced_connect(bound_signal, slot, *args, **kwargs):
            wrapped = self._wrap_slot(slot)
            sender = getattr(bound_signal, "instance", None)
            self.debug(
                f"CONNECT sender={describe_qobject(sender)} "
                f"signal={bound_signal.signal} slot={slot!r}"
            )
            return self._old_connect(bound_signal, wrapped, *args, **kwargs)

        pyqtBoundSignal.emit = traced_emit
        pyqtBoundSignal.connect = traced_connect
        return self

    def __exit__(self, exc_type, exc, tb):
        app = QCoreApplication.instance()
        app.removeEventFilter(self._event_spy)
        pyqtBoundSignal.emit = self._old_emit
        pyqtBoundSignal.connect = self._old_connect
        return False
