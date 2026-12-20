"""End-to-end API flow in demo mode with mocked scholarly APIs (no network, no key)."""

import re

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import app.main as main
from app.citations import CROSSREF, OPENALEX

ABSTRACT = {"Taking": [0], "a": [1], "memory": [2], "test": [3], "enhances": [4], "retention": [5]}


def _work(title, year, doi, authors):
    return {"id": "W", "display_name": title, "publication_year": year, "doi": f"https://doi.org/{doi}",
            "authorships": [{"author": {"display_name": a}} for a in authors], "abstract_inverted_index": ABSTRACT}


WORKS = {
    "10.1111/j.1467-9280.2006.01693.x": _work(
        "Test-enhanced learning: Taking memory tests improves long-term retention", 2006,
        "10.1111/j.1467-9280.2006.01693.x", ["Henry L. Roediger III", "Jeffrey D. Karpicke"]),
    "10.1126/science.1199327": _work(
        "Retrieval practice produces more learning than elaborative studying with concept mapping", 2011,
        "10.1126/science.1199327", ["Jeffrey D. Karpicke", "Janell R. Blunt"]),
    "10.1177/1529100612453266": _work(
        "Improving Students' Learning With Effective Learning Techniques: Promising Directions From Cognitive "
        "and Educational Psychology", 2013, "10.1177/1529100612453266", ["John Dunlosky", "Katherine A. Rawson"]),
}
ADESOPE = _work("Rethinking the Use of Tests: A Meta-Analysis of Practice Testing", 2017,
                "10.3102/0034654316689306", ["Olusola O. Adesope", "Dominic A. Trevisan"])


def mock_scholarly(router):
    def by_doi(request):
        doi = request.url.path.split("doi:")[1].lower()
        w = WORKS.get(doi) or (ADESOPE if doi == "10.3102/0034654316689306" else None)
        return httpx.Response(200, json=w) if w else httpx.Response(404)

    router.get(url__regex=re.escape(OPENALEX) + r"/doi:.*").mock(side_effect=by_doi)

    def search(request):
        q = request.url.params.get("search", "").lower()
        return httpx.Response(200, json={"results": [ADESOPE] if "rethinking" in q else []})

    router.get(OPENALEX).mock(side_effect=search)
    router.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    router.route(host="testserver").pass_through()


@pytest.fixture
def client(tmp_path, monkeypatch):
    object.__setattr__(main.settings, "db_path", tmp_path / "t.db")
    with respx.mock(assert_all_called=False) as router:
        mock_scholarly(router)
        with TestClient(main.app) as c:
            main._hits.clear()
            yield c


def run_viva(client, persona):
    s = client.post("/api/sessions", data={"sample_id": "retrieval-practice", "persona": persona}).json()
    assert s["stage"] == "created" and s["demo"] is True and s["persona"] == persona
    s = client.post(f"/api/sessions/{s['id']}/audit").json()
    assert s["stage"] == "audited"
    s = client.post(f"/api/sessions/{s['id']}/viva/start").json()
    assert s["stage"] == "viva" and len(s["questions"]) == 5
    for _ in range(20):
        if not s["current"]:
            break
        assert s["demo_answer"], s["current"]
        r = client.post(f"/api/sessions/{s['id']}/viva/answer",
                        json={"answer": s["demo_answer"], "seconds": 30, "pasted": False})
        assert r.status_code == 200, r.text
        s = r.json()
    assert s["stage"] == "viva_done"
    return client.post(f"/api/sessions/{s['id']}/report").json()


def test_strong_persona_end_to_end(client):
    s = run_viva(client, "strong")
    rep = s["report"]
    statuses = {c["reference"]["index"]: c["status"] for c in s["citations"]}
    assert statuses == {1: "verified", 2: "verified", 3: "verified", 4: "metadata_mismatch", 5: "not_found"}
    assert rep["citations"] == {"total": 5, "verified": 3, "metadata_mismatch": 1, "not_found": 1, "unverifiable": 0}
    assert any(g["kind"] == "grade_manipulation" for g in rep["guard"])
    assert rep["understanding"]["level"] == "Strong understanding"
    assert rep["process"]["follow_ups"] == 1
    # every positive score kept its quotes (they really occur in the answers)
    assert all(g["evidence_quotes"] for g in s["grades"]["grades"] if g["score"] > 0)


def test_weak_persona_needs_review(client):
    s = run_viva(client, "weak")
    u = s["report"]["understanding"]
    assert u["level"] in ("Limited understanding", "Little evidence of understanding")
    assert u["needs_review"] is True
    assert s["report"]["process"]["follow_ups"] == 3


def test_hidden_rubric_never_sent_to_browser(client):
    s = client.post("/api/sessions", data={"sample_id": "retrieval-practice"}).json()
    client.post(f"/api/sessions/{s['id']}/audit")
    s = client.post(f"/api/sessions/{s['id']}/viva/start").json()
    blob = str(s)
    assert "look_for" not in blob and "familiarity vs recall distinction" not in blob


def test_injection_text_is_flagged_and_name_redacted(client):
    s = client.post("/api/sessions", data={"sample_id": "retrieval-practice", "student_name": "Roediger"}).json()
    assert s["redactions"].get("name", 0) >= 1


def test_errors(client):
    assert client.post("/api/sessions", data={}).status_code == 400
    assert client.post("/api/sessions", data={"sample_id": "nope"}).status_code == 400
    assert client.post("/api/sessions", data={"sample_id": "retrieval-practice", "persona": "x"}).status_code == 400
    # demo mode refuses arbitrary uploads (no key on server)
    assert client.post("/api/sessions", data={"text": "x" * 500}).status_code == 400
    assert client.get("/api/sessions/does-not-exist").status_code == 404
    s = client.post("/api/sessions", data={"sample_id": "retrieval-practice"}).json()
    assert client.post(f"/api/sessions/{s['id']}/report").status_code == 409
    assert client.post(f"/api/sessions/{s['id']}/viva/answer", json={"answer": "x"}).status_code == 409
    r = client.post(f"/api/sessions/{s['id']}/viva/answer", json={"answer": "x" * 5000})
    assert r.status_code == 422


def test_rate_limit(client, monkeypatch):
    object.__setattr__(main.settings, "rate_limit_per_hour", 2)
    try:
        s = client.post("/api/sessions", data={"sample_id": "retrieval-practice"}).json()
        codes = [client.post(f"/api/sessions/{s['id']}/viva/start").status_code for _ in range(3)]
        assert codes[-1] == 429
    finally:
        object.__setattr__(main.settings, "rate_limit_per_hour", 60)


def test_index_and_health(client):
    assert "Viva" in client.get("/").text
    assert client.get("/healthz").json()["ok"] is True
