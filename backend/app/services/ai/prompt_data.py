"""Serialize model data without allowing it to define prompt structure."""

import json
from typing import Any


def encode_prompt_data(value: object, *, dense: bool = False) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":") if dense else None)
    return encoded.replace("<", "\\u003c").replace(">", "\\u003e")


def untrusted_prompt_block(
    block_id: str, value: dict[str, Any], *, json_label: str = "", dense: bool = False
) -> str:
    return (
        f'<untrusted_source_data id="{block_id}">\n'
        f"{json_label}{encode_prompt_data(value, dense=dense)}\n"
        "</untrusted_source_data>"
    )
