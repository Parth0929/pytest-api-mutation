"""All of these tests pass. Run `pytest example --api-mutation` to see what they miss."""

import pytest
from fastapi.testclient import TestClient

from shop_api import app


@pytest.fixture
def api():
    return TestClient(app)


def test_order(api):
    reply = api.get("/orders/1")
    assert reply.status_code == 200
    order = reply.json()
    assert order["id"] == 1
    assert order["status"] == "paid"
    assert "total" in order
    assert len(order["items"]) == 2


def test_order_list(api):
    # Looks like a test, but a loop over an empty list checks nothing.
    for order in api.get("/orders").json():
        assert order["status"] in ("paid", "open")


def test_health(api):
    reply = api.get("/health")
    assert reply is not None
