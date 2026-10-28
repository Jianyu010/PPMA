import httpx
import pytest

from ppma_contracts.manifest import ToolEffect
from ppma_feishu.api import FeishuAPI, ProviderError, RefusedError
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
