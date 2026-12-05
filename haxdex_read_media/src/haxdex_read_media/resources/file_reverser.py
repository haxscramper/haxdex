from haxdex_core.job_types import BaseResource, BaseResourceConfig
from pydantic import BaseModel


class ReverseLinesRequest(BaseModel, extra="forbid"):
    lines: list[str]


class ReverserResult(BaseModel, extra="forbid"):
    lines: list[str]


class FileReverserResource(BaseResource[ReverserResult, BaseResourceConfig]):
    resource_key = "file_reverser"

    def handle(self, request: ReverseLinesRequest) -> ReverserResult:
        return ReverserResult(lines=list(reversed(request.lines)))
