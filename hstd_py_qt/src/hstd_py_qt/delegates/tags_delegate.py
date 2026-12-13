from typing import Annotated, override

from beartype import beartype
from pydantic import BaseModel, ConfigDict, Field, model_validator
from PyQt6.QtCore import (
    QAbstractItemModel,
    QEvent,
    QModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
)
from PyQt6.QtGui import QColor, QMouseEvent, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionViewItem,
    QWidget,
)


class SelectableTag(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Annotated[str, Field(min_length=1)]
    probability: Annotated[float, Field(ge=0, le=1)] | None = None
    category: str | None = None
    is_selected: bool = False


class TagsCollection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tags: tuple[SelectableTag, ...] = ()

    @model_validator(mode="after")
    def validate_unique_tags(self) -> "TagsCollection":
        seen: set[tuple[str | None, str]] = set()

        for tag in self.tags:
            key = (tag.category, tag.name)
            if key in seen:
                raise ValueError(
                    f"Duplicate tag name={tag.name!r}, category={tag.category!r}; "
                    "tag identities must be unique within a collection"
                )
            seen.add(key)

        return self

    def with_selection(
        self,
        position: int,
        selected: bool,
    ) -> "TagsCollection":
        if not 0 <= position < len(self.tags):
            raise IndexError(
                f"Cannot select tag at position {position}; "
                f"collection contains {len(self.tags)} tags"
            )

        updated = list(self.tags)
        updated[position] = updated[position].model_copy(
            update={"is_selected": selected}
        )
        return TagsCollection(tags=tuple(updated))


@beartype
class TagsDelegate(QStyledItemDelegate):
    def bandHeight(self, option: QStyleOptionViewItem) -> int:
        return max(24, option.fontMetrics.height() + 8)

    def tagRect(
        self,
        option: QStyleOptionViewItem,
        position: int,
    ) -> QRect:
        height = self.bandHeight(option)
        return QRect(
            option.rect.x() + 3,
            option.rect.y() + 3 + position * height,
            max(0, option.rect.width() - 6),
            height,
        )

    @override
    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        content = index.data(Qt.ItemDataRole.EditRole)
        return QSize(260, 6 + self.bandHeight(option) * len(content.tags))

    @override
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget | None:
        return None

    @override
    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ""

        style = (
            styled.widget.style() if styled.widget is not None else QApplication.style()
        )
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            styled,
            painter,
            styled.widget,
        )

        content: TagsCollection = index.data(Qt.ItemDataRole.EditRole)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEditable)

        painter.save()
        painter.setClipRect(styled.rect)
        painter.setFont(styled.font)

        for position, tag in enumerate(content.tags):
            rect = self.tagRect(styled, position)

            if tag.probability is None:
                color = QColor("#a8edf2")
            elif 0.8 <= tag.probability:
                color = QColor("#ffb4b4")
            elif 0.6 <= tag.probability:
                color = QColor("#ffd09b")
            elif 0.4 <= tag.probability:
                color = QColor("#fff0a0")
            else:
                color = QColor("#bdeabb")

            painter.fillRect(rect, color)

            button = QStyleOptionButton()
            button.rect = QRect(rect.topLeft() + QPoint(3, 3), QSize(18, 18))
            button.state = (
                QStyle.StateFlag.State_On
                if tag.is_selected
                else QStyle.StateFlag.State_Off
            )
            if enabled:
                button.state |= QStyle.StateFlag.State_Enabled

            style.drawControl(
                QStyle.ControlElement.CE_CheckBox,
                button,
                painter,
                styled.widget,
            )

            text = tag.name
            if tag.category is not None:
                text = f"{tag.category}:{text}"
            if tag.probability is not None:
                text += f"  {tag.probability:.1%}"

            text_rect = rect.adjusted(26, 0, -4, 0)
            painter.setPen(QColor("#202020"))
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                styled.fontMetrics.elidedText(
                    text,
                    Qt.TextElideMode.ElideRight,
                    max(0, text_rect.width()),
                ),
            )

        painter.restore()

    @override
    def editorEvent(
        self,
        event: QEvent,
        model: QAbstractItemModel,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> bool:
        if not index.flags() & Qt.ItemFlag.ItemIsEditable:
            return False

        if isinstance(event, QMouseEvent):
            if (
                event.button() == Qt.MouseButton.LeftButton
                and event.type() == QEvent.Type.MouseButtonRelease
            ):
                content: TagsCollection = index.data(Qt.ItemDataRole.EditRole)

                for position, tag in enumerate(content.tags):
                    if self.tagRect(option, position).contains(
                        event.position().toPoint()
                    ):
                        return model.setData(
                            index,
                            content.with_selection(
                                position,
                                not tag.is_selected,
                            ),
                            Qt.ItemDataRole.EditRole,
                        )

        return super().editorEvent(event, model, option, index)
