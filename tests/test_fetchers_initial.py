"""Tests for the four initial fetchers (fixtures parsed, HTTP faked)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobpilot.fetchers.getonboard import GetOnBoardSource
from jobpilot.fetchers.remoteok import RemoteOkSource
from jobpilot.fetchers.remotive import RemotiveSource
from jobpilot.fetchers.weworkremotely import WeWorkRemotelySource
from tests.httpx_fakes import FakeClient, FakeResponse, RaisingClient

FIXTURES = Path(__file__).parent / "fixtures"


def _load_json(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_getonboard_parses_fixture() -> None:
    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    jobs = list(GetOnBoardSource(client=client).fetch())
    assert len(jobs) == 3
    first = jobs[0]
    assert first.source == "getonboard"
    assert first.external_id == "senior-backend-engineer-java-spring-acme-latam-remote"
    assert first.company == "Acme LATAM"
    assert first.remote is True
    assert first.salary_text == "4000-6000 USD"


def test_getonboard_uses_url_from_links_not_attributes() -> None:
    """Regression: the real API puts the public URL under ``links``.

    Reading it from ``attributes`` yielded an empty URL, which normalize() rejects, so
    every real job was silently dropped as malformed.
    """
    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    jobs = list(GetOnBoardSource(client=client).fetch())
    assert jobs[0].url == (
        "https://www.getonbrd.com/jobs/senior-backend-engineer-java-spring-acme-latam-remote"
    )


def test_getonboard_rebuilds_url_from_slug_when_links_are_missing() -> None:
    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    third = list(GetOnBoardSource(client=client).fetch())[2]
    assert third.url == "https://www.getonbrd.com/jobs/devops-engineer-sin-links-bogota"


def test_getonboard_maps_remote_modality_country_and_language() -> None:
    from jobpilot.config import Language
    from jobpilot.models import Modality

    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    remote, hybrid, remote_local = list(GetOnBoardSource(client=client).fetch())

    assert remote.modality is Modality.remote
    assert remote.language is Language.en
    assert hybrid.modality is Modality.hybrid
    assert hybrid.remote is False
    assert hybrid.location == "Chile"
    # "lang_not_specified" is not a language: it must stay undeclared, not be guessed.
    assert hybrid.language is None
    # remote_local is remote (limited to the listed country, which is kept as location).
    assert remote_local.modality is Modality.remote
    assert remote_local.location == "Colombia"
    assert remote_local.language is Language.es


def test_getonboard_formats_one_sided_salary() -> None:
    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    hybrid = list(GetOnBoardSource(client=client).fetch())[1]
    assert hybrid.salary_text == "3000 USD"


def test_getonboard_request_carries_no_422_trigger() -> None:
    """Regression: /search/jobs 422s without a filter; use the category listing."""
    client = FakeClient(FakeResponse(json_data=_load_json("getonboard.json")))
    list(GetOnBoardSource(client=client).fetch())
    url, kwargs = client.calls[0]
    assert "/search/jobs" not in url
    assert url.endswith("/categories/programming/jobs")
    assert kwargs["params"]["expand[]"] == "company"


def test_remoteok_skips_legal_entry() -> None:
    client = FakeClient(FakeResponse(json_data=_load_json("remoteok.json")))
    jobs = list(RemoteOkSource(client=client).fetch())
    assert [j.external_id for j in jobs] == ["rok-1", "rok-2"]
    assert all(j.remote for j in jobs)


def test_remotive_parses_fixture() -> None:
    client = FakeClient(FakeResponse(json_data=_load_json("remotive.json")))
    jobs = list(RemotiveSource(client=client).fetch())
    assert [j.external_id for j in jobs] == ["101", "102"]
    assert jobs[0].company == "Globant Remote"
    assert jobs[0].salary_text == "$80k - $110k USD"


def test_weworkremotely_parses_rss_title_split() -> None:
    feed_text = (FIXTURES / "weworkremotely.rss").read_text(encoding="utf-8")
    jobs = list(WeWorkRemotelySource(feed_text=feed_text).fetch())
    assert len(jobs) == 2
    assert jobs[0].company == "Acme Corp"
    assert jobs[0].title == "Senior Backend Engineer"
    assert jobs[0].remote is True


@pytest.mark.parametrize(
    "source_cls",
    [GetOnBoardSource, RemoteOkSource, RemotiveSource],
)
def test_initial_fetchers_isolate_errors(source_cls: type) -> None:
    # A failing HTTP client must yield an empty list, never raise.
    source = source_cls(client=RaisingClient())
    assert list(source.fetch()) == []


def test_weworkremotely_isolates_errors() -> None:
    source = WeWorkRemotelySource(client=RaisingClient())
    assert list(source.fetch()) == []


def test_weworkremotely_location_is_region_not_category() -> None:
    feed = (Path(__file__).parent / "fixtures" / "weworkremotely.rss").read_text(encoding="utf-8")
    jobs = list(WeWorkRemotelySource()._parse(feed))
    assert [job.location for job in jobs[:2]] == ["USA Only", None]
