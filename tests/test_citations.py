"""Citation verifier against mocked Crossref/OpenAlex (no network)."""

import httpx
import pytest
import respx

from app.citations import (
    CROSSREF,
    OPENALEX,
    CitationVerifier,
    abstract_from_inverted,
    normalize_doi,
    title_similarity,
)
from app.schemas import Reference

TITLE = "Test-enhanced learning: Taking memory tests improves long-term retention"
DOI = "10.1111/j.1467-9280.2006.01693.x"


def oa_work(title=TITLE, year=2006, doi=DOI, authors=("Henry L. Roediger III", "Jeffrey D. Karpicke")):
    return {
        "id": "https://openalex.org/W1",
        "display_name": title,
        "publication_year": year,
        "doi": f"https://doi.org/{doi}" if doi else None,
        "authorships": [{"author": {"display_name": a}} for a in authors],
        "abstract_inverted_index": {"Testing": [0], "improves": [1], "retention": [2]},
    }


def ref(**kw):
    base = dict(index=1, raw=f"Roediger & Karpicke (2006). {TITLE}.", title=TITLE, authors=["Roediger", "Karpicke"],
                year=2006)
    base.update(kw)
    return Reference(**base)


@pytest.fixture
async def verifier():
    v = CitationVerifier(client=httpx.AsyncClient())
    yield v
    await v.client.aclose()


def test_helpers():
    assert normalize_doi("https://doi.org/10.1126/SCIENCE.1199327.") == "10.1126/science.1199327"
    assert normalize_doi("no doi here") is None
    assert abstract_from_inverted({"b": [1], "a": [0]}) == "a b"
    assert abstract_from_inverted(None) is None
    assert title_similarity(TITLE, TITLE.upper()) == 100
    assert title_similarity("Memory", "Memory and learning in classrooms") < 88  # short titles don't over-match
    assert title_similarity(None, TITLE) == 0


@respx.mock
async def test_doi_verified_with_suffix_author(verifier):
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(200, json=oa_work()))
    c = await verifier.verify(ref(doi=DOI))
    assert c.status == "verified" and c.source == "doi" and c.abstract == "Testing improves retention"


@respx.mock
async def test_doi_points_to_different_work(verifier):
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(
        return_value=httpx.Response(200, json=oa_work(title="Photosynthesis in alpine grasses")))
    c = await verifier.verify(ref(doi=DOI))
    assert c.status == "metadata_mismatch"
    assert any("different work" in n for n in c.notes)


@respx.mock
async def test_doi_unresolvable_falls_back_to_search(verifier):
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(404))
    respx.get(f"{CROSSREF}/{DOI}").mock(return_value=httpx.Response(404))
    respx.get(OPENALEX).mock(return_value=httpx.Response(200, json={"results": [oa_work(doi=None)]}))
    respx.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    c = await verifier.verify(ref(doi=DOI))
    assert c.status == "verified"
    assert any("does not resolve" in n for n in c.notes)


@respx.mock
async def test_crossref_doi_fallback(verifier):
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(404))
    respx.get(f"{CROSSREF}/{DOI}").mock(return_value=httpx.Response(200, json={"message": {
        "title": [TITLE], "DOI": DOI, "issued": {"date-parts": [[2006, 3]]},
        "author": [{"given": "Henry L.", "family": "Roediger"}, {"given": "Jeffrey D.", "family": "Karpicke"}]}}))
    c = await verifier.verify(ref(doi=DOI))
    assert c.status == "verified" and c.matched_year == 2006


@respx.mock
async def test_wrong_year_is_mismatch(verifier):
    respx.get(OPENALEX).mock(return_value=httpx.Response(200, json={"results": [oa_work(year=2017)]}))
    respx.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(200, json=oa_work(year=2017)))
    c = await verifier.verify(ref(year=2012))
    assert c.status == "metadata_mismatch" and any("2012" in n for n in c.notes)


@respx.mock
async def test_off_by_one_year_tolerated(verifier):
    respx.get(OPENALEX).mock(return_value=httpx.Response(200, json={"results": [oa_work(year=2007)]}))
    respx.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(200, json=oa_work(year=2007)))
    assert (await verifier.verify(ref())).status == "verified"


@respx.mock
async def test_wrong_first_author_is_mismatch(verifier):
    respx.get(OPENALEX).mock(return_value=httpx.Response(200, json={"results": [oa_work()]}))
    respx.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(200, json=oa_work()))
    c = await verifier.verify(ref(authors=["Smith"]))
    assert c.status == "metadata_mismatch"


@respx.mock
async def test_fabricated_reference_not_found(verifier):
    respx.get(OPENALEX).mock(return_value=httpx.Response(200, json={"results": [
        oa_work(title="Anxiety and working memory in adolescents", doi="10.1/x")]}))
    respx.get(CROSSREF).mock(return_value=httpx.Response(200, json={"message": {"items": []}}))
    c = await verifier.verify(ref(title="Retrieval practice eliminates exam anxiety in secondary school students"))
    assert c.status == "not_found" and "manually" in c.notes[-1]


@respx.mock
async def test_network_failure_is_not_found_not_crash(verifier):
    respx.get(OPENALEX).mock(side_effect=httpx.ConnectError("down"))
    respx.get(CROSSREF).mock(side_effect=httpx.ConnectError("down"))
    c = await verifier.verify(ref())
    assert c.status == "not_found" and "unreachable" in c.notes[0]


async def test_no_title_no_doi_unverifiable(verifier):
    c = await verifier.verify(Reference(index=1, raw="BBC News website, accessed 2024."))
    assert c.status == "unverifiable"


@respx.mock
async def test_verify_all_preserves_order_and_caches(verifier):
    route = respx.get(f"{OPENALEX}/doi:{DOI}").mock(return_value=httpx.Response(200, json=oa_work()))
    refs = [ref(index=i, doi=DOI) for i in range(1, 4)]
    out = await verifier.verify_all(refs)
    assert [c.reference.index for c in out] == [1, 2, 3]
    assert route.call_count <= 3
