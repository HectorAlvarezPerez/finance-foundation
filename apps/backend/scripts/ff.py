"""Read finance-foundation context and simulate or apply an agent batch."""

import argparse
import ipaddress
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.core.agent_tokens import DEFAULT_TOKEN_FILE, TOKEN_PATTERN


class FFError(Exception):
    pass


def api_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname
    if (
        not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise FFError("Provide a base URL without credentials, query or fragment")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        raise FFError("HTTPS is required outside loopback")
    return value.rstrip("/") + "/api/v1/"


def read_token(path: Path) -> str:
    fd = os.open(path.expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="ascii") as file:
        metadata = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise FFError("The token file must be a private regular file owned by the current user")
        raw = file.read(128)
        token = raw.rstrip("\r\n")
        if len(raw) >= 128 or not TOKEN_PATTERN.fullmatch(token):
            raise FFError("Invalid agent token file")
        return token


class FinanceClient:
    def __init__(self, client: httpx.Client, token: str) -> None:
        self.client = client
        self.token = token

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise FFError(f"Request failed ({type(exc).__name__})") from None
        try:
            result = response.json()
        except ValueError:
            raise FFError(f"HTTP {response.status_code}: expected JSON") from None
        if not response.is_success:
            detail = result.get("detail") if isinstance(result, dict) else None
            suffix = f" — {json.dumps(detail, ensure_ascii=False)}" if detail is not None else ""
            raise FFError(f"HTTP {response.status_code}{suffix}".replace(self.token, "[redacted]"))
        return result

    def list_all(self, path: str, **filters: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while True:
            result = self.request(
                "GET", path, params={**filters, "limit": 100, "offset": len(items)}
            )
            page = result["items"]
            items.extend(page)
            if not page or len(items) >= result["total"]:
                return items


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE)
    commands = parser.add_subparsers(dest="command", required=True)
    context = commands.add_parser("context")
    context.add_argument("--year", type=int)

    transactions = commands.add_parser("transactions")
    transactions.add_argument("--from", dest="date_from", required=True)
    transactions.add_argument("--to", dest="date_to", required=True)
    transactions.add_argument("--account-id", type=UUID)

    spend = commands.add_parser("spend")
    spend.add_argument("--year", type=int, required=True)

    apply = commands.add_parser("apply")
    apply.add_argument("file", type=Path)
    apply.add_argument("--commit", action="store_true")

    batch = commands.add_parser("batch")
    batch.add_argument("id", type=UUID)

    undo = commands.add_parser("undo")
    undo.add_argument("id", type=UUID)
    undo.add_argument("--commit", action="store_true")
    undo.add_argument("--force", action="store_true")
    return parser


def execute(api: FinanceClient, args: argparse.Namespace) -> Any:
    match args.command:
        case "context":
            if args.year is None:
                print("Presupuestos sin consultar. Indica --year para incluirlos.", file=sys.stderr)
            return {
                "accounts": api.list_all("accounts"),
                "categories": api.list_all("categories"),
                "rules": api.request("GET", "categorization-rules")["items"],
                "budgets": api.list_all("budgets", year=str(args.year))
                if args.year is not None
                else [],
            }
        case "transactions":
            filters = {"date_from": args.date_from, "date_to": args.date_to}
            if args.account_id:
                filters["account_id"] = str(args.account_id)
            return api.list_all("transactions", **filters)
        case "spend":
            return api.request("GET", "budgets/spend", params={"year": args.year})
        case "apply":
            payload = json.loads(args.file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise FFError("A batch file must contain one JSON object")
            budgets = payload.get("budgets", [])
            if isinstance(budgets, list):
                for budget in budgets:
                    if isinstance(budget, dict) and "year" not in budget:
                        continue
                    year = budget.get("year") if isinstance(budget, dict) else None
                    if type(year) is not int or not 2000 <= year <= 2100:
                        raise FFError("Each budget requires an integer year between 2000 and 2100")
            payload["dry_run"] = not args.commit
            return api.request("POST", "agent-batches", json=payload)
        case "batch":
            return api.request("GET", f"agent-batches/{args.id}")
        case "undo":
            batch = api.request("GET", f"agent-batches/{args.id}")
            for warning in batch["summary"]["warnings"]:
                print(
                    json.dumps(warning, ensure_ascii=False).replace(api.token, "[redacted]"),
                    file=sys.stderr,
                    flush=True,
                )
            return api.request(
                "POST",
                f"agent-batches/{args.id}/undo",
                json={"dry_run": not args.commit, "force": args.force},
            )


def main() -> int:
    args = make_parser().parse_args()
    try:
        base_url = api_url(args.base_url)
        token = read_token(args.token_file)
        with httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
            timeout=30,
        ) as client:
            result = execute(FinanceClient(client, token), args)
        print(json.dumps(result, indent=2, ensure_ascii=False).replace(token, "[redacted]"))
    except FFError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError, UnicodeError, KeyError, TypeError, httpx.InvalidURL) as exc:
        print(f"Could not run command ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
