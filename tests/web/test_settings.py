"""The Settings page and its secrets."""

import json

import pytest
import requests

from app.shared.core import store
from fakes import signed_in


def test_settings_page_saves_and_keeps_an_empty_secret(client, db):
    token = signed_in(client)
    form = {"csrf": token, "openai_api_key": "sk-1", "max_retries": "3", "openai_model": "gpt-4o-mini"}
    client.post("/settings", data=form)
    client.post("/settings", data=dict(form, openai_api_key=""))

    assert store.get_setting(db, "openai_api_key") == "sk-1"
    assert store.get_setting(db, "max_retries", int) == 3


def test_saved_secret_shows_its_last_characters_never_the_value(client, db):
    token = signed_in(client)
    client.post("/settings", data={"csrf": token, "openai_api_key": "sk-secret-value-wxyz"})

    page = client.get("/settings").get_data(as_text=True)
    assert "Saved, ends in <code>wxyz</code>" in page
    assert "sk-secret-value" not in page


CHECK_URL = "/settings/test-openai"


@pytest.fixture
def check(client, db, monkeypatch):
    token = signed_in(client)
    store.set_setting(db, "openai_api_key", "sk-private-test")
    store.set_setting(db, "openai_model", "saved-model")
    calls = []

    def run(status, body=None, *, html=False):
        def post(url, **kwargs):
            calls.append(url)
            assert calls == ["https://api.openai.com/v1/chat/completions"]
            assert kwargs["headers"]["Authorization"] == "Bearer sk-private-test"
            assert kwargs["allow_redirects"] is False and 0 < kwargs["timeout"] <= 15
            payload = kwargs["json"]
            assert payload["model"] == "saved-model"
            assert payload["messages"] == [{"role": "user", "content": "Reply OK."}]
            assert 0 < payload["max_completion_tokens"] <= 8
            if isinstance(status, Exception):
                raise status
            response = requests.Response()
            response.status_code = status
            response._content = json.dumps(body).encode() if body is not None else b"bad gateway"
            return response

        monkeypatch.setattr(requests, "post", post)
        response = client.post(CHECK_URL, data={"csrf": token, "openai_model": "unsaved"},
                               headers={"Accept": "text/html" if html else "application/json"},
                               follow_redirects=True)
        assert response.status_code == 200
        assert b"sk-private-test" not in response.data
        assert store.get_setting(db, "openai_model") == "saved-model"
        return response.get_data(as_text=True) if html else response.get_json()

    return run


def test_button_checks_saved_credentials_without_saving_changes(client, check):
    page = client.get("/settings").get_data(as_text=True)
    assert "Test OpenAI" in page and CHECK_URL in page
    result = check(200, {"choices": [{"message": {"content": "OK"}}]})
    assert result["status"] == "ok" and "accepted" in result["message"]


@pytest.mark.parametrize("code,kind,expected", [
    ("credit_balance_exhausted", "insufficient_quota", "No prepaid credits remaining"),
    ("organization_spend_limit_exceeded", "insufficient_quota", "organization spending limit"),
    ("project_spend_limit_exceeded", "insufficient_quota", "project spending limit"),
    ("api_key_spend_limit_exceeded", "insufficient_quota", "API key spending limit"),
    ("organization_usage_limit_exceeded", "insufficient_quota", "organization usage limit"),
    ("insufficient_quota", "insufficient_quota", "quota"),
    ("rate_limit_exceeded", "tokens", "rate limit"),
    ("slow_down", "rate_limit_error", "rate limit"),
    (None, None, "could not confirm"),
])
def test_credit_exhaustion_is_distinct_from_other_limits(check, code, kind, expected):
    result = check(429, {"error": {"code": code, "type": kind, "message": "sk-private-test"}})
    assert result["status"] != "ok" and expected in result["message"]
    assert ("No prepaid credits" in result["message"]) == (code == "credit_balance_exhausted")


@pytest.mark.parametrize("status,expected", [
    (401, "API key"), (403, "access"), (404, "model"), (503, "unavailable"),
    (requests.Timeout("sk-private-test"), "timed out"),
    (requests.ConnectionError("sk-private-test"), "reach OpenAI"),
    (200, "unexpected"),
])
def test_unconfirmed_credit_status_is_never_reported_as_success(check, status, expected):
    result = check(status)
    assert result["status"] != "ok" and expected in result["message"]


def test_check_also_works_without_javascript(check):
    page = check(429, {"error": {"code": "credit_balance_exhausted"}}, html=True)
    assert "No prepaid credits remaining" in page


def test_check_requires_sign_in_csrf_and_saved_settings(client, db, monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **kw: pytest.fail("unexpected API call"))
    token = signed_in(client)
    assert client.get(CHECK_URL).status_code == 405
    assert client.post(CHECK_URL, data={"csrf": "wrong"}).status_code == 302
    for key, model, missing in [(None, "model", "API key"), ("sk-key", "", "model")]:
        store.set_setting(db, "openai_api_key", key)
        store.set_setting(db, "openai_model", model)
        result = client.post(CHECK_URL, data={"csrf": token}, headers={"Accept": "application/json"}).get_json()
        assert result["status"] != "ok" and missing in result["message"]
    with client.session_transaction() as session:
        session.pop("signed_in")
    assert "/login" in client.post(CHECK_URL, data={"csrf": token}).location
