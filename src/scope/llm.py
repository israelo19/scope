"""Claude API calls, token accounting and cost estimates."""

from contextlib import contextmanager
from dataclasses import dataclass, field

import anthropic

from .errors import ScopeError


@dataclass(frozen=True)
class Model:
    """USD per million tokens. `long_*` rates apply once a prompt passes 100K tokens."""

    input: float
    output: float
    long_input: float = 0.0
    long_output: float = 0.0
    adaptive: bool = True  # accepts adaptive thinking and an effort level
    fallback: bool = False  # supports server-side fallback after a safety refusal
    max_output: int = 128_000


# List prices as of 2026-12. Unlisted models still work; their cost shows as unknown.
MODELS = {
    "claude-fable-5-2": Model(8, 40, fallback=True),
    "claude-fable-5-1": Model(10, 50, fallback=True),
    "claude-opus-5-6": Model(4, 20, fallback=True),
    "claude-opus-5-5": Model(4, 20, fallback=True),
    "claude-opus-5": Model(5, 25, fallback=True),
    "claude-opus-4-8": Model(5, 25),
    "claude-sonnet-5-6": Model(2, 10, fallback=True),
    "claude-sonnet-5-5": Model(2, 10, fallback=True),
    "claude-sonnet-5": Model(2, 10),
    "claude-haiku-5-5": Model(0.10, 0.50, 0.50, 2.50),
    "claude-haiku-4-5": Model(1, 5, adaptive=False, max_output=64_000),
}
LONG_PROMPT = 100_000

# Every request streams, so a healthy connection is never quiet for long: the API sends
# keepalives while a model thinks. The SDK default would sit on a dead one for 10 minutes.
SILENCE_LIMIT = 90.0


@dataclass
class Call:
    step: str
    model: str
    input_tokens: int
    output_tokens: int
    cost: float | None  # None when the model's price is unknown


@dataclass
class Usage:
    calls: list[Call] = field(default_factory=list)

    def add(self, step: str, message) -> None:
        u = message.usage
        written, read = u.cache_creation_input_tokens or 0, u.cache_read_input_tokens or 0
        prompt = u.input_tokens + written + read
        cost = None
        if model := MODELS.get(message.model):
            is_long = model.long_input and prompt > LONG_PROMPT
            rate_in = model.long_input if is_long else model.input
            rate_out = model.long_output if is_long else model.output
            # 5-minute cache writes cost 1.25x and reads about 0.1x the input rate.
            billed_in = u.input_tokens + 1.25 * written + 0.1 * read
            cost = (billed_in * rate_in + u.output_tokens * rate_out) / 1_000_000
        self.calls.append(Call(step, message.model, prompt, u.output_tokens, cost))

    @property
    def cost(self) -> float | None:
        costs = [c.cost for c in self.calls]
        return None if None in costs else sum(costs)


class Claude:
    """The two request shapes scope needs: a schema-bound answer and a streamed one."""

    def __init__(self):
        # No explicit key: resolves ANTHROPIC_API_KEY, then an `ant auth login` profile.
        self._client = anthropic.Anthropic(timeout=anthropic.Timeout(SILENCE_LIMIT, connect=10.0))
        self.usage = Usage()

    def ask_json(self, step: str, model: str, system: str, prompt: str, schema: dict) -> str:
        """One structured request. Returns JSON text; the caller still validates it."""
        # High effort finds the same files as medium but adds far fewer unneeded ones.
        params = self._params(model, system, [{"role": "user", "content": prompt}], "high")
        params["max_tokens"] = 16_000  # the answer is short; the rest is room for thinking
        params.setdefault("output_config", {})["format"] = {"type": "json_schema", "schema": schema}
        return _text(self._send(step, self._client.messages, params))

    def write(self, step: str, model: str, system: str, messages: list[dict], on_text) -> object:
        """One long-form request. Returns the full message, so a follow-up can append it."""
        params = self._params(model, system, messages, "high")
        info = MODELS.get(model)
        api = self._client.messages
        if info and info.fallback:
            # Benign security fixes can trip a safety classifier; let the API retry elsewhere.
            api = self._client.beta.messages
            params |= {"fallbacks": "default", "betas": ["server-side-fallback-2026-07-01"]}
        message = self._send(step, api, params, on_text)
        _text(message)  # raises on a refusal or a cut-off answer
        return message

    def _send(self, step: str, api, params: dict, on_text=None):
        with _friendly_errors(), api.stream(**params) as stream:
            for text in stream.text_stream:
                if on_text:
                    on_text(text)
            message = stream.get_final_message()
        self.usage.add(step, message)
        return message

    def _params(self, model: str, system: str, messages: list[dict], effort: str) -> dict:
        info = MODELS.get(model, Model(0, 0))
        params = {
            "model": model,
            "max_tokens": info.max_output,
            "system": system,
            "messages": messages,
        }
        if info.adaptive:
            params |= {"thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
        return params


def _text(message) -> str:
    """The answer, but only if it is complete. Half an answer could be half a fix."""
    match message.stop_reason:
        case "end_turn":
            return "".join(block.text for block in message.content if block.type == "text")
        case "refusal":
            problem = "declined this task. Try another --model."
        case "max_tokens" | "model_context_window_exceeded":
            problem = "ran out of room. Try a smaller --budget or task."
        case None:  # the SDK raises nothing when a stream is cut off
            problem = "was cut off mid-answer by a dropped connection. Try again."
        case other:
            problem = f"did not return a usable answer ({other}). Try again."
    raise ScopeError(f"{message.model} {problem}")


@contextmanager
def _friendly_errors():
    try:
        yield
    except (anthropic.AuthenticationError, TypeError) as e:
        # The SDK raises a bare TypeError when it finds no credentials at all.
        if isinstance(e, TypeError) and "authentication" not in str(e):
            raise
        raise ScopeError(
            "No working Claude credentials. Run `ant auth login` or set ANTHROPIC_API_KEY."
        ) from e
    except anthropic.NotFoundError as e:
        raise ScopeError(f"Unknown model: {e.message}") from e
    except anthropic.RateLimitError as e:
        raise ScopeError("Rate limited by the API, even after retries. Try again shortly.") from e
    except anthropic.APIStatusError as e:
        raise ScopeError(f"API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ScopeError("Could not reach the Claude API. Check your connection.") from e
