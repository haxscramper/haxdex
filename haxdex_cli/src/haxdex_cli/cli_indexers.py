"""
Import all known indexers to automatically register them in the type collection.
"""
# ruff: noqa: F401

from haxdex_core.indexer import file_size, file_stats
from haxdex_read_media.indexers import (
    comfy_input_indexer,
    exif_metadata,
    ffprobe_indexer,
    file_lsh,
    image_generation,
    image_hash,
    jcaption_indexexer,
    mime_indexer,
    pdf_indexer,
    safetensor_indexer,
    wd_indexer,
)
from haxdex_read_media.indexers.chunk_indexing import full_text
from haxdex_read_media.indexers.full_document import full_document
from haxdex_read_media.resources import (
    file_reverser,
    flm_server,
    jcaption_tagger,
    wd_tagger,
)
from haxdex_read_media.resources.pdf.pdf_extractor import PdfExtractor
