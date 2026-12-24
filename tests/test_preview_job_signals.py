from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from scripts.config import AppConfig
from scripts.preview_job_signals import main

PAGE = (Path(__file__).parent / "fixtures" / "job_preview.json").read_bytes()


def test_sample_uses_existing_scoring_without_a_key(capsys: pytest.CaptureFixture[str]) -> None:
    with patch(
        "scripts.preview_job_signals.httpx.get", return_value=httpx.Response(200, content=PAGE)
    ) as get:
        main(["sample", "Engineer"])
    get.assert_called_once_with(
        "https://api.thejobsapi.com/v1/demo/jobs",
        params={"title": "Engineer", "limit": 50},
        headers={},
        timeout=30,
    )
    text = capsys.readouterr().out
    assert "500 US jobs" in text
    assert "Example Co: 2 (MODERATE)" in text
    assert "Other Co: 1 (MODERATE)" in text


def test_missing_key_stops_before_request() -> None:
    with (
        patch(
            "scripts.preview_job_signals.get_config", return_value=AppConfig(thejobsapi_key=None)
        ),
        patch("scripts.preview_job_signals.httpx.get") as get,
    ):
        with pytest.raises(SystemExit, match="THEJOBSAPI_KEY"):
            main(["account", "engineer"])
        get.assert_not_called()


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_account_failure_is_safe(status: int) -> None:
    with (
        patch(
            "scripts.preview_job_signals.get_config",
            return_value=AppConfig(thejobsapi_key="test-key"),
        ),
        patch(
            "scripts.preview_job_signals.httpx.get",
            return_value=httpx.Response(status, text="private"),
        ) as get,
        pytest.raises(SystemExit, match=f"HTTP {status}") as exc,
    ):
        main(["account", "engineer"])
    get.assert_called_once_with(
        "https://api.thejobsapi.com/v1/jobs",
        params={"title": "engineer", "limit": 50, "country": "US"},
        headers={"Authorization": "Bearer test-key"},
        timeout=30,
    )
    assert "test-key" not in str(exc.value) and "private" not in str(exc.value)


def test_timeout() -> None:
    with (
        patch("scripts.preview_job_signals.httpx.get", side_effect=httpx.ReadTimeout("timeout")),
        pytest.raises(SystemExit, match="Could not reach"),
    ):
        main(["sample", "engineer"])


def test_malformed_response() -> None:
    with (
        patch("scripts.preview_job_signals.httpx.get", return_value=httpx.Response(200, json={})),
        pytest.raises(SystemExit, match="Invalid job preview"),
    ):
        main(["sample", "engineer"])


def test_counts_each_job_id_once_per_employer() -> None:
    from scripts.models import JobPreviewPage

    page = JobPreviewPage.model_validate_json(
        b'{"jobs":[{"id":4,"organization":" Acme ","title":"Analyst"},'
        b'{"id":5,"organization":"Other","title":"Planner"},'
        b'{"id":4,"organization":"Acme","title":"Analyst II"}]}'
    )
    assert [(c.name, c.titles) for c in page.companies()] == [
        ("Acme", ("Analyst",)),
        ("Other", ("Planner",)),
    ]
