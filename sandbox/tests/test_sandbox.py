import pytest
from fastapi.testclient import TestClient

from sandbox.app import app
from sandbox.executor import execute
from sandbox.policy import PolicyViolation, check

client = TestClient(app)


def test_computes_result_from_data() -> None:
    response = client.post(
        "/execute",
        json={
            "code": "import statistics\nresult = {'median': statistics.median(data['prices'])}",
            "data": {"prices": [5_000_000, 7_000_000, 6_000_000]},
        },
    )
    body = response.json()
    assert body["ok"] is True
    assert body["result"] == {"median": 6_000_000}


def test_print_is_captured() -> None:
    body = client.post("/execute", json={"code": "print('hi')\nresult = 1"}).json()
    assert body["stdout"] == "hi\n"
    assert body["result"] == 1


@pytest.mark.parametrize(
    "code",
    [
        "import os\nresult = os.listdir('/')",
        "import socket",
        "from subprocess import run",
        "result = open('/etc/passwd').read()",
        "result = ().__class__.__bases__[0].__subclasses__()",
        "result = eval('1+1')",
        "result = __import__('os')",
        "result = getattr(data, 'x')",
    ],
)
def test_dangerous_code_is_rejected(code: str) -> None:
    body = client.post("/execute", json={"code": code}).json()
    assert body["ok"] is False
    assert body["rejected"] is True


def test_runtime_error_is_reported() -> None:
    body = client.post("/execute", json={"code": "result = 1 / 0"}).json()
    assert body["ok"] is False
    assert "ZeroDivisionError" in body["error"]


def test_non_json_result_is_an_error() -> None:
    body = client.post("/execute", json={"code": "result = {1, 2}"}).json()
    assert body["ok"] is False
    assert "TypeError" in body["error"]


async def test_infinite_loop_is_killed() -> None:
    execution = await execute("while True:\n    pass", None, timeout_seconds=1)
    assert execution.ok is False
    assert execution.duration_ms < 5000


async def test_memory_bomb_is_stopped() -> None:
    execution = await execute("x = 'a' * (1024 ** 3)\nresult = len(x)", None, timeout_seconds=3)
    assert execution.ok is False
    assert "MemoryError" in (execution.error or "")


def test_policy_syntax_error() -> None:
    with pytest.raises(PolicyViolation, match="синтаксическая"):
        check("def (")


def test_allowed_module_import_works() -> None:
    body = client.post("/execute", json={"code": "import math\nresult = math.sqrt(16)"}).json()
    assert body["result"] == 4.0
