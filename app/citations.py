"""Deterministic citation verification against Crossref and OpenAlex.

Verdicts are deliberately conservative: "not_found" means "we couldn't find it in
two scholarly indexes", never "fabricated". Books, web pages and grey literature
are often missing from these indexes, and the UI says so.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import Any, Optional

import httpx
from rapidfuzz import fuzz

from .config import settings
from .schemas import CitationCheck, Reference

CROSSREF = "https://api.crossref.org/works"
OPENALEX = "https://api.openalex.org/works"

VERIFIED_SIM = 88.0
MISMATCH_SIM = 70.0

_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)


def normalize_doi(doi: str | None) -> Optional[str]:
    if not doi:
        return None
    m = _DOI_RE.search(doi)
    if not m:
        return None
    return m.group(0).rstrip(".,;)]").lower()


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower()).strip()


def title_similarity(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 0.0
    fa, fb = _fold(a), _fold(b)
    # token_set_ratio tolerates subtitles; ratio guards against tiny-title false matches.
    return float(min(fuzz.token_set_ratio(fa, fb), fuzz.ratio(fa, fb) + 25))


def abstract_from_inverted(idx: dict[str, list[int]] | None) -> Optional[str]:
    if not idx:
        return None
    positions: list[tuple[int, str]] = [(p, w) for w, ps in idx.items() for p in ps]
    positions.sort()
    text = " ".join(w for _, w in positions)
    return text[:3000] if text else None


class Candidate(dict):
    """title, year, doi, authors (full names, folded), abstract, source"""


def _from_openalex(w: dict[str, Any]) -> Candidate:
    authors = []
    for a in w.get("authorships") or []:
        name = ((a.get("author") or {}).get("display_name") or "").strip()
        if name:
            authors.append(_fold(name))
    return Candidate(
        title=w.get("display_name") or w.get("title"),
        year=w.get("publication_year"),
        doi=normalize_doi(w.get("doi")),
        authors=authors,
        abstract=abstract_from_inverted(w.get("abstract_inverted_index")),
        source="openalex",
    )


def _from_crossref(w: dict[str, Any]) -> Candidate:
    year = None
    for key in ("issued", "published-print", "published-online", "created"):
        parts = (w.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            year = int(parts[0][0])
            break
    titles = w.get("title") or []
    return Candidate(
        title=titles[0] if titles else None,
        year=year,
        doi=normalize_doi(w.get("DOI")),
        authors=[_fold(f"{a.get('given', '')} {a.get('family', '')}") for a in (w.get("author") or []) if a.get("family")],
        abstract=None,
        source="crossref",
    )


class CitationVerifier:
    def __init__(self, client: httpx.AsyncClient | None = None, concurrency: int = 6) -> None:
        ua = "Viva-Hackathon/0.1 (citation verification; educational)"
        if settings.contact_email:
            ua += f" mailto:{settings.contact_email}"
        self._own_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=settings.http_timeout, headers={"User-Agent": ua}, follow_redirects=True
        )
        self.sem = asyncio.Semaphore(concurrency)
        self._cache: dict[str, Any] = {}

    async def aclose(self) -> None:
        if self._own_client:
            await self.client.aclose()

    async def _get(self, url: str, params: dict | None = None) -> Optional[dict]:
        key = url + repr(sorted((params or {}).items()))
        if key in self._cache:
            return self._cache[key]
        async with self.sem:
            try:
                r = await self.client.get(url, params=params)
            except httpx.HTTPError:
                return None
        data = r.json() if r.status_code == 200 else None
        self._cache[key] = data
        return data

    async def _by_doi(self, doi: str) -> Optional[Candidate]:
        oa = await self._get(f"{OPENALEX}/doi:{doi}")
        if oa and oa.get("id"):
            return _from_openalex(oa)
        cr = await self._get(f"{CROSSREF}/{doi}")
        if cr and cr.get("message"):
            return _from_crossref(cr["message"])
        return None

    async def _search(self, ref: Reference) -> list[Candidate]:
        query = ref.title or ref.raw
        oa_task = self._get(OPENALEX, {"search": query[:300], "per_page": "5"})
        cr_task = self._get(
            CROSSREF,
            {"query.bibliographic": ref.raw[:400], "rows": "5", "select": "DOI,title,issued,author,container-title"},
        )
        oa, cr = await asyncio.gather(oa_task, cr_task)
        out: list[Candidate] = []
        for w in (oa or {}).get("results", []) or []:
            out.append(_from_openalex(w))
        for w in ((cr or {}).get("message") or {}).get("items", []) or []:
            out.append(_from_crossref(w))
        return out

    async def _abstract_for(self, cand: Candidate) -> Optional[str]:
        if cand.get("abstract"):
            return cand["abstract"]
        if cand.get("doi"):
            oa = await self._get(f"{OPENALEX}/doi:{cand['doi']}")
            if oa and oa.get("id"):
                return abstract_from_inverted(oa.get("abstract_inverted_index"))
        return None

    async def verify(self, ref: Reference) -> CitationCheck:
        doi = normalize_doi(ref.doi) or normalize_doi(ref.raw)
        notes: list[str] = []

        if doi:
            cand = await self._by_doi(doi)
            if cand is None:
                notes.append(f"DOI {doi} does not resolve in Crossref or OpenAlex.")
                if ref.title:
                    return await self._verify_by_search(ref, notes)
                return CitationCheck(reference=ref, status="not_found", notes=notes)
            sim = title_similarity(ref.title, cand["title"]) if ref.title else None
            status = "verified"
            if sim is not None and sim < MISMATCH_SIM:
                status = "metadata_mismatch"
                notes.append("The DOI points to a different work than the cited title.")
            status = self._check_details(ref, cand, status, notes)
            return self._result(ref, cand, status, sim, notes, await self._abstract_for(cand), via_doi=True)

        if not ref.title:
            return CitationCheck(
                reference=ref,
                status="unverifiable",
                notes=["No title or DOI to look up (web page, personal communication, or incomplete reference)."],
            )
        return await self._verify_by_search(ref, notes)

    async def _verify_by_search(self, ref: Reference, notes: list[str]) -> CitationCheck:
        cands = await self._search(ref)
        if not cands:
            notes.append("No results from Crossref or OpenAlex (the services may also be unreachable).")
            return CitationCheck(reference=ref, status="not_found", notes=notes)
        scored = sorted(((title_similarity(ref.title, c["title"]), c) for c in cands), key=lambda t: -t[0])
        sim, best = scored[0]
        if sim >= VERIFIED_SIM:
            status = self._check_details(ref, best, "verified", notes)
            return self._result(ref, best, status, sim, notes, await self._abstract_for(best))
        if sim >= MISMATCH_SIM:
            notes.append("Closest indexed work has a noticeably different title.")
            return self._result(ref, best, "metadata_mismatch", sim, notes, None)
        notes.append(
            "Not found in Crossref or OpenAlex. Books, reports and web pages are often not indexed, so check manually."
        )
        return CitationCheck(reference=ref, status="not_found", title_similarity=round(sim, 1), notes=notes)

    @staticmethod
    def _check_details(ref: Reference, cand: Candidate, status: str, notes: list[str]) -> str:
        if ref.year and cand.get("year") and abs(int(ref.year) - int(cand["year"])) > 1:
            notes.append(f"Cited year {ref.year} differs from indexed year {cand['year']}.")
            status = "metadata_mismatch"
        if ref.authors and cand.get("authors"):
            parts = _fold(ref.authors[0]).split()
            first = max(parts, key=len) if parts else ""
            if first and not any(first in a.split() for a in cand["authors"][:5]):
                notes.append(f"First author '{ref.authors[0]}' not among the indexed authors.")
                status = "metadata_mismatch"
        return status

    @staticmethod
    def _result(ref, cand, status, sim, notes, abstract, via_doi: bool = False) -> CitationCheck:
        return CitationCheck(
            reference=ref,
            status=status,
            matched_title=cand.get("title"),
            matched_year=cand.get("year"),
            matched_doi=cand.get("doi"),
            source="doi" if via_doi else cand.get("source"),
            title_similarity=round(sim, 1) if sim is not None else None,
            notes=notes,
            abstract=abstract,
        )

    async def verify_all(self, refs: list[Reference]) -> list[CitationCheck]:
        return list(await asyncio.gather(*(self.verify(r) for r in refs)))
