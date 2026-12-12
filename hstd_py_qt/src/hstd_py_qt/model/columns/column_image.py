@beartype
class ImageColumn(FieldColumn):
    def validate(self) -> None:
        if self.field.annotation is not Path:
            raise TypeError(
                f"Image field '{'.'.join(self.path)}' must use pathlib.Path; "
                f"got {self.field.annotation!r}"
            )

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        return False

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        return ImageDelegate(view)
