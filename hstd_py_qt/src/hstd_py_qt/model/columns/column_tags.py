@beartype
class TagsColumn(FieldColumn):
    def validate(self) -> None:
        if self.field.annotation is not TagsCollection:
            raise TypeError(
                f"Tags field '{'.'.join(self.path)}' must use TagsCollection; "
                f"got {self.field.annotation!r}"
            )

    def display(self, value: Any) -> str:
        return "\n".join(
            f"{'[x]' if tag.is_selected else '[ ]'} "
            f"{tag.category + ':' if tag.category is not None else ''}"
            f"{tag.name}"
            f"{f' {tag.probability:.1%}' if tag.probability is not None else ''}"
            for tag in value.tags
        )

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        return TagsDelegate(view)
