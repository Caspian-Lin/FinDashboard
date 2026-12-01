"""#520 退役内置 OpenCode 托管:无配置 / 无 Docker 的启动与服务演练。

* 升级演练:配置里完全没有 ``opencode_*`` 字段、机器上没有 Docker 时,
  ``finboard_api`` 仍能完成 lifespan 并服务研究端点;
* ``/api/opencode/*`` 网关已随 #520 删除(404)。
"""

from __future__ import annotations

import asyncio
import subprocess

import pytest
from httpx import ASGITransport, AsyncClient

from finboard_app.config import Settings
from finboard_shared.types import BrokerKind
from tests.integration.conftest import TEST_DB_URL

pytestmark = pytest.mark.integration


def _settings() -> Settings:
    # 测试以隔离配置运行,使用 mock broker。
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        broker=BrokerKind.MOCK,
        account_id="test-account-api-520",
        db_url=TEST_DB_URL,
        risk_allow_market_order=True,
        mcp_enabled=False,
    )


async def _assert_research_surface(client: AsyncClient) -> None:
    health = await client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["kernel_ready"] is True

    runs = await client.get("/api/research/runs?limit=1")
    assert runs.status_code == 200

    topics = await client.get("/api/research/topics?limit=1")
    assert topics.status_code == 200

    gateway = await client.get("/api/opencode/status")
    assert gateway.status_code == 404, "网关已随 #520 删除,不应再注册"


@pytest.mark.usefixtures("_api_engine")
async def test_api_starts_without_opencode_settings_or_docker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配置缺席 + 无法执行任何子进程(等价无 Docker)时 API 照常启动。"""

    async def _no_spawn(*args: object, **kwargs: object) -> None:
        raise AssertionError("API 启动/请求不得依赖 docker/opencode 子进程")

    def _no_sync_spawn(*args: object, **kwargs: object) -> None:
        raise AssertionError("API 启动/请求不得依赖 docker/opencode 子进程")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)
    monkeypatch.setattr(subprocess, "run", _no_sync_spawn)

    from finboard_api.app import create_app

    settings = _settings()
    assert not [name for name in dir(settings) if name.startswith("opencode_")]

    app = create_app(settings)
    assert not hasattr(app.state, "opencode_runtime")
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await _assert_research_surface(client)
