"""End-to-end scoring over es/en fixtures via the scripted fake LLM."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from jobpilot.config import AppConfig, Language, LanguageConfig, Settings
from jobpilot.llm.client import LlmUnavailableError
from jobpilot.llm.schemas import ConfirmedLanguage, ConfirmLanguage
from jobpilot.models import (
    Job,
    JobAnalysis,
    JobScore,
    JobStatus,
    MetRequirement,
    RawJob,
    Recommendation,
    ScoreDimensions,
)
from jobpilot.pipeline.run import score_new_jobs
from jobpilot.profile.model import ProfileModel
from tests.fakes import FakeJobRepository, ScriptedFakeLlmClient

Fixture = Callable[[str], Any]


def _persist_raw(repo: FakeJobRepository, raw: dict[str, Any]) -> Job:
    return repo.upsert_job(RawJob.model_validate(raw))


def test_score_new_jobs_es_and_en(example_profile: ProfileModel, load_fixture: Fixture) -> None:
    repo = FakeJobRepository()
    job_es = _persist_raw(repo, load_fixture("jobs_es.json"))
    job_en = _persist_raw(repo, load_fixture("jobs_en.json"))

    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_es.json")),
            JobScore.model_validate(load_fixture("llm_score_es.json")),
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
        ]
    )
    settings = Settings(min_score=70)

    summary = score_new_jobs([job_es, job_en], repo, example_profile, llm, AppConfig(), settings)

    assert summary.scored == 2
    assert summary.below_threshold == 0
    assert summary.errors == 0

    stored_es = repo.get_job(job_es.id)  # type: ignore[arg-type]
    stored_en = repo.get_job(job_en.id)  # type: ignore[arg-type]
    assert stored_es is not None and stored_en is not None
    assert stored_es.status is JobStatus.scored
    # Source language is null in both fixtures, so es/en here can only come from
    # lingua detection in the pipeline (clear text clears the threshold, no LLM).
    assert stored_es.language is not None and stored_es.language.value == "es"
    assert stored_en.language is not None and stored_en.language.value == "en"
    assert stored_es.score == 82
    assert stored_en.score == 88


def test_analysis_contact_email_is_persisted_on_job(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    """A contact email the source omitted but the analysis extracts reaches the job.

    Real collectors leave ``contact_email`` unset; the LLM analysis returns the
    address found in the description. Scoring must copy it onto the persisted job so
    the post-approval send flow routes the offer through email (R5.3/R11.1) instead
    of manual mode.
    """
    repo = FakeJobRepository()
    raw = {
        "source": "remoteok",
        "external_id": "rok-no-email-001",
        "url": "https://remoteok.com/remote-jobs/backend-no-email-001",
        "title": "Senior Backend Engineer (Java / Spring Boot)",
        "company": "Globex Remote",
        "remote": True,
        "language": "en",
        # No contact_email: the source never provides one.
        "description": "We are hiring a senior backend engineer. Email jobs@globexremote.example.",
    }
    job = _persist_raw(repo, raw)
    assert job.contact_email is None  # source left it unset

    # The analysis fixture carries contact_email = jobs@globexremote.example.
    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
        ]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, AppConfig(), Settings(min_score=70))
    assert summary.scored == 1
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None
    assert stored.contact_email == "jobs@globexremote.example"


def test_source_contact_email_wins_over_analysis(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    """A source-provided contact email is never overwritten by the analysed one."""
    repo = FakeJobRepository()
    raw = {
        "source": "remoteok",
        "external_id": "rok-source-email-001",
        "url": "https://remoteok.com/remote-jobs/backend-source-email-001",
        "title": "Senior Backend Engineer (Java / Spring Boot)",
        "company": "Globex Remote",
        "remote": True,
        "language": "en",
        "contact_email": "careers@globexremote.example",
        "description": "Apply via jobs@globexremote.example.",
    }
    job = _persist_raw(repo, raw)
    assert job.contact_email == "careers@globexremote.example"

    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
        ]
    )

    score_new_jobs([job], repo, example_profile, llm, AppConfig(), Settings(min_score=70))
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None
    # Source address kept; the analysed one did not override it.
    assert stored.contact_email == "careers@globexremote.example"


def test_low_confidence_offer_invokes_language_confirmation(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    """A low-confidence offer triggers the LLM confirm_language step in the pipeline."""
    repo = FakeJobRepository()
    # A terse offer gives lingua only weak signal (best guess below the 0.80
    # threshold), so the pipeline must fall back to the LLM confirmation prompt.
    raw = {
        "source": "remoteok",
        "external_id": "rok-lowconf-001",
        "url": "https://remoteok.com/remote-jobs/backend-lowconf-001",
        "title": "Backend developer Java Python",
        "company": "Terse Co",
        "remote": True,
        "language": None,
        "description": "",
    }
    job = _persist_raw(repo, raw)

    config = AppConfig(language=LanguageConfig(min_confidence=0.80))
    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
            ConfirmLanguage(language=ConfirmedLanguage.en, confidence=1.0),
        ]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, config, Settings(min_score=70))
    assert summary.scored == 1
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None
    assert stored.language is Language.en
    # analyse + score + confirm_language were all consumed.
    assert len(llm.prompts) == 3
    assert any("identifying the natural language" in p for p in llm.prompts)


def test_below_threshold_is_flagged(example_profile: ProfileModel, load_fixture: Fixture) -> None:
    repo = FakeJobRepository()
    job = _persist_raw(repo, load_fixture("jobs_en.json"))

    low_score = JobScore(
        # Every dimension at 40 -> computed aggregate 40 under default weights.
        dimensions=ScoreDimensions(
            required_stack=40,
            seniority_and_years=40,
            modality_and_timezone=40,
            language=40,
            salary_and_conditions=40,
            other=40,
        ),
        reasons=["weak stack match"],
        met_requirements=[],
        missing_requirements=["Java depth"],
        recommendation=Recommendation.discard,
    )
    llm = ScriptedFakeLlmClient(
        [JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")), low_score]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, AppConfig(), Settings(min_score=70))
    # A below-threshold job keeps its analysis/score but does not become 'scored':
    # it is moved to filtered_out so it never continues to a proposal (R8.6/R10.7).
    assert summary.scored == 0
    assert summary.below_threshold == 1
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None and stored.status is JobStatus.filtered_out
    assert stored.score == 40


def test_unrecoverable_llm_failure_marks_error(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    repo = FakeJobRepository()
    job = _persist_raw(repo, load_fixture("jobs_en.json"))

    analysis = JobAnalysis.model_validate(load_fixture("llm_analysis_en.json"))
    bad = JobScore(
        score=80,
        dimensions=ScoreDimensions(
            required_stack=0,
            seniority_and_years=0,
            modality_and_timezone=0,
            language=0,
            salary_and_conditions=0,
            other=0,
        ),
        met_requirements=[MetRequirement(requirement="Java", achievement_id="ach_unknown")],
        recommendation=Recommendation.apply,
    )
    llm = ScriptedFakeLlmClient(
        [analysis.model_copy(), bad.model_copy(), analysis.model_copy(), bad.model_copy()]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, AppConfig())
    assert summary.errors == 1
    assert summary.scored == 0
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None and stored.status is JobStatus.error


def test_non_new_jobs_are_skipped(example_profile: ProfileModel, load_fixture: Fixture) -> None:
    repo = FakeJobRepository()
    job = _persist_raw(repo, load_fixture("jobs_en.json"))
    repo.set_status(job.id, JobStatus.scored)  # type: ignore[arg-type]
    already = repo.get_job(job.id)  # type: ignore[arg-type]
    assert already is not None

    llm = ScriptedFakeLlmClient()  # no responses queued; must not be called
    summary = score_new_jobs([already], repo, example_profile, llm, AppConfig())
    assert summary.scored == 0
    assert summary.analyzed == 0
    assert llm.prompts == []


def test_low_confidence_unsupported_offer_stays_unresolved(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    """A terse offer in an unsupported language must not be forced into es/en.

    lingua gives only a weak (sub-threshold) signal for the short text, so the
    confirmation LLM is consulted; it answers ``other`` (unsupported), which maps to
    ``None`` so the job reaches the Telegram choice flow instead of persisting es/en.
    """
    repo = FakeJobRepository()
    raw = {
        "source": "remoteok",
        "external_id": "rok-de-001",
        "url": "https://remoteok.com/remote-jobs/softwareentwickler-de-001",
        "title": "Softwareentwickler Java",
        "company": "Terse GmbH",
        "remote": True,
        "language": None,
        "description": "",
    }
    job = _persist_raw(repo, raw)

    config = AppConfig(language=LanguageConfig(min_confidence=0.80))
    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
            ConfirmLanguage(language=ConfirmedLanguage.other, confidence=0.95),
        ]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, config, Settings(min_score=70))
    assert summary.scored == 1
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None
    # Unsupported -> unresolved: language stays None for the Telegram choice flow.
    assert stored.language is None
    assert any("identifying the natural language" in p for p in llm.prompts)


def test_unresolved_detection_clears_source_declared_language(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    """A None detection result is persisted as unresolved even if the source declared one.

    The source said 'es', but the detector cannot resolve the terse text (LLM answers
    'other'); the pipeline must persist None, not restore the source-declared language,
    so the Telegram guard still fires.
    """
    repo = FakeJobRepository()
    raw = {
        "source": "remoteok",
        "external_id": "rok-conflict-001",
        "url": "https://remoteok.com/remote-jobs/conflict-001",
        "title": "Softwareentwickler Java",
        "company": "Conflict Co",
        "remote": True,
        "language": "es",  # source declared Spanish
        "description": "",
    }
    job = _persist_raw(repo, raw)
    assert job.language is Language.es  # source-declared language persisted on collect

    config = AppConfig(language=LanguageConfig(min_confidence=0.80))
    llm = ScriptedFakeLlmClient(
        [
            JobAnalysis.model_validate(load_fixture("llm_analysis_en.json")),
            JobScore.model_validate(load_fixture("llm_score_en.json")),
            ConfirmLanguage(language=ConfirmedLanguage.other, confidence=0.95),
        ]
    )

    summary = score_new_jobs([job], repo, example_profile, llm, config, Settings(min_score=70))
    assert summary.scored == 1
    stored = repo.get_job(job.id)  # type: ignore[arg-type]
    assert stored is not None
    # The unresolved detection clears the source-declared 'es'; no silent commit.
    assert stored.language is None


def test_unavailable_llm_keeps_jobs_new(
    example_profile: ProfileModel, load_fixture: Fixture
) -> None:
    class _Unavailable:
        calls = 0

        def complete_json(self, prompt, schema, *, max_retries=1):  # type: ignore[no-untyped-def]
            self.calls += 1
            raise LlmUnavailableError("quota")

    repo = FakeJobRepository()
    jobs = [_persist_raw(repo, load_fixture(f"jobs_{lang}.json")) for lang in ("en", "es")]
    llm = _Unavailable()

    summary = score_new_jobs(jobs, repo, example_profile, llm, AppConfig())

    assert summary.errors == 0
    assert llm.calls == 1  # the batch stops instead of burning the quota
    for job in jobs:
        stored = repo.get_job(job.id)  # type: ignore[arg-type]
        assert stored is not None and stored.status is JobStatus.new
