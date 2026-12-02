"""The simplify rewriter's output cap, driven against pydantic-ai's FunctionModel.

No network: a FunctionModel records the model settings it was sent and answers with
a chosen ``finish_reason``, so the cap and the truncation check run end to end.
"""

import asyncio

import pytest
from pydantic_ai.messages import FinishReason, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from text_mate_backend.agents.agent_types.quick_actions.plain_language_agent import (
    REWRITE_MIN_MAX_TOKENS,
    PlainLanguageAgent,
    RewriteTruncatedError,
    rewrite_max_tokens,
)
from text_mate_backend.models.simplify_models import RewriteRequest
from text_mate_backend.utils.configuration import Configuration


def fake_config() -> Configuration:
    return Configuration(
        llm_model="test-model",
        llm_url="http://localhost:8001/v1",
        llm_api_key="test",
        llm_timeout=1,
        llm_max_retries=0,
        azure_client_id="",
        azure_tenant_id="",
        azure_frontend_client_id="",
        hmac_secret="test",
    )


def answering(text: str, finish_reason: FinishReason, seen: list[dict[str, object]]) -> FunctionModel:
    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(dict(info.model_settings or {}))
        return ModelResponse(parts=[TextPart(text)], finish_reason=finish_reason)

    return FunctionModel(respond)


def rewrite(model: FunctionModel, text: str = "Ein langer Text.", temperature: float | None = 0.0) -> str:
    agent = PlainLanguageAgent(fake_config())
    with agent._agent.override(model=model):
        return asyncio.run(agent.rewrite(RewriteRequest(text=text, language="de"), temperature))


class TestRewriteMaxTokens:
    def test_short_input_gets_the_floor(self) -> None:
        assert rewrite_max_tokens("Kurz.") == REWRITE_MIN_MAX_TOKENS

    def test_long_input_scales_with_length(self) -> None:
        assert rewrite_max_tokens("x" * 9000) == 9000
        assert rewrite_max_tokens("x" * 9000) > rewrite_max_tokens("x" * 6000)


class TestRewriteOutputCap:
    def test_cap_is_sent_alongside_temperature(self) -> None:
        seen: list[dict[str, object]] = []
        rewrite(answering("Ein kurzer Text.", "stop", seen), text="x" * 6000, temperature=0.0)

        assert seen[0]["max_tokens"] == rewrite_max_tokens("x" * 6000)
        assert seen[0]["temperature"] == 0.0

    def test_no_temperature_still_sends_the_cap(self) -> None:
        seen: list[dict[str, object]] = []
        rewrite(answering("Ein kurzer Text.", "stop", seen), temperature=None)

        assert "temperature" not in seen[0]
        assert seen[0]["max_tokens"] == REWRITE_MIN_MAX_TOKENS

    def test_complete_output_is_returned_with_swiss_orthography(self) -> None:
        assert rewrite(answering("Die Straße ist kurz.", "stop", [])) == "Die Strasse ist kurz."

    def test_truncated_output_raises_instead_of_shipping_half_a_text(self) -> None:
        with pytest.raises(RewriteTruncatedError, match="output cap"):
            rewrite(answering("Bitte beachten Sie. Bitte beachten Sie. Bitte", "length", []))
