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
