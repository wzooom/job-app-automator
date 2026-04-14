"""Claude CLI subprocess wrapper — uses the `claude` CLI for AI tasks."""

from __future__ import annotations

import json
import logging
import subprocess
import time

from ..config import ClaudeConfig

logger = logging.getLogger(__name__)

_last_call_time: float = 0.0


class ClaudeCLIError(Exception):
    """Raised when the Claude CLI returns a non-zero exit code."""


def call_claude(
    prompt: str,
    json_schema: dict | None = None,
    config: ClaudeConfig | None = None,
) -> dict | str:
    """Call the Claude CLI with a prompt and optional JSON schema.

    When json_schema is provided, returns the parsed dict from structured_output.
    Otherwise, returns the text result string.

    CRITICAL: Prompt is passed via stdin to avoid shell injection from job descriptions.
    """
    global _last_call_time
    config = config or ClaudeConfig()

    # Rate limiting — minimum gap between calls
    elapsed = time.time() - _last_call_time
    if elapsed < config.min_delay_between_calls:
        time.sleep(config.min_delay_between_calls - elapsed)

    cmd = ["claude", "-p", "--output-format", "json", "--model", config.model]
    if json_schema:
        cmd += ["--json-schema", json.dumps(json_schema)]

    last_error = None
    for attempt in range(2):  # 1 retry
        try:
            _last_call_time = time.time()
            # Use shorter timeout on retry
            timeout = config.timeout_seconds if attempt == 0 else 60
            result = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if result.returncode != 0:
                raise ClaudeCLIError(
                    f"Claude CLI exited with code {result.returncode}: {result.stderr[:500]}"
                )

            response = json.loads(result.stdout)

            # Log cost for visibility
            cost = response.get("total_cost_usd", 0)
            if cost:
                logger.debug(f"Claude CLI cost: ${cost:.4f}")

            # CRITICAL: structured JSON is in "structured_output", NOT "result"
            if json_schema and "structured_output" in response and response["structured_output"] is not None:
                return response["structured_output"]

            return response.get("result", "")

        except subprocess.TimeoutExpired:
            last_error = f"Claude CLI timed out after {config.timeout_seconds}s"
            logger.warning(f"{last_error} (attempt {attempt + 1}/2)")
        except json.JSONDecodeError as e:
            last_error = f"Failed to parse Claude CLI JSON output: {e}"
            logger.warning(f"{last_error} (attempt {attempt + 1}/2)")
        except ClaudeCLIError:
            raise
        except Exception as e:
            last_error = str(e)
            logger.warning(f"Claude CLI error: {last_error} (attempt {attempt + 1}/2)")

        if attempt == 0:
            time.sleep(3)  # brief pause before retry

    raise ClaudeCLIError(f"Claude CLI failed after 2 attempts: {last_error}")
