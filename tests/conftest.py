import io
import json
import os
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

from scripts import utils  # noqa: E402


@pytest.fixture(scope="session")
def small_dataset():
    random.seed(0)
    return utils.generate_data(N1=5, N2=10, N3=20)


class FakeWorkspaceClient:
    """Just enough of WorkspaceClient for the agent: config.host and files.download."""

    def __init__(self, dataset):
        payload = json.dumps(dataset).encode()
        self.config = SimpleNamespace(host="https://example.cloud.databricks.com",
                                      authenticate=lambda: {"Authorization": "Bearer test"})
        self.files = SimpleNamespace(
            download=lambda path: SimpleNamespace(contents=io.BytesIO(payload)))
        self.downloads = 0


@pytest.fixture
def fake_client(small_dataset):
    return FakeWorkspaceClient(small_dataset)
