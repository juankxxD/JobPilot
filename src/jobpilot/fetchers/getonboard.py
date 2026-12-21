"""GetOnBoard job source (public JSON API).

https://www.getonbrd.com/api — returns remote-friendly tech jobs, mostly LATAM.
HTTP is injectable so tests parse a saved fixture without any network call.

The ``/search/jobs`` endpoint rejects a request that carries none of its filters
(``query``, ``companies``, ``featured``, ``remote``, ``country_code``, ``board_host``)
with a 422, so this source reads the ``programming`` category listing instead, which
needs no filter. Only the newest page is fetched: the pipeline runs every couple of
hours and deduplicates, so older pages add requests without adding new jobs.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from jobpilot.config import Language
from jobpilot.fetchers.base import HttpClient, JobSource, normalize, register
from jobpilot.logging import get_logger
from jobpilot.models import Modality, RawJob

log = get_logger(__name__)

SOURCE = "getonboard"
API_URL = "https://www.getonbrd.com/api/v0/categories/programming/jobs"
JOB_URL_PREFIX = "https://www.getonbrd.com/jobs/"

# GetOnBoard declares modality with its own vocabulary; map it to our enum.
# The API's ``remote_modality`` is one of fully_remote, remote_local (remote, but only
# for people in the listed country), hybrid and no_remote. The ``modality`` attribute is
# a JSON:API relationship object, not a label, so it is never read.
_MODALITY_MAP = {
    "fully_remote": Modality.remote,
    "remote_local": Modality.remote,
    "remote": Modality.remote,
    "hybrid": Modality.hybrid,
    "no_remote": Modality.onsite,
    "on_site": Modality.onsite,
    "onsite": Modality.onsite,
}
_LANGUAGE_MAP = {"es": Language.es, "en": Language.en}


class GetOnBoardSource(JobSource):
    name = SOURCE

    def __init__(self, *, client: HttpClient | None = None, enabled: bool = True) -> None:
        super().__init__(enabled=enabled)
        self._client = client

    def fetch(self) -> Iterable[RawJob]:
        try:
            payload = self._get()
        except Exception as exc:  # noqa: BLE001 - isolate source failures
            log.error("fetch_failed", source=SOURCE, error=str(exc))
            return []
        return list(self._parse(payload))

    def _get(self) -> dict[str, Any]:
        import httpx

        client = self._client or httpx.Client(timeout=30)
        try:
            resp = client.get(API_URL, params={"per_page": 50, "expand[]": "company"})
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            return data
        finally:
            if self._client is None:
                client.close()

    def _parse(self, payload: dict[str, Any]) -> Iterable[RawJob]:
        for item in payload.get("data", []):
            try:
                yield self._parse_item(item)
            except (ValueError, KeyError, TypeError) as exc:
                log.warning("skip_malformed_item", source=SOURCE, error=str(exc))

    def _parse_item(self, item: dict[str, Any]) -> RawJob:
        attrs: dict[str, Any] = item.get("attributes", {})
        external_id = str(item.get("id", ""))
        company = attrs.get("company", {})
        company_name = company.get("data", {}).get("attributes", {}).get("name")
        if not company_name:
            company_name = attrs.get("company_name")

        raw_modality = attrs.get("remote_modality")
        modality = (
            _MODALITY_MAP.get(raw_modality.lower()) if isinstance(raw_modality, str) else None
        )
        if modality is None and bool(attrs.get("remote")):
            modality = Modality.remote
        remote = modality == Modality.remote

        countries = [c for c in (attrs.get("countries") or []) if isinstance(c, str)]
        location = ", ".join(countries) or attrs.get("country") or attrs.get("city")

        lang = attrs.get("lang")
        language = _LANGUAGE_MAP.get(lang) if isinstance(lang, str) else None

        # The public URL lives in the JSON:API ``links`` object; fall back to the
        # attributes and finally to the canonical /jobs/<slug> URL built from the id.
        links = item.get("links") or {}
        url = (
            links.get("public_url")
            or attrs.get("public_url")
            or attrs.get("url")
            or (f"{JOB_URL_PREFIX}{external_id}" if external_id else "")
        )

        return normalize(
            source=SOURCE,
            external_id=external_id,
            url=url,
            apply_url=attrs.get("apply_url"),
            title=attrs.get("title") or "",
            company=company_name or "",
            location=location,
            remote=remote,
            modality=modality,
            language=language,
            salary_text=_salary_text(attrs),
            description=attrs.get("description") or "",
        )


def _salary_text(attrs: dict[str, Any]) -> str | None:
    """Return GetOnBoard's monthly USD salary as text, handling a one-sided range."""
    low, high = attrs.get("min_salary"), attrs.get("max_salary")
    if low and high:
        return f"{low}-{high} USD"
    if low or high:
        return f"{low or high} USD"
    return None


register(SOURCE, GetOnBoardSource)
