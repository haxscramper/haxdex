import argparse
import sys
from pathlib import Path

from beartype import beartype
from beartype.typing import Any
from haxdex_read_media.resources.wd_tagger import WdTaggerResult
from hstd_py_qt.file_view.column_model import AbstractColumnItemModel, ColumnSpec
from hstd_py_qt.file_view.column_sort_filter_proxy import ColumnSortFilterProxyModel
from hstd_py_qt.file_view.configurable_widget import Configurable
from hstd_py_qt.file_view.image_content_view_builder import ScaledImagePreview
from hstd_py_qt.file_view.sci_editor import SciEditor
from pydantic import BaseModel, Field
from PyQt6.Qsci import QsciLexerCustom, QsciScintilla
from PyQt6.QtCore import (
    QAbstractItemModel,
    QEvent,
    QLocale,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRectF,
    QRegularExpression,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QFocusEvent,
    QFont,
    QImage,
    QImageReader,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QShortcut,
    QTextCharFormat,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QApplication,
    QDialog,
    QHeaderView,
    QMainWindow,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from haxdex.gui.common.qt_model_roles import CustomModelRole


class CaptionPreviewRow(BaseModel, extra="forbid"):
    path: Path
    text_caption: str
    wd_tags: WdTaggerResult | None = None


class HighlightPattern(BaseModel, extra="forbid"):
    color: str
    regexp: str


class CaptionPreviewConfig(BaseModel, extra="forbid"):
    directory: Path

    caption_suffix: str = ".txt"
    failed_caption_suffix: str = ".txt.failed"
    wd_tags_suffix: str = ".booru.json"

    highlight_patterns: list[HighlightPattern] = Field(default_factory=list)

    # Absolute image paths identify the first-known caption across sessions.
    caption_history: dict[str, str] = Field(default_factory=dict)

    show_wd_tags: bool = True
    wd_tags: list[str] = Field(default_factory=list)
    wd_sort_descending: bool = True
    wd_score_precision: int = Field(default=3, ge=0)

    window_title: str = "Tag dataset"
    window_width: int = Field(default=1100, gt=0)
    window_height: int = Field(default=800, gt=0)

    image_dialog_width: int = Field(default=1000, gt=0)
    image_dialog_height: int = Field(default=800, gt=0)

    image_column_title: str = "Image"
    caption_column_title: str = "Caption"
    wd_column_title: str = "Tag probability sum"

    image_column_width: int = Field(default=520, gt=0)
    wd_column_width: int = Field(default=200, gt=0)
    row_height: int = Field(default=400, gt=0)

    preview_width: int = Field(default=480, gt=0)
    preview_height: int = Field(default=360, gt=0)
    image_padding: int = Field(default=4, ge=0)
    image_loading_text: str = "loading…"

    caption_font_family: str | None = None
    caption_font_size: int = Field(default=14, gt=0)
    caption_editor_margin: int = Field(default=4, ge=0)
    highlight_box_width: int = Field(default=2, gt=0)


@beartype
def collect_rows(config: CaptionPreviewConfig) -> list[CaptionPreviewRow]:
    directory = config.directory.expanduser().resolve()
    if not directory.is_dir():
        raise NotADirectoryError(
            f"Cannot collect caption previews from {directory}: "
            "the configured input directory does not exist or is not a directory"
        )

    extensions = {
        f".{bytes(image_format).decode('ascii').lower()}"
        for image_format in QImageReader.supportedImageFormats()
    }
    images = sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in extensions
        ),
        key=lambda path: path.name.casefold(),
    )

    rows: list[CaptionPreviewRow] = []
    for image in images:
        caption = image.with_suffix(config.caption_suffix)
        failed_caption = image.with_suffix(config.failed_caption_suffix)
        wd_path = image.with_suffix(config.wd_tags_suffix)

        if caption.exists():
            text_caption = caption.read_text()
        elif failed_caption.exists():
            text_caption = failed_caption.read_text()
        else:
            text_caption = ""

        wd_tags = (
            WdTaggerResult.model_validate_json(wd_path.read_text())
            if wd_path.exists()
            else None
        )

        config.caption_history.setdefault(str(image), text_caption)
        rows.append(
            CaptionPreviewRow(
                path=image,
                text_caption=text_caption,
                wd_tags=wd_tags,
            )
        )

    return rows


