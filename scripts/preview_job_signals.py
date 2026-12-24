"""Preview job scanner scores on a single US page without running the scanner pipeline."""

import argparse

import httpx
from pydantic import ValidationError

from scripts.config import get_config
from scripts.models import JobPreviewPage, PreviewRequest
from scripts.scanners.job_scanner import JobPostingScanner


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("sample", "account"))
    parser.add_argument("title", help="Job title to search for")
    args = parser.parse_args(argv)
    if not args.title.strip():
        parser.error("Give a job title")

    url = "https://api.thejobsapi.com/v1/demo/jobs"
    headers = httpx.Headers()
    if args.mode == "account":
        key = (get_config().thejobsapi_key or "").strip()
        if not key:
            raise SystemExit("Account preview requires THEJOBSAPI_KEY")
        url = "https://api.thejobsapi.com/v1/jobs"
        headers = httpx.Headers({"Authorization": f"Bearer {key}"})

    request = PreviewRequest(
        title=args.title.strip(), country="US" if args.mode == "account" else None
    )

    try:
        response = httpx.get(
            url, params=request.model_dump(exclude_none=True), headers=headers, timeout=30
        )
    except httpx.HTTPError as exc:
        raise SystemExit(f"Could not reach {url} ({type(exc).__name__})") from None
    if response.status_code != 200:
        raise SystemExit(f"{url} returned HTTP {response.status_code}")
    try:
        page = JobPreviewPage.model_validate_json(response.content)
    except ValidationError:
        raise SystemExit(f"Invalid job preview from {url}") from None

    companies = page.companies()
    source = f"sample of {page.sample.size} US jobs" if page.sample else "US account"
    print(f"Preview from {source}: {len(companies)} companies on this page")
    for company in companies:
        count = len(company.titles)
        score = JobPostingScanner._score_company(count, list(company.titles))
        print(f"{company.name}: {count} ({score.name})")


if __name__ == "__main__":
    main()
