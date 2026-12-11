from pathlib import Path

from beartype import beartype
from beartype.typing import Iterable
from haxdex_core.action.action_handler import BaseAction


@beartype
def verify_move_file_actions(actions: Iterable[BaseAction]) -> None:
    """
    Verify the cross-action consistency for the move, trash and video_convert actions.
    The function accepts an iterable of actions and checks the subset of the base
    file-moving actions, skipping any action kinds it does not know about.
    """
    move_counts: dict[Path, int] = {}
    convert_counts: dict[Path, int] = {}
    trash_paths: set[Path] = set()

    for action in actions:
        src = action.file.path

        match action.kind:
            case "move":
                move_counts[src] = move_counts.get(src, 0) + 1
            case "trash":
                trash_paths.add(src)
            case "video_convert":
                convert_counts[src] = convert_counts.get(src, 0) + 1
            case _:
                continue

    for src, count in move_counts.items():
        if 1 < count:
            raise ValueError(f"Multiple move actions from the same source path: {src}")
        if src in trash_paths:
            raise ValueError(
                f"Conflicting move and trash action for source path: {src}"
            )
        if src in convert_counts:
            raise ValueError(
                f"Conflicting move and video_convert action for source path: {src}"
            )

    for src, count in convert_counts.items():
        if 1 < count:
            raise ValueError(
                f"Multiple video_convert actions from the same source path: {src}"
            )
        if src in trash_paths:
            raise ValueError(
                f"Conflicting video_convert and trash action for source path: {src}"
            )
