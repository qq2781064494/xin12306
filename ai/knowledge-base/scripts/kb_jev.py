"""Judge evidence through the BF16 model already served by local oMLX."""

from __future__ import annotations

import json
import math
import os
import socket
from http.client import HTTPException
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter

DEFAULT_MODEL = "Jev-Style-Qwen3.5-2B-Decision-MLX-bf16"
PROMPT_VERSION = "jev-evidence-v3"
HEADER = (
    "You are a decision function. Read the state, then answer the question "
    "by choosing exactly one option.\n\n"
)
EVIDENCE_QUESTION = (
    "Does the candidate passage contain information that helps answer the original "
    "question, including a required intermediate fact? Do not credit facts that "
    "appear only in the other evidence."
)


class JevScoringError(RuntimeError):
    """Keep a safe, structured failure reason for query-wide algorithm fallback."""

    def __init__(self, reason: str, message: str, *, details=None):
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


@dataclass(frozen=True)
class JevConfig:
    """Keep credentials out of repr, traces, reports and checked-in configuration."""

    base_url: str = "http://127.0.0.1:8000/v1"
    model: str = DEFAULT_MODEL
    api_key: str = field(default="", repr=False)
    timeout_seconds: float = 30.0
    query_timeout_seconds: float = 120.0
    max_prompt_chars: int = 16000

    def __post_init__(self):
        parsed = urllib.parse.urlsplit(self.base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("JEV_BASE_URL must be an HTTP URL without credentials, query or fragment")
        if not self.model.strip():
            raise ValueError("JEV_MODEL must not be empty")
        if (not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0
                or not math.isfinite(self.query_timeout_seconds) or self.query_timeout_seconds <= 0
                or self.max_prompt_chars < 1000):
            raise ValueError("Invalid JEV request, search or prompt budget")

    @property
    def endpoint(self) -> str:
        """Accept a host or a base ending in /v1 without appending /v1 twice."""
        base = self.base_url.rstrip("/")
        return base + ("" if base.endswith("/v1") else "/v1") + "/chat/completions"

    @classmethod
    def from_environment(cls):
        """Reuse local oMLX auth only for loopback; explicit JEV settings take priority."""
        base = os.environ.get("JEV_BASE_URL") or os.environ.get("EMBEDDING_BASE_URL") or cls.base_url
        if "JEV_API_KEY" in os.environ:
            key = os.environ["JEV_API_KEY"]
        elif os.environ.get("EMBEDDING_API_KEY"):
            key = os.environ["EMBEDDING_API_KEY"]
        else:
            key = ""
            if urllib.parse.urlsplit(base).hostname in {"localhost", "127.0.0.1", "::1"}:
                settings = Path.home() / ".omlx/settings.json"
                if settings.is_file():
                    try:
                        key = json.loads(settings.read_text(encoding="utf-8")).get("auth", {}).get("api_key", "")
                    except (OSError, ValueError, AttributeError):
                        # An unreadable optional local config must not hide explicit service errors.
                        key = ""
        return cls(
            base_url=base, model=os.environ.get("JEV_MODEL", DEFAULT_MODEL), api_key=key,
            timeout_seconds=float(os.environ.get("JEV_TIMEOUT_SECONDS", "30")),
            query_timeout_seconds=float(os.environ.get("JEV_QUERY_TIMEOUT_SECONDS", "120")),
            max_prompt_chars=int(os.environ.get("JEV_MAX_PROMPT_CHARS", "16000")),
        )


def option_probability(response: dict) -> tuple[float, dict]:
    """Normalize real A/B logprobs; never invent a missing option's probability."""
    try:
        entries = response["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
    except (KeyError, IndexError, TypeError) as error:
        raise JevScoringError("missing_option_logprobs", "oMLX did not return first-token option logprobs") from error
    if not isinstance(entries, list):
        raise JevScoringError("invalid_logprobs", "oMLX returned invalid option logprobs")
    values = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("token"), str):
            raise JevScoringError("invalid_logprobs", "oMLX returned an invalid token entry")
        letter = entry["token"].strip()
        if letter not in {"A", "B"}:
            continue
        value = entry.get("logprob")
        if type(value) not in {int, float} or not math.isfinite(value) or value > 0:
            raise JevScoringError("invalid_logprobs", "oMLX returned a non-finite or invalid option logprob")
        # Match the publisher's readout when whitespace variants of an option occur.
        values[letter] = max(values.get(letter, -math.inf), value)
    if values.keys() != {"A", "B"}:
        missing = ",".join(sorted({"A", "B"} - values.keys()))
        raise JevScoringError("missing_option_logprobs", f"oMLX omitted option logprobs: {missing}")
    largest = max(values.values())
    positive, negative = (math.exp(values[letter] - largest) for letter in ("A", "B"))
    return positive / (positive + negative), {"yes": values["A"], "no": values["B"]}


class JevEvidenceJudge:
    """Request one decision token per candidate and reuse oMLX's loaded model."""

    version = f"omlx-{PROMPT_VERSION}"

    def __init__(self, config: JevConfig | None = None):
        self.config = config or JevConfig.from_environment()
        local = urllib.parse.urlsplit(self.config.base_url).hostname in {"localhost", "127.0.0.1", "::1"}
        # Local inference should not pass through an unrelated system HTTP proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if local else urllib.request.build_opener()

    def _post(self, prompt: str, timeout: float) -> dict:
        """Call the model's pass-through chat template with the publisher's parameters."""
        payload = {
            "model": self.config.model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1, "temperature": 0, "logprobs": True, "top_logprobs": 20,
        }
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = "Bearer " + self.config.api_key
        request = urllib.request.Request(
            self.config.endpoint, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers,
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Service bodies may contain request data; expose a status code, not the body.
            raise JevScoringError("http_error", f"oMLX returned HTTP {error.code}") from error
        except (TimeoutError, socket.timeout) as error:
            raise JevScoringError("timeout", "oMLX scoring request timed out") from error
        except urllib.error.URLError as error:
            reason = "timeout" if isinstance(error.reason, (TimeoutError, socket.timeout)) else "service_unavailable"
            raise JevScoringError(reason, "oMLX scoring service could not complete the request") from error
        except (OSError, HTTPException) as error:
            raise JevScoringError("service_unavailable", "oMLX scoring connection was interrupted") from error
        except (ValueError, UnicodeError) as error:
            raise JevScoringError("invalid_response", "oMLX returned invalid JSON") from error

    def score(self, question: str, candidates: list[dict], records: dict,
              retained_ids: list[str], *, context=None, deadline=None) -> tuple[dict[str, float], dict]:
        """Keep the root question and prior evidence in every round's judgment."""
        started = perf_counter()
        probabilities, decisions = {}, []
        details = {
            "model": self.config.model, "prompt_version": PROMPT_VERSION, "backend": "omlx",
            "candidate_count": len(candidates), "decisions": decisions,
        }
        try:
            for hit in candidates:
                key = hit["id"]
                # Exclude the candidate itself when rescoring a cumulative evidence pool.
                retained = [
                    {"id": item, "title": records[item]["title"], "text": records[item]["text"]}
                    for item in retained_ids if item != key
                ]
                state = json.dumps({
                    "original_question": question, "user_context": context or {},
                    "retained_evidence": retained,
                }, ensure_ascii=False)
                criterion = json.dumps({
                    "question": EVIDENCE_QUESTION, "candidate_id": key,
                    "candidate_title": records[key]["title"], "candidate_passage": records[key]["text"],
                }, ensure_ascii=False)
                prompt = (
                    f"{HEADER}[State]\n{state}\n\n[Question]\n{criterion}"
                    "\n\n[Options]\nA. yes\nB. no\n\nAnswer:"
                )
                if len(prompt) > self.config.max_prompt_chars:
                    raise JevScoringError("context_budget", "Evidence exceeds the configured JEV prompt budget")
                remaining = deadline - perf_counter() if deadline is not None else self.config.timeout_seconds
                if remaining <= 0:
                    raise JevScoringError("query_timeout", "JEV search time budget was exhausted")
                response = self._post(prompt, min(remaining, self.config.timeout_seconds))
                probability, logits = option_probability(response)
                probabilities[key] = probability
                decisions.append({"id": key, "probability": round(probability, 8), "option_logprobs": logits})
        except JevScoringError as error:
            details["score_ms"] = round((perf_counter() - started) * 1000, 3)
            error.details = details
            raise
        details["score_ms"] = round((perf_counter() - started) * 1000, 3)
        return probabilities, details

    def close(self):
        """The search reader owns HTTP requests; oMLX owns the model lifecycle."""
