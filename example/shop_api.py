"""A tiny shop API with invented data, so that the example runs without the internet."""

from fastapi import FastAPI, HTTPException

app = FastAPI()
ORDERS = {
    1: {"id": 1, "status": "paid", "total": 42.5, "currency": "USD",
        "customer": {"name": "Ana Diaz", "email": "ana@shop.example"},
        "items": [{"sku": "MUG-1", "quantity": 2, "price": 12.0},
                  {"sku": "TEE-3", "quantity": 1, "price": 18.5}]},
}


@app.get("/orders/{number}")
def order(number: int) -> dict:
    if number not in ORDERS:
        raise HTTPException(404, "no such order")
    return ORDERS[number]


@app.get("/orders")
def orders() -> list[dict]:
    return [{"id": o["id"], "status": o["status"]} for o in ORDERS.values()]


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "database": "ok"}
