"""The one door to an LLM. Every other module goes through ExplainProvider.

Backends, chosen by COACH_PROVIDER:

- claude_cli (default here): shells out to the developer's signed-in `claude`
  CLI. Personal use only: a claude.ai login must not ship inside a product,
  so a distributed build has to default to something else.
- ollama: a local model, OLLAMA_MODEL, for optional live Q&A.
- anthropic_api: placeholder for a future Console API key.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from typing import Protocol

import httpx

SYSTEM_PROMPT = (
    "You are a chess coach writing short notes for an opening trainer. You explain; "
    "you never calculate or suggest moves of your own. Use only the moves and evaluations "
    "you are given. Write plain prose with no headings, no lists, and no dashes as "
    "punctuation."
)


class ProviderError(RuntimeError):
    pass


class ExplainProvider(Protocol):
    name: str
    model: str

    def explain(self, prompt: str) -> str: ...


class ClaudeCliProvider:
    """`claude -p` with the user's Pro login.

    The prompt goes over stdin (Windows caps command lines near 32k chars).
    Tools, MCP servers and session files are all off: this is a pure text
    call. It runs from a scratch directory so the repo's CLAUDE.md is not
    loaded into the coach's context.
    """

    name = "claude_cli"

    def __init__(self, model: str | None = None, timeout: float = 180.0) -> None:
        self.requested_model = model
        self.model = model or "default"
        self.timeout = timeout
        if os.environ.get("ANTHROPIC_API_KEY"):
            # claude -p would bill the key instead of the Pro plan.
            raise ProviderError(
                "ANTHROPIC_API_KEY is set; unset it to use the claude_cli backend "
                "on your Pro login, or switch COACH_PROVIDER."
            )

    def explain(self, prompt: str) -> str:
        cmd = [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--system-prompt",
            SYSTEM_PROMPT,
        ]
        if self.requested_model:
            cmd += ["--model", self.requested_model]
        with tempfile.TemporaryDirectory() as scratch:
            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=self.timeout,
                    cwd=scratch,
                )
            except FileNotFoundError as e:
                raise ProviderError("`claude` is not on PATH; install and sign in first") from e
            except subprocess.TimeoutExpired as e:
                raise ProviderError(f"claude timed out after {self.timeout}s") from e
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            detail = (proc.stderr or proc.stdout).strip()[:300]
            raise ProviderError(f"claude exited {proc.returncode}: {detail}") from e
        if out.get("is_error") or out.get("subtype") != "success":
            raise ProviderError(f"claude failed: {str(out.get('result'))[:300]}")
        used = list(out.get("modelUsage") or {})
        if used:
            self.model = used[0]
        return str(out["result"]).strip()


class OllamaProvider:
    name = "ollama"

    def __init__(self, model: str, host: str = "http://localhost:11434") -> None:
        self.model = model
        self.host = host

    def explain(self, prompt: str) -> str:
        try:
            res = httpx.post(
                f"{self.host}/api/generate",
                json={
                    "model": self.model,
                    "system": SYSTEM_PROMPT,
                    "prompt": prompt,
                    "stream": False,
                },
                timeout=300,
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"ollama not reachable at {self.host}: {e}") from e
        if res.status_code != 200:
            raise ProviderError(f"ollama returned {res.status_code}: {res.text[:300]}")
        return str(res.json()["response"]).strip()


class AnthropicApiProvider:
    name = "anthropic_api"
    model = "unset"

    def explain(self, prompt: str) -> str:
        raise NotImplementedError("anthropic_api backend is a placeholder for now")


def get_provider(name: str | None = None) -> ExplainProvider:
    name = name or os.environ.get("COACH_PROVIDER") or "claude_cli"
    if name == "claude_cli":
        return ClaudeCliProvider(model=os.environ.get("COACH_MODEL") or None)
    if name == "ollama":
        model = os.environ.get("OLLAMA_MODEL")
        if not model:
            raise ProviderError("set OLLAMA_MODEL in .env to use the ollama backend")
        return OllamaProvider(model)
    if name == "anthropic_api":
        return AnthropicApiProvider()
    raise ProviderError(f"unknown COACH_PROVIDER {name!r}")
