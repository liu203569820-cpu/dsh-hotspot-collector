from fastapi.testclient import TestClient

from test_hotspot_service import HOST, client


def test_problem_pages_and_empty_collection_are_available(tmp_path):
    api = client(tmp_path)
    assert api.get("/problems").status_code == 200
    assert api.get("/static/problems.js").status_code == 200
    assert api.get("/api/problems").json()["issues"] == []
    assert api.get("/api/problems/missing").status_code == 404
    assert api.get("/api/problems?window=8d").status_code == 422
    assert api.get("/api/problems/review/batch").json()["items"] == []


def test_problem_routes_enforce_same_origin_and_byte_limit(tmp_path):
    api: TestClient = client(tmp_path)
    data = {"request_id": "review-1", "action": "create", "title": "待查问题"}
    assert api.post("/api/problems/review/edit", json=data, headers={"Origin": "https://other.example"}).status_code == 403
    assert api.post("/api/problems/review/edit", json={**data, "title": "中" * 1500}).status_code == 413
    assert api.post("/api/problems/review/edit", json=data, headers={"Origin": HOST}).json()["ok"]
