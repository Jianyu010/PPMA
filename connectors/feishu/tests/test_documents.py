import httpx
import pytest

from ppma_contracts.manifest import ToolEffect
from ppma_feishu.api import FeishuAPI, ProviderError, RateLimited, RefusedError
from ppma_feishu.credentials import Credentials
from ppma_feishu.manifest import manifest


@pytest.mark.anyio
async def test_document_read_and_refusals() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-test", "expire": 7200}
            )
        assert request.url.path.endswith("/docx/v1/documents/ABC123/raw_content")
        return httpx.Response(200, json={"code": 0, "data": {"content": "x" * 20001}})

    api = FeishuAPI(Credentials("id", "secret"), transport=httpx.MockTransport(reply))
    try:
        result = await api.read_document("https://example.feishu.cn/docx/ABC123?from=share")
        assert result["source_url"] == "https://example.feishu.cn/docx/ABC123"
        assert result["truncated"] is True
        assert result["text"] == "x" * 20000
        for url in (
            "https://evilfeishu.cn/docx/ABC",
            "https://example.feishu.cn/wiki/ABC",
            "http://example.feishu.cn/docx/ABC",
            "https://example.larksuite.com/docx/ABC",
        ):
            with pytest.raises(RefusedError):
                await api.read_document(url)
    finally:
        await api.aclose()


@pytest.mark.anyio
async def test_denied_and_oversize() -> None:
    state = {"oversize": False}

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-test", "expire": 7200}
            )
        if state["oversize"]:
            return httpx.Response(200, content=b"x" * 1000001)
        return httpx.Response(200, json={"code": 91403, "msg": "secret"})

    api = FeishuAPI(Credentials("id", "secret"), transport=httpx.MockTransport(reply))
    try:
        with pytest.raises(ProviderError, match="application access"):
            await api.read_document("https://example.feishu.cn/docx/ABC")
        state["oversize"] = True
        with pytest.raises(ProviderError, match="size limit"):
            await api.read_document("https://example.feishu.cn/docx/ABC")
    finally:
        await api.aclose()


def test_read_tool_is_read_only() -> None:
    tool = manifest().tool("feishu.read_document")
    assert tool is not None
    assert tool.effect == ToolEffect.NONE


@pytest.mark.anyio
async def test_document_read_recovers_from_an_invalidated_token() -> None:
    """A token code on the document route forces one fresh token, as every other route does."""
    minted = 0
    reads = 0

    def reply(request: httpx.Request) -> httpx.Response:
        nonlocal minted, reads
        if request.url.path.endswith("/tenant_access_token/internal"):
            minted += 1
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": f"t-{minted}", "expire": 7200}
            )
        reads += 1
        if reads == 1:
            return httpx.Response(200, json={"code": 99991661, "msg": "token invalid"})
        assert request.headers["Authorization"] == "Bearer t-2"
        return httpx.Response(200, json={"code": 0, "data": {"content": "body"}})

    api = FeishuAPI(Credentials("id", "secret"), transport=httpx.MockTransport(reply))
    try:
        result = await api.read_document("https://example.feishu.cn/docx/ABC")
        assert result["text"] == "body"
        assert (minted, reads) == (2, 2)
    finally:
        await api.aclose()


@pytest.mark.anyio
async def test_document_read_reports_a_frequency_limit_as_rate_limited() -> None:
    """A provider frequency code is backed off, not reported as a sharing problem."""

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-test", "expire": 7200}
            )
        return httpx.Response(
            200, json={"code": 99991400, "msg": "too many requests"}, headers={"Retry-After": "7"}
        )

    api = FeishuAPI(Credentials("id", "secret"), transport=httpx.MockTransport(reply))
    try:
        with pytest.raises(RateLimited) as raised:
            await api.read_document("https://example.feishu.cn/docx/ABC")
        assert raised.value.retry_after == 7.0
    finally:
        await api.aclose()