@beartype
def compile_patterns(
    config: CaptionPreviewConfig,
) -> list[tuple[QRegularExpression, QTextCharFormat]]:
    patterns: list[tuple[QRegularExpression, QTextCharFormat]] = []

    for position, specification in enumerate(config.highlight_patterns):
        color = QColor(specification.color)
        if not color.isValid():
            raise ValueError(
                f"highlight_patterns[{position}].color is "
                f"{specification.color!r}: expected a valid Qt color"
            )

        expression = QRegularExpression(specification.regexp)
        if not expression.isValid():
            raise ValueError(
                f"highlight_patterns[{position}].regexp is "
                f"{specification.regexp!r}: invalid regular expression at offset "
                f"{expression.patternErrorOffset()}: {expression.errorString()}"
            )

        text_format = QTextCharFormat()
        text_format.setForeground(color)
        patterns.append((expression, text_format))

    return patterns


@beartype
def caption_navigation(event: QKeyEvent) -> tuple[int, bool] | None:
    modifiers = event.modifiers()

    if event.key() not in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
        return None

    if modifiers & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
        return None

    if modifiers & Qt.KeyboardModifier.ControlModifier:
        return (0, True)
    else:
        backwards = event.key() == Qt.Key.Key_Backtab or bool(
            modifiers & Qt.KeyboardModifier.ShiftModifier
        )
        return (-1 if backwards else 1, False)


@beartype
class ImageLoaderSignals(QObject):
    done = pyqtSignal(object, int, int, QImage, str)


@beartype
class ImageLoader(QRunnable):
    def __init__(
        self,
        path: Path,
        size: QSize,
        signals: ImageLoaderSignals,
    ) -> None:
        super().__init__()
        self.path = path
        self.size = QSize(size)
        self.signals = signals

    def run(self) -> None:
        reader = QImageReader(str(self.path))
        reader.setAutoTransform(True)
        original_size = reader.size()

        if original_size.isValid():
            reader.setScaledSize(
                original_size.scaled(
                    self.size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                )
            )

        image = reader.read()
        error = reader.errorString() if image.isNull() else ""

        if not image.isNull():
            image = image.scaled(
                self.size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

        self.signals.done.emit(
            self.path,
            self.size.width(),
            self.size.height(),
            image,
            error,
        )


@beartype
class ImageDelegate(QStyledItemDelegate):
    def __init__(
        self,
        view: QTableView,
        config: CaptionPreviewConfig,
    ) -> None:
        super().__init__(view)
        self.view = view
        self.config = config
        self.cache: dict[tuple[Path, int, int], QImage] = {}
        self.pending: set[tuple[Path, int, int]] = set()
        self.pool = QThreadPool.globalInstance()
        self.signals = ImageLoaderSignals(self)
        self.signals.done.connect(self.on_done)

    def on_done(
        self,
        path: Path,
        width: int,
        height: int,
        image: QImage,
        error: str,
    ) -> None:
        key = (path, width, height)
        self.pending.remove(key)

        if image.isNull():
            raise ValueError(
                f"Cannot create a {width}×{height} preview for {path}: {error}"
            )

        self.cache[key] = image
        self.view.viewport().update()

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        padding = self.config.image_padding * 2
        return QSize(
            self.config.preview_width + padding,
            self.config.preview_height + padding,
        )

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        background = QStyleOptionViewItem(option)
        self.initStyleOption(background, index)
        background.text = ""

        widget = option.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            background,
            painter,
            widget,
        )

        path = index.data(Qt.ItemDataRole.DisplayRole)
        width = self.config.preview_width
        height = self.config.preview_height
        key = (path, width, height)
        image = self.cache.get(key)

        if image is None:
            if key not in self.pending:
                self.pending.add(key)
                self.pool.start(ImageLoader(path, QSize(width, height), self.signals))

            painter.drawText(
                option.rect,
                Qt.AlignmentFlag.AlignCenter,
                self.config.image_loading_text,
            )
            return

        padding = self.config.image_padding
        available = option.rect.adjusted(padding, padding, -padding, -padding)
        if available.width() <= 0 or available.height() <= 0:
            return

        target_size = image.size().scaled(
            available.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        target = QRectF(
            available.x() + (available.width() - target_size.width()) / 2,
            available.y() + (available.height() - target_size.height()) / 2,
            target_size.width(),
            target_size.height(),
        )

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, image)
        painter.restore()


