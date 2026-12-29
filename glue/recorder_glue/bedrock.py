"""One question to a model on Amazon Bedrock through the Converse API. Credentials come from the EC2 instance role; what to ask, and what to make of the answer, belongs to notes.py and speech.py."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config

# Notes from a three-hour transcript take minutes to write, and Converse sends nothing until the answer is complete.
READ_TIMEOUT_S = 300
_FENCE = re.compile(r"\A\s*```[A-Za-z]*[ \t]*\n(.*?)\n?```\s*\Z", re.DOTALL)


@lru_cache(maxsize=4)
def client(region: str) -> Any:
    return boto3.Session(region_name=region).client("bedrock-runtime", config=Config(read_timeout=READ_TIMEOUT_S, retries={"mode": "standard", "max_attempts": 4}))


def converse(bedrock: Any, model: str, content: list[dict[str, Any]], max_tokens: int, system: str = "", temperature: float = 0.0) -> tuple[str, bool]:
    """(answer text, whether it was cut off at max_tokens). model is a model id or an inference profile ARN. Errors from Bedrock raise after the SDK's own retries."""
    r = bedrock.converse(modelId=model, messages=[{"role": "user", "content": content}], inferenceConfig={"maxTokens": max_tokens, "temperature": temperature}, **({"system": [{"text": system}]} if system else {}))
    text = "".join(block.get("text", "") for block in r["output"]["message"]["content"])
    return text.strip(), r["stopReason"] == "max_tokens"


def strip_fence(text: str) -> str:
    """DeepSeek V3.2 often wraps its whole answer in a ``` fence; a fence further inside is part of the answer and stays."""
    m = _FENCE.match(text)
    return (m.group(1) if m and "```" not in m.group(1) else text).strip()
