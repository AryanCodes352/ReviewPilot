from collections import deque
from dataclasses import dataclass, field
from typing import Literal, Protocol

Stage = Literal["review", "critique"]
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_FREE_MODELS = frozenset({GROQ_MODEL, "openai/gpt-oss-20b"})


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class ModelRequest:
    stage: Stage
    system: str
    user: str
    schema: dict
    input_reservation: int
    output_limit: int


@dataclass(frozen=True)
class ModelResponse:
    output: str
    usage: Usage
    headers: dict[str, str] = field(default_factory=dict)


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        headers: dict[str, str] | None = None,
        *,
        usage: Usage | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.headers = headers or {}
        self.usage = usage


class Provider(Protocol):
    name: str
    model: str
    hosted: bool

    def complete(self, request: ModelRequest) -> ModelResponse: ...


class FakeProvider:
    name = "fake"
    model = "scripted"
    hosted = False

    def __init__(self, *responses: ModelResponse | ProviderError):
        self.responses = deque(responses)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("Unexpected fake provider call")
        result = self.responses.popleft()
        if isinstance(result, ProviderError):
            raise result
        return result
