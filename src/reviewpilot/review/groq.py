import http.client
import json
import re
from contextlib import closing

from reviewpilot.review.provider import (
    GROQ_FREE_MODELS,
    GROQ_MODEL,
    ModelRequest,
    ModelResponse,
    ProviderError,
    Usage,
)

MAX_RESPONSE = 64 * 1024


class GroqFreeProvider:
    name = "groq"
    model = GROQ_MODEL
    hosted = True

    def __init__(self, api_key: str, *, verified_free_account: bool, model: str = GROQ_MODEL):
        if not verified_free_account:
            raise ProviderError("free_account_unverified")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", api_key):
            raise ProviderError("missing_or_invalid_api_key")
        if model not in GROQ_FREE_MODELS:
            raise ProviderError("model_not_allowlisted")
        self._key = api_key
        self.model = model

    def _request(self, method: str, path: str, payload: dict | None = None) -> tuple[dict, dict]:
        try:
            with closing(http.client.HTTPSConnection("api.groq.com", timeout=25)) as connection:
                connection.request(
                    method,
                    f"/openai/v1/{path}",
                    body=json.dumps(payload, ensure_ascii=True) if payload is not None else None,
                    headers={
                        "Authorization": f"Bearer {self._key}",
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                headers = {key.lower(): value for key, value in response.getheaders()}
                body = response.read(MAX_RESPONSE + 1)
                status = response.status
        except (OSError, http.client.HTTPException):
            raise ProviderError("transport_error") from None

        if len(body) > MAX_RESPONSE:
            raise ProviderError("oversized_response", headers)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            data = None
        error = data.get("error") if isinstance(data, dict) else None
        error_code = error.get("code") if isinstance(error, dict) else None
        if status == 402 or error_code in (
            "insufficient_quota",
            "quota_exceeded",
            "billing_hard_limit",
        ):
            raise ProviderError("quota_exhausted", headers)
        rate_headers = (
            "retry-after" in headers
            or headers.get("x-ratelimit-remaining-tokens") == "0"
            or headers.get("x-ratelimit-remaining-requests") == "0"
        )
        if status == 429 or (status == 403 and rate_headers):
            raise ProviderError("rate_limited", headers)
        if status >= 500:
            raise ProviderError("server_error", headers)
        if status in (401, 403):
            raise ProviderError("provider_access_denied", headers)
        if status != 200:
            raise ProviderError("provider_request_rejected", headers)
        if not isinstance(data, dict):
            raise ProviderError("invalid_response", headers)
        return data, headers

    def verify_model(self) -> None:
        data, _ = self._request("GET", "models")
        models = data.get("data")
        if not isinstance(models, list) or not any(
            isinstance(item, dict)
            and item.get("id") == self.model
            and item.get("active") is not False
            for item in models
        ):
            raise ProviderError("model_unavailable")

    def complete(self, request: ModelRequest) -> ModelResponse:
        if request.output_limit != 1000 or not 0 < request.input_reservation <= (
            3000 if request.stage == "review" else 2000
        ):
            raise ProviderError("stage_budget_exceeded")
        data, headers = self._request(
            "POST",
            "chat/completions",
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.user},
                ],
                "temperature": 0,
                "reasoning_effort": "low",
                "include_reasoning": False,
                "max_completion_tokens": request.output_limit,
                "service_tier": "on_demand",
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": request.stage,
                        "strict": True,
                        "schema": request.schema,
                    },
                },
            },
        )
        raw_usage = data.get("usage")
        if not isinstance(raw_usage, dict):
            raise ProviderError("missing_usage", headers)
        input_tokens = raw_usage.get("prompt_tokens")
        output_tokens = raw_usage.get("completion_tokens")
        if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens)):
            raise ProviderError("invalid_usage", headers)
        usage = Usage(input_tokens, output_tokens)
        try:
            (choice,) = data["choices"]
            content = choice["message"]["content"]
            finish = choice["finish_reason"]
        except (KeyError, TypeError, ValueError):
            raise ProviderError("invalid_response", headers, usage=usage) from None
        if finish != "stop" or not isinstance(content, str):
            raise ProviderError("incomplete_response", headers, usage=usage)
        return ModelResponse(content, usage, headers)
