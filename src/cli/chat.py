"""Interactive CLI client for the store support agent API."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from typing import Any, TextIO

import httpx

from src.config import API_HOST, API_PORT

DEFAULT_TIMEOUT = 120.0
HELP_TEXT = """Commands:
  /help       Show this help
  /clear      Clear conversation memory on the server
  /thinking   Toggle tool/reasoning trace output
  /quit       Exit (/exit also works)
"""


class CliError(Exception):
    """User-facing CLI / API error."""


@dataclass
class Session:
    token: str
    email: str
    customer_id: int
    show_thinking: bool = False


class SupportApiClient:
    """Thin sync HTTP client for /auth/login, /ask, and /conversation."""

    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = httpx.Client(base_url=self._base_url, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> SupportApiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def login(self, email: str) -> Session:
        data = self._request("POST", "/auth/login", json={"email": email})
        return Session(
            token=str(data["access_token"]),
            email=str(data["email"]),
            customer_id=int(data["customer_id"]),
        )

    def ask(self, session: Session, question: str, *, reset: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            "/ask",
            json={"question": question, "reset": reset},
            token=session.token,
        )

    def clear_conversation(self, session: Session) -> None:
        self._request("DELETE", "/conversation", token=session.token)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = self._http.request(method, path, json=json, headers=headers)
        except httpx.RequestError as exc:
            raise CliError(
                f"Cannot reach the API at {self._base_url}. "
                "Is `python scripts/run_api.py` running?"
            ) from exc

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code >= 400:
            detail = _error_detail(payload, response.status_code)
            raise CliError(detail)

        if not isinstance(payload, dict):
            raise CliError(f"Unexpected response from {path}.")
        return payload


def _error_detail(payload: Any, status_code: int) -> str:
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail
        if isinstance(detail, list):
            parts = []
            for item in detail:
                if isinstance(item, dict) and "msg" in item:
                    parts.append(str(item["msg"]))
            if parts:
                return "; ".join(parts)
    return f"Request failed (HTTP {status_code})."


def default_api_url() -> str:
    return f"http://{API_HOST}:{API_PORT}"


def format_thinking(data: dict[str, Any]) -> str:
    """Render optional tool/reasoning trace for --thinking / /thinking."""
    lines: list[str] = []
    steps = data.get("steps") or []
    if steps:
        for step in steps:
            kind = step.get("kind")
            if kind == "reasoning":
                lines.append(f"  [think] {step.get('text', '').strip()}")
            elif kind == "tool_call":
                name = step.get("name", "?")
                duration = step.get("duration_ms", 0)
                lines.append(f"  [tool] {name} ({duration} ms)")
                output = str(step.get("output", "")).strip()
                if output:
                    preview = output if len(output) <= 240 else output[:240] + "…"
                    for line in preview.splitlines():
                        lines.append(f"         {line}")
    else:
        for call in data.get("tool_calls") or []:
            lines.append(f"  [tool] {call.get('name', '?')}")
    if not lines:
        return ""
    return "\n".join(lines)


def handle_command(
    command: str,
    client: SupportApiClient,
    session: Session,
    out: TextIO,
) -> bool:
    """Handle a slash command. Returns False when the REPL should exit."""
    name = command.strip().split()[0].lower()
    if name in {"/quit", "/exit"}:
        out.write("Bye.\n")
        return False
    if name == "/help":
        out.write(HELP_TEXT)
        return True
    if name == "/clear":
        client.clear_conversation(session)
        out.write("Conversation cleared.\n")
        return True
    if name == "/thinking":
        session.show_thinking = not session.show_thinking
        state = "on" if session.show_thinking else "off"
        out.write(f"Thinking trace {state}.\n")
        return True
    out.write(f"Unknown command: {name}. Type /help for commands.\n")
    return True


def run_repl(
    client: SupportApiClient,
    session: Session,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
) -> int:
    stdout.write(f"Signed in as {session.email}\n")
    stdout.write("Commands: /help  /clear  /thinking  /quit\n\n")

    while True:
        try:
            stdout.write("You> ")
            stdout.flush()
            line = stdin.readline()
        except KeyboardInterrupt:
            stdout.write("\nBye.\n")
            return 0

        if line == "":
            stdout.write("\nBye.\n")
            return 0

        text = line.strip()
        if not text:
            continue

        if text.startswith("/"):
            try:
                if not handle_command(text, client, session, stdout):
                    return 0
            except CliError as exc:
                stdout.write(f"Error: {exc}\n")
            continue

        try:
            data = client.ask(session, text)
        except CliError as exc:
            stdout.write(f"Error: {exc}\n")
            continue

        answer = str(data.get("answer") or "").strip() or "(no answer)"
        stdout.write(f"Agent> {answer}\n")
        if session.show_thinking:
            trace = format_thinking(data)
            if trace:
                stdout.write(trace + "\n")
        stdout.write("\n")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chat with the store support agent over the HTTP API.",
    )
    parser.add_argument(
        "--api-url",
        default=default_api_url(),
        help=f"API base URL (default: {default_api_url()})",
    )
    parser.add_argument(
        "--email",
        default=None,
        help="Customer email to sign in with (skips the prompt).",
    )
    parser.add_argument(
        "--thinking",
        action="store_true",
        help="Show tool/reasoning traces after each answer.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    api_url = args.api_url.rstrip("/")

    print(f"Store Support Agent (CLI)")
    print(f"API: {api_url}")
    print()

    with SupportApiClient(api_url) as client:
        try:
            client.health()
        except CliError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        email = args.email
        if not email:
            try:
                email = input("Email: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nBye.")
                return 0
        if not email:
            print("Error: email is required.", file=sys.stderr)
            return 1

        try:
            session = client.login(email)
        except CliError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        session.show_thinking = bool(args.thinking)
        return run_repl(client, session)


if __name__ == "__main__":
    raise SystemExit(main())
