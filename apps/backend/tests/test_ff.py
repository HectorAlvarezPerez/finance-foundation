import json
import os
import sys

import httpx
import pytest

from app.core.agent_tokens import generate_agent_token
from scripts import ff


def test_should_hide_the_token_when_the_api_echoes_it_in_an_error(tmp_path, monkeypatch, capsys):
    token = generate_agent_token()
    credential = tmp_path / "agent-token"
    credential.write_text(token + "\n")
    credential.chmod(0o600)
    batch = tmp_path / "batch.json"
    batch.write_text("{}")
    monkeypatch.setattr(
        sys,
        "argv",
        ["ff", "--token-file", str(credential), "apply", str(batch)],
    )

    def fail(request):
        assert request.headers["Authorization"] == f"Bearer {token}"
        assert request.content == b'{"dry_run":true}'
        return httpx.Response(422, json={"detail": f"Unexpected credential {token}"})

    client = httpx.Client
    monkeypatch.setattr(
        ff.httpx, "Client", lambda **kw: client(**kw, transport=httpx.MockTransport(fail))
    )
    assert ff.main() == 1
    output = capsys.readouterr()
    assert token not in output.out + output.err
    assert "HTTP 422" in output.err
    assert "[redacted]" in output.err


def test_should_refuse_to_read_the_token_when_the_file_is_shared(tmp_path):
    path = tmp_path / "agent-token"
    path.write_text(generate_agent_token())
    os.chmod(path, 0o640)
    with pytest.raises(ff.FFError, match="private regular file"):
        ff.read_token(path)


@pytest.mark.parametrize(
    "base_url", ["http://example.test", "http://127.0.0.1.example.test", "http://user@localhost"]
)
def test_should_reject_unsafe_urls_when_the_transport_is_not_allowed(base_url):
    with pytest.raises(ff.FFError):
        ff.api_url(base_url)


@pytest.mark.parametrize("flags", [[], ["--commit"]])
def test_apply_preserves_omitted_year_and_dry_run_default(tmp_path, flags):
    batch = tmp_path / "draft.json"
    payload = {"budgets": [{"amount": "5.00", "currency": "EUR"}]}
    batch.write_text(json.dumps(payload))
    args = ff.make_parser().parse_args(["apply", str(batch), *flags])

    def respond(request):
        assert json.loads(request.content) == {**payload, "dry_run": not flags}
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(respond)
    ) as client:
        assert ff.execute(ff.FinanceClient(client, "synthetic"), args) == {"ok": True}


@pytest.mark.parametrize("flags", [[], ["--commit"]])
def test_apply_rejects_null_budget_year_before_request(tmp_path, flags):
    batch = tmp_path / "draft.json"
    batch.write_text('{"budgets":[{"amount":"5.00","year":null}]}')
    args = ff.make_parser().parse_args(["apply", str(batch), *flags])
    with httpx.Client(
        base_url="https://example.org",
        transport=httpx.MockTransport(lambda request: pytest.fail("unexpected request")),
    ) as client:
        with pytest.raises(ff.FFError, match="year"):
            ff.execute(ff.FinanceClient(client, "synthetic"), args)


def test_context_only_reads_budgets_for_an_explicit_year(capsys):
    def respond(request):
        items = []
        if request.url.path == "/budgets":
            assert request.url.params["year"] == "2027"
            items = [{"year": 2027}]
        return httpx.Response(200, json={"items": items, "total": len(items)})

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(respond)
    ) as client:
        api = ff.FinanceClient(client, "synthetic")
        parser = ff.make_parser()
        assert ff.execute(api, parser.parse_args(["context"]))["budgets"] == []
        assert "--year" in capsys.readouterr().err
        assert ff.execute(api, parser.parse_args(["context", "--year", "2027"]))["budgets"] == [
            {"year": 2027}
        ]
        assert not capsys.readouterr().err


@pytest.mark.parametrize("flags", [[], ["--commit"]])
def test_undo_prints_batch_warnings_before_posting(capsys, flags):
    batch_id = "00000000-0000-4000-8000-000000000001"

    def respond(request):
        if request.method == "GET":
            assert request.url.path == f"/agent-batches/{batch_id}"
            return httpx.Response(200, json={"summary": {"warnings": ["Solo 2026 synthetic"]}})
        assert request.url.path == f"/agent-batches/{batch_id}/undo"
        output = capsys.readouterr()
        assert "Solo 2026 [redacted]" in output.err
        assert not output.out
        return httpx.Response(200, json={"removed_budgets": 1})

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(respond)
    ) as client:
        args = ff.make_parser().parse_args(["undo", batch_id, *flags])
        assert ff.execute(ff.FinanceClient(client, "synthetic"), args) == {"removed_budgets": 1}
