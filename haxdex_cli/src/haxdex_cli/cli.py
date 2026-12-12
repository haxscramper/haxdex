import argparse
import json
import sys
from pathlib import Path
from typing import Any

import commentjson
import haxdex_cli.cli_indexers  # noqa: F401
from haxdex_core.core_config import IndexServiceConfig
from haxdex_core.indexer_service import IndexService
from haxdex_core.utils import (
    stfu_logs,
)
from hstd_py_lib.pydantic_utils import model_to_json_data
from hstd_py_lib.script_logging import get_custom_traceback_handler
from loguru import logger


def main() -> None:
    handler = get_custom_traceback_handler()

    def impl(exc_type: Any, exc_value: Any, exc_traceback: Any):
        print(handler(exc_type, exc_value, exc_traceback))

    sys.excepthook = impl

    parser = argparse.ArgumentParser()
    parser.add_argument("command", help="Which action to execute")
    parser.add_argument("config", type=Path, help="Path to JSON config file")
    args = parser.parse_args()

    stfu_logs()

    cfg_path = Path(args.config).expanduser().resolve().absolute()

    if args.command == "schema":
        schema_path = cfg_path.with_stem(cfg_path.stem + "_schema").with_suffix(".json")
        schema_path.write_text(
            json.dumps(IndexServiceConfig.model_json_schema(), indent=2)
        )
        logger.info(f"Wrote schema to {schema_path!r}")
        return

    else:
        payload = commentjson.loads(cfg_path.read_text())
        cfg = IndexServiceConfig.model_validate(payload)
        assert args.command == "index"
        if cfg.index and cfg.index.reset:
            IndexService.reset_for_config(cfg)

        service = IndexService(cfg)

        logger.debug(json.dumps(model_to_json_data(cfg), indent=2))
        service.ctx.start_trace()

        try:
            service.run_index()

        finally:
            service.db.hash_cache.close()

        logger.info("Completed indexing")


if __name__ == "__main__":
    main()