@beartype
class CaptionHighlighter(QsciLexerCustom):
    """Apply regex text formats and matching colored box indicators."""

    first_indicator = 8
    available_indicators = 24

    def __init__(
        self,
        editor: QsciScintilla,
        patterns: list[tuple[QRegularExpression, QTextCharFormat]],
    ) -> None:
        super().__init__(editor)

        if self.available_indicators < len(patterns):
            raise ValueError(
                f"Caption highlighting received {len(patterns)} patterns, "
                f"but only {self.available_indicators} box indicators are available "
                f"(IDs {self.first_indicator} through 31)."
            )

        self.editor = editor
        self.patterns = patterns

    def language(self) -> str:
        return "Caption"

    def description(self, style: int) -> str:
        if style == 0:
            return "Default caption text"
        elif 1 <= style <= len(self.patterns):
            return f"Caption pattern {style}"
        else:
            return ""

    def configure_formats(self, font: QFont) -> None:
        self.setDefaultFont(font)
        self.setDefaultColor(self.editor.color())
        self.setDefaultPaper(self.editor.paper())

        self.setFont(font, 0)
        self.setColor(self.editor.color(), 0)
        self.setPaper(self.editor.paper(), 0)

        for index, (expression, text_format) in enumerate(self.patterns):
            style = index + 1
            indicator = self.first_indicator + index
            color = text_format.foreground().color()

            self.setFont(text_format.font().resolve(font), style)
            self.setColor(color, style)

            if text_format.background().style() != Qt.BrushStyle.NoBrush:
                self.setPaper(text_format.background().color(), style)
            else:
                self.setPaper(self.editor.paper(), style)

            self.editor.indicatorDefine(
                QsciScintilla.IndicatorStyle.BoxIndicator,
                indicator,
            )
            self.editor.setIndicatorForegroundColor(color, indicator)
            self.editor.setIndicatorDrawUnder(True, indicator)

    def styleText(self, start: int, end: int) -> None:
        source = self.editor.text()
        styles = bytearray(len(source.encode("utf-8")))
        line_offset = 0

        for line in source.splitlines(keepends=True):
            content = line.rstrip("\r\n")

            # Qt regex offsets use UTF-16; Scintilla positions use UTF-8 bytes.
            byte_offsets = [0]
            byte_offset = 0
            for character in content:
                if 0xFFFF < ord(character):
                    byte_offsets.append(byte_offset)
                byte_offset += len(character.encode("utf-8"))
                byte_offsets.append(byte_offset)

            for index, (expression, text_format) in enumerate(self.patterns):
                matches = expression.globalMatch(content)
                while matches.hasNext():
                    match = matches.next()
                    match_start = line_offset + byte_offsets[match.capturedStart()]
                    match_end = line_offset + byte_offsets[match.capturedEnd()]
                    styles[match_start:match_end] = bytes([index + 1]) * (
                        match_end - match_start
                    )

            line_offset += len(line.encode("utf-8"))

        for index in range(len(self.patterns)):
            self.editor.SendScintilla(
                QsciScintilla.SCI_SETINDICATORCURRENT,
                self.first_indicator + index,
            )
            self.editor.SendScintilla(
                QsciScintilla.SCI_INDICATORCLEARRANGE,
                0,
                len(styles),
            )

        self.startStyling(0)
        position = 0

        # Styling final runs preserves the original "later patterns win" behavior.
        while position < len(styles):
            style = styles[position]
            run_end = position + 1
            while run_end < len(styles) and styles[run_end] == style:
                run_end += 1

            self.setStyling(run_end - position, style)

            if style != 0:
                self.editor.SendScintilla(
                    QsciScintilla.SCI_SETINDICATORCURRENT,
                    self.first_indicator + style - 1,
                )
                self.editor.SendScintilla(
                    QsciScintilla.SCI_INDICATORFILLRANGE,
                    position,
                    run_end - position,
                )

            position = run_end


