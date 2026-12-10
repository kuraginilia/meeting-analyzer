import httpx
import openai
import pytest

from app.ai import OpenAIClient, api_error
from app.errors import MeetingError


@pytest.mark.parametrize("exception,body,code", [
    (openai.AuthenticationError, {"code": "invalid_api_key"}, "api_auth"),
    (openai.RateLimitError, {"code": "insufficient_quota"}, "api_quota"),
    (openai.RateLimitError, {"code": "rate_limit_exceeded"}, "api_rate_limit"),
    (openai.InternalServerError, {}, "api_error"),
])
def test_api_errors_have_safe_messages(exception, body, code):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(400, request=request)
    mapped = api_error(exception("private server detail", response=response, body=body))
    assert mapped.code == code
    assert "private server detail" not in mapped.message


def test_timeout_mapping():
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    assert api_error(openai.APITimeoutError(request=request)).code == "api_timeout"


def test_missing_key_fails_before_client_created(settings):
    with pytest.raises(MeetingError) as error:
        OpenAIClient(settings)
    assert error.value.code == "missing_key"
