"""One small, manual check of the same OpenAI endpoint used for extraction."""

import requests

from app.shared.documents.ai import URL


LIMITS = {
    "organization_spend_limit_exceeded": "organization spending limit",
    "project_spend_limit_exceeded": "project spending limit",
    "api_key_spend_limit_exceeded": "API key spending limit",
    "organization_usage_limit_exceeded": "organization usage limit",
}


def check_openai(key, model):
    """Return a display status and safe message. Provider errors can contain parts of the key."""
    if not key:
        return "warn", "Save an OpenAI API key before testing."
    if not model:
        return "warn", "Save an OpenAI model before testing."
    if not key.isascii() or any(c.isspace() for c in key):
        return "bad", "Check the saved API key for invalid characters."

    # No worker retries, files, custom prompts or Odoo activity for a manual check.
    payload = {"model": model, "messages": [{"role": "user", "content": "Reply OK."}],
               "max_completion_tokens": 8}
    try:
        response = requests.post(URL, headers={"Authorization": f"Bearer {key}"}, json=payload,
                                 timeout=12, allow_redirects=False)
    except requests.Timeout:
        return "warn", "The OpenAI test timed out. Try again later."
    except requests.RequestException:
        return "warn", "Could not reach OpenAI. Check the connection and try again."

    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    status = response.status_code
    if status == 200:
        choices = body.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict) \
                and isinstance(choices[0].get("message"), dict):
            return "ok", "OpenAI accepted the test. The saved key and model can make requests now."
        return "warn", "OpenAI returned an unexpected response. Credit status is unknown."
    if status == 429:
        error = body.get("error")
        error = error if isinstance(error, dict) else {}
        # The specific code distinguishes an empty balance from other insufficient_quota errors.
        code = str(error.get("code") or error.get("type"))
        if code == "credit_balance_exhausted":
            return "bad", "No prepaid credits remaining. Add credits in OpenAI Billing for this organization."
        if code in LIMITS:
            return "bad", f"OpenAI blocked the request. Check the {LIMITS[code]}."
        if code == "insufficient_quota" or error.get("type") == "insufficient_quota":
            return "bad", "Insufficient OpenAI quota. Check the credit balance and spending limits."
        if code in ("rate_limit_exceeded", "slow_down", "rate_limit_error"):
            return "warn", "Temporary OpenAI rate limit. Wait and test again."
        return "warn", "OpenAI declined the request (429). We could not confirm the credit balance."
    if status == 401:
        return "bad", "OpenAI rejected authentication. Check the saved API key and project."
    if status == 403:
        return "bad", "OpenAI denied access. Check the key’s permissions and project."
    if status in (400, 404):
        return "bad", "OpenAI rejected the test. Check the model name and access to Chat Completions."
    if status >= 500:
        return "warn", "OpenAI is temporarily unavailable. Try again later."
    return "warn", f"OpenAI returned HTTP {status}. Credit status is unknown."