@beartype
class CaptionEditor(SciEditor):
    editingFinished = pyqtSignal()
    navigation = pyqtSignal(int, bool)

    def __init__(
        self,
        config: CaptionPreviewConfig,
        patterns: list[tuple[QRegularExpression, QTextCharFormat]],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)

        font = QFont()
        if config.caption_font_family is not None:
            font.setFamily(config.caption_font_family)
        font.setPointSize(config.caption_font_size)

        self.editor_font = font
        self.setFont(font)
        self.setMargins(0)
        self.setWrapMode(QsciScintilla.WrapMode.WrapWord)
        self.setCaretLineVisible(False)
        self.setIndentationGuides(False)
        self.setBraceMatching(QsciScintilla.BraceMatch.NoBraceMatch)

        self.highlighter = CaptionHighlighter(self, patterns)
        self.set_editor_lexer(self.highlighter)
        self.highlighter.configure_formats(font)

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QKeyEvent):
            navigation = caption_navigation(event)
            if navigation is not None:
                if event.type() == QEvent.Type.KeyPress:
                    self.navigation.emit(*navigation)
                    event.accept()
                    return True
                elif event.type() == QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True

        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.matches(QKeySequence.StandardKey.Undo):
            self.undo()
            event.accept()
        elif event.matches(QKeySequence.StandardKey.Redo) or (
            event.key() == Qt.Key.Key_Z
            and event.modifiers()
            == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        ):
            self.redo()
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.editingFinished.emit()


@beartype
class CaptionDelegate(QStyledItemDelegate):
    navigation = pyqtSignal(QModelIndex, int, bool)

    def __init__(
        self,
        config: CaptionPreviewConfig,
        patterns: list[tuple[QRegularExpression, QTextCharFormat]],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.patterns = patterns

    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> CaptionEditor:
        editor = CaptionEditor(self.config, self.patterns, parent)
        persistent_index = QPersistentModelIndex(index)

        editor.editingFinished.connect(lambda: self.commitData.emit(editor))
        editor.navigation.connect(
            lambda offset, toggle: self.navigation.emit(
                QModelIndex(persistent_index),
                offset,
                toggle,
            )
        )
        return editor

    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        if isinstance(editor, CaptionEditor):
            text = index.data(Qt.ItemDataRole.EditRole)
            if editor.text() != text:
                editor.setText(text)

    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex,
    ) -> None:
        if isinstance(editor, CaptionEditor):
            model.setData(
                index,
                editor.text(),
                Qt.ItemDataRole.EditRole,
            )

    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        margin = self.config.caption_editor_margin
        editor.setGeometry(option.rect.adjusted(margin, margin, -margin, -margin))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, CaptionEditor):
            return False
        else:
            return super().eventFilter(watched, event)


