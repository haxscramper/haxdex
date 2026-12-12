import base64
import io
import math
from enum import StrEnum
from pathlib import Path

import requests
from beartype import beartype
from diskcache import Cache
from haxdex_core.job_types import BaseResource, BaseResourceConfig, RunContext
from haxdex_core.utils import get_xdg_cache_dir
from hstd_py_lib.indent_logging import IndentedConfigInit
from hstd_py_lib.pydantic_utils import ExceptionContextNote, FrozenModel
from PIL import Image
from pydantic import Field

from haxdex_read_media.resources.wd_tagger import WdTag, WdTaggerResult


class ResultKind(StrEnum):
    TAGS = "tags"
    TEXT = "text"


class PromptConfig(FrozenModel):
    prompt: str
    result_kind: ResultKind
    target_words: int = Field(default=250, ge=1)
    temperature: float = 0
    top_p: float = 0
    max_tokens: int = 2048


class JCaptionResult(FrozenModel):
    result: WdTaggerResult | str


class JCaptionResourceConfig(BaseResourceConfig):
    server_url: str = "http://localhost:9931"
    request_timeout: float = Field(default=300, gt=0)


class JCaptionRequest(FrozenModel):
    prompt: PromptConfig
    path: Path


_jcaption_cache = Cache(str(get_xdg_cache_dir(["jcaption", "tagging"])))


@beartype
def parse_joycaption_tags(text: str, image_path: Path) -> WdTaggerResult:
    if not text.strip():
        raise ValueError(
            f"Cannot parse JoyCaption tags for {image_path}: "
            "the model returned an empty response"
        )

    tags: list[WdTag] = []

    for position, value in enumerate(text.split(","), start=1):
        value = value.strip()

        if not value:
            continue

        category, separator, name = value.partition(":")

        if separator:
            category = category.strip()
            name = name.strip()

            if not category or not name:
                continue

            tags.append(WdTag(name=name, category=category))
        else:
            tags.append(WdTag(name=value))

    assert tags
    return WdTaggerResult(tags=tags)


class JCaptionResource(BaseResource[JCaptionResult, JCaptionResourceConfig]):
    def __init__(
        self, config: JCaptionResourceConfig, log_config: IndentedConfigInit
    ) -> None:
        super().__init__(config, log_config)

    def encode(self, image_path: Path) -> str:
        with Image.open(image_path) as source:
            image = source.convert("RGB")

        max_pixels = 1280 * 720
        width, height = image.size
        pixel_count = width * height

        if max_pixels < pixel_count:
            scale = math.sqrt(max_pixels / pixel_count)
            image = image.resize(
                (
                    max(1, int(width * scale)),
                    max(1, int(height * scale)),
                ),
                Image.Resampling.LANCZOS,
            )

        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    def describe(self, image_path: Path, prompt: PromptConfig) -> str:
        encoded_image = self.encode(image_path)

        response = requests.post(
            f"{self.config.server_url}/v1/chat/completions",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": (f"data:image/png;base64,{encoded_image}"),
                                },
                            },
                            {
                                "type": "text",
                                "text": prompt.prompt,
                            },
                        ],
                    },
                ],
                "temperature": prompt.temperature,
                "top_p": prompt.top_p,
                "max_tokens": prompt.max_tokens,
            },
            timeout=self.config.request_timeout,
        )

        with ExceptionContextNote(f"Image: {image_path}; "):
            response.raise_for_status()

        description = response.json()["choices"][0]["message"]["content"]

        if not isinstance(description, str) or not description.strip():
            raise ValueError(
                f"JoyCaption returned no textual caption for {image_path} "
                f"expected a nonempty string, got {description!r}"
            )

        return description.strip()

    @_jcaption_cache.memoize(ignore=(0,))
    def tag(self, image_path: Path, config: PromptConfig) -> WdTaggerResult | str:
        description = self.describe(image_path, config)

        if config.result_kind == ResultKind.TEXT:
            return description
        else:
            return parse_joycaption_tags(description, image_path)

    def handle(
        self,
        ctx: RunContext,
        request: JCaptionRequest,
        resources: dict[type[BaseResource], BaseResource],
    ) -> JCaptionResult:
        self.debug(f"Request {request}")
        result = self.tag(request.path, request.prompt)
        self.debug(f" -> {result}")
        return JCaptionResult(result=result)
