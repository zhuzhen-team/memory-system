"""Shared pytest fixtures."""
from datetime import datetime
from pathlib import Path

import pytest

from memoryd.schema import Frontmatter, SessionMemory


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-slow",
        action="store_true",
        default=False,
        help="run tests marked @pytest.mark.slow (e.g. real ~1GB model downloads)",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip ``@pytest.mark.slow`` tests unless ``--run-slow`` is passed.

    Without this the onnx model-download test runs by default and fails
    offline/in CI (its docstring already says "Skipped by default").
    """
    if config.getoption("--run-slow"):
        return
    skip_slow = pytest.mark.skip(reason="slow test; pass --run-slow to run")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)


@pytest.fixture
def sample_session() -> SessionMemory:
    return SessionMemory(
        frontmatter=Frontmatter(
            title="周一项目讨论",
            slug="2026-05-09-monday-discussion",
            type="session",
            scope_hash="abc123def456",
            triggers=["项目", "logo", "wolin"],
            source="claude-code",
            created_at=datetime(2026, 5, 9, 9, 30),
        ),
        body="## 摘要\n讨论了 wolin 项目的 logo 方向，决定深蓝+银灰。\n",
    )


@pytest.fixture
def memory_root(tmp_path: Path) -> Path:
    """A temp directory acting as memoryd's data root."""
    root = tmp_path / "memoryd_data"
    root.mkdir()
    return root