@beartype
class ProbabilityDelegate(QStyledItemDelegate):
    def __init__(
        self,
        config: CaptionPreviewConfig,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.config = config

    def displayText(self, value: Any, locale: QLocale) -> str:
        if value is None:
            return ""
        else:
            return locale.toString(float(value), "f", self.config.wd_score_precision)


@beartype
class PreviewColumn(ColumnSpec):
    def __init__(
        self,
        title: str,
        delegate: QAbstractItemDelegate,
    ) -> None:
        self.title = title
        self.delegate = delegate

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        return False

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
            return self.title
        else:
            return None

    def getDelegate(self) -> QAbstractItemDelegate:
        return self.delegate


@beartype
class ImageColumn(PreviewColumn):
    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        row = index.internalPointer()

        match role:
            case Qt.ItemDataRole.DisplayRole:
                return row.path
            case Qt.ItemDataRole.ToolTipRole:
                return str(row.path)
            case CustomModelRole.SortDataRole.value:
                return row.path.name.casefold()
            case _:
                return None


@beartype
class CaptionColumn(PreviewColumn):
    def __init__(
        self,
        config: CaptionPreviewConfig,
        delegate: CaptionDelegate,
    ) -> None:
        super().__init__(config.caption_column_title, delegate)
        self.config = config

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        row = index.internalPointer()

        match role:
            case (
                Qt.ItemDataRole.DisplayRole
                | Qt.ItemDataRole.EditRole
                | CustomModelRole.SortDataRole.value
            ):
                return row.text_caption
            case Qt.ItemDataRole.ToolTipRole:
                return str(row.path.with_suffix(self.config.caption_suffix))
            case Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            case _:
                return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return super().flags(index) | Qt.ItemFlag.ItemIsEditable

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if role != Qt.ItemDataRole.EditRole:
            return False

        row = index.internalPointer()
        caption = row.path.with_suffix(self.config.caption_suffix)

        if not isinstance(value, str):
            raise TypeError(
                f"Cannot save caption {caption}: expected a string, "
                f"received {type(value).__name__}"
            )

        if value == row.text_caption:
            return False

        caption.write_text(value)
        row.text_caption = value
        return True


@beartype
class WdTagsColumn(PreviewColumn):
    def __init__(
        self,
        config: CaptionPreviewConfig,
        delegate: ProbabilityDelegate,
    ) -> None:
        super().__init__(config.wd_column_title, delegate)
        self.selected_tags = frozenset(config.wd_tags)

    def probability_sum(self, row: CaptionPreviewRow) -> float:
        if row.wd_tags is None:
            return 0.0
        else:
            return sum(
                (
                    tag.probability
                    for tag in row.wd_tags.tags
                    if tag.name in self.selected_tags
                ),
                start=0.0,
            )

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        row = index.internalPointer()

        match role:
            case (
                Qt.ItemDataRole.DisplayRole
                | Qt.ItemDataRole.EditRole
                | CustomModelRole.SortDataRole.value
            ):
                return self.probability_sum(row)
            case Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
            case _:
                return None


@beartype
class DatasetModel(AbstractColumnItemModel):
    def __init__(
        self,
        rows: list[CaptionPreviewRow],
        columns: list[ColumnSpec],
        parent: QObject,
    ) -> None:
        super().__init__(columns=columns, parent=parent)
        self.rows = rows

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if parent.isValid():
            return QModelIndex()
        if row < 0 or len(self.rows) <= row:
            return QModelIndex()
        if column < 0 or len(self.columns) <= column:
            return QModelIndex()
        return self.createIndex(row, column, self.rows[row])

    def parent(self, index: QModelIndex) -> QModelIndex:
        return QModelIndex()

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Vertical:
            if role == Qt.ItemDataRole.DisplayRole:
                return section + 1
            else:
                return None
        else:
            return super().headerData(section, orientation, role)

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        changed = super().setData(index, value, role)
        if changed:
            self.dataChanged.emit(
                index,
                index,
                [Qt.ItemDataRole.DisplayRole],
            )
        return changed


@beartype
class ImagePreviewDialog(QDialog):
    def __init__(
        self,
        path: Path,
        config: CaptionPreviewConfig,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(str(path))
        self.resize(
            config.image_dialog_width,
            config.image_dialog_height,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(ScaledImagePreview(str(path), self))

        self.close_shortcuts: list[QShortcut] = []
        for sequence in (QKeySequence("q"), QKeySequence("Esc")):
            shortcut = QShortcut(sequence, self)
            shortcut.setContext(
                Qt.ShortcutContext.WidgetWithChildrenShortcut,
            )
            shortcut.activated.connect(self.reject)
            self.close_shortcuts.append(shortcut)


@beartype
class DatasetTable(QTableView):
    navigation = pyqtSignal(int, bool)
    previewRequested = pyqtSignal(QModelIndex)

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QKeyEvent):
            navigation = caption_navigation(event)
            if navigation is not None:
                if event.type() == QEvent.Type.KeyPress:
                    self.navigation.emit(*navigation)
                    event.accept()
                    return True
                elif event.type() == QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True

        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        index = self.currentIndex()
        if (
            index.isValid()
            and index.column() == 0
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.previewRequested.emit(index)
            event.accept()
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        index = self.indexAt(event.position().toPoint())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and index.isValid()
            and index.column() == 0
        ):
            self.setCurrentIndex(index)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.previewRequested.emit(index)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.pixelDelta().y()
        scrollbar = self.verticalScrollBar()

        if 0 < delta:
            scrollbar.setValue(scrollbar.value() - 1)
        elif delta < 0:
            scrollbar.setValue(scrollbar.value() + 1)

        event.accept()


@beartype
def compare_equal(left: Any, right: Any) -> int:
    return 0


@beartype
def compare_probabilities(left: Any, right: Any) -> int:
    if left < right:
        return -1
    elif right < left:
        return 1
    else:
        return 0


@beartype
class DatasetWindow(QMainWindow, Configurable[CaptionPreviewConfig]):
    def __init__(self, config: CaptionPreviewConfig) -> None:
        super().__init__()

        self.table = DatasetTable(self)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.table.setWordWrap(False)
        self.table.setTabKeyNavigation(False)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectItems,
        )
        self.table.navigation.connect(self.on_table_navigation)
        self.table.previewRequested.connect(self.on_preview_requested)
        self.setCentralWidget(self.table)

        self.proxy = ColumnSortFilterProxyModel(self)
        self.dataset_model: DatasetModel | None = None
        self.caption_delegate: CaptionDelegate | None = None

        self.image_delegate = ImageDelegate(self.table, config)
        self.probability_delegate = ProbabilityDelegate(config, self.table)

        configure_action = QAction("Configure…", self)
        configure_action.triggered.connect(self.on_configure)
        self.menuBar().addAction(configure_action)

        self.initialize_config(
            config,
            parent=self,
            apply=self.apply_config,
        )

    def on_configure(self, checked: bool) -> None:
        self.show_config_dialog()

    def on_table_navigation(self, offset: int, toggle: bool) -> None:
        self.on_editor_navigation(
            self.table.currentIndex(),
            offset,
            toggle,
        )

    def on_editor_navigation(
        self,
        index: QModelIndex,
        offset: int,
        toggle: bool,
    ) -> None:
        count = self.proxy.rowCount()
        if count == 0:
            return

        row = index.row() if index.isValid() else 0
        column = index.column() if index.isValid() else 0

        if toggle:
            target_row = row
            target_column = 1 if column == 0 else 0
        else:
            target_row = (row + offset) % count
            target_column = 1

        target = self.proxy.index(target_row, target_column)
        self.table.setCurrentIndex(target)
        self.table.scrollTo(
            target,
            QAbstractItemView.ScrollHint.EnsureVisible,
        )

        reason = (
            Qt.FocusReason.BacktabFocusReason
            if offset < 0
            else Qt.FocusReason.TabFocusReason
        )
        if target_column == 1:
            editor = self.table.indexWidget(target)
            if isinstance(editor, CaptionEditor):
                editor.setFocus(reason)
        else:
            self.table.setFocus(reason)

    def on_preview_requested(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() != 0:
            return

        path = index.data(Qt.ItemDataRole.DisplayRole)
        dialog = ImagePreviewDialog(path, self.config, self)
        dialog.exec()

    def commit_editors(self) -> None:
        if self.caption_delegate is None or self.table.model() is None:
            return

        for row in range(self.proxy.rowCount()):
            index = self.proxy.index(row, 1)
            editor = self.table.indexWidget(index)
            if isinstance(editor, CaptionEditor):
                self.caption_delegate.setModelData(
                    editor,
                    self.proxy,
                    index,
                )

    def apply_config(self, config: CaptionPreviewConfig) -> None:
        patterns = compile_patterns(config)
        self.commit_editors()
        rows = collect_rows(config)

        old_model = self.dataset_model
        old_caption_delegate = self.caption_delegate

        self.table.setModel(None)
        self.proxy.sort(-1)

        self.image_delegate.config = config
        self.probability_delegate.config = config
        self.caption_delegate = CaptionDelegate(config, patterns, self.table)
        self.caption_delegate.navigation.connect(self.on_editor_navigation)

        columns: list[ColumnSpec] = [
            ImageColumn(config.image_column_title, self.image_delegate),
            CaptionColumn(config, self.caption_delegate),
        ]
        if config.show_wd_tags:
            columns.append(WdTagsColumn(config, self.probability_delegate))

        self.dataset_model = DatasetModel(rows, columns, self)
        self.proxy.setSourceModel(self.dataset_model)

        # Other columns compare equal so their priority cannot override the score.
        for column in range(self.dataset_model.columnCount()):
            self.proxy.setSortRule(column, compare_equal)

        if config.show_wd_tags:
            self.proxy.setSortRule(2, compare_probabilities)
            order = (
                Qt.SortOrder.DescendingOrder
                if config.wd_sort_descending
                else Qt.SortOrder.AscendingOrder
            )
            self.proxy.sort(2, order)
        else:
            self.proxy.sort(-1)

        self.table.setModel(self.proxy)
        self.dataset_model.configureView(self.table)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, config.image_column_width)

        if config.show_wd_tags:
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(2, config.wd_column_width)

        self.table.verticalHeader().setDefaultSectionSize(config.row_height)
        self.setWindowTitle(
            f"{config.window_title} — {config.directory.expanduser().resolve()}"
        )
        self.resize(config.window_width, config.window_height)

        for row in range(self.proxy.rowCount()):
            self.table.openPersistentEditor(self.proxy.index(row, 1))

        if old_model is not None:
            old_model.deleteLater()
        if old_caption_delegate is not None:
            old_caption_delegate.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.commit_editors()
        super().closeEvent(event)


@beartype
def main() -> int:
    parser = argparse.ArgumentParser(
        description="Preview and edit image captions using a JSON configuration."
    )
    parser.add_argument("config", type=Path)
    arguments = parser.parse_args()

    config_path: Path = arguments.config.expanduser().resolve()
    if config_path.is_dir():
        config_path = config_path / "config.json"
        if not config_path.exists():
            config_path.write_text(
                CaptionPreviewConfig(directory=config_path.parent).model_dump_json(
                    indent=2
                )
            )

    config = CaptionPreviewConfig.model_validate_json(config_path.read_text())

    directory = config.directory.expanduser()
    if not directory.is_absolute():
        directory = config_path.parent / directory
    config.directory = directory.resolve()

    application = QApplication([sys.argv[0]])
    window = DatasetWindow(config)
    window.show()

    try:
        return application.exec()
    finally:
        config_path.write_text(window.config.model_dump_json(indent=2))


if __name__ == "__main__":
    sys.exit(main())
