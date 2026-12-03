"""Noisy-OR P(in buying window) per group, with an explainable contribution trace."""

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from scripts.hospitality.config import HospitalityConfig, SignalPrior
from scripts.hospitality.models import (
    Contribution,
    Group,
    LicenseRecord,
    ScoredAccount,
    Signal,
    StackObservation,
    Venue,
    WindowEstimate,
)
from scripts.hospitality.resolve.normalize import borough_of_zip, normalize_name
from scripts.hospitality.stack.fingerprints import EVENTS, RESERVATION

_SECONDS_PER_DAY = 86400.0


class ScoreInputs(BaseModel):
    """Frozen bundle of `score_group`'s arguments, so replays use identical inputs."""

    model_config = ConfigDict(frozen=True)

    group: Group
    signals: tuple[Signal, ...]
    estimates: dict[str, WindowEstimate]
    venues: tuple[Venue, ...]
    observations: tuple[StackObservation, ...]
    cfg: HospitalityConfig
    now: datetime
    is_customer: bool
    disqualified_reason: str | None

    def kwargs(self) -> dict[str, Any]:
        """Shallow field dict (keeps nested models), ready for `score_group(**...)`."""
        return {name: getattr(self, name) for name in type(self).model_fields}


def noisy_or(ps: Sequence[float]) -> float:
    """P(at least one independent cause fires); 0.0 for no causes."""
    return 1.0 - math.prod(1.0 - p for p in ps)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def signal_time(signal: Signal) -> datetime:
    """When the signal's fact happened: `occurred_at` (a job post's posting date) when known,
    else when we observed it. Re-observing an old fact must not make it fresh (M7)."""
    return signal.occurred_at or signal.observed_at


def window_weight(
    signal: Signal,
    prior: SignalPrior,
    estimate: WindowEstimate | None,
    now: datetime,
    cfg: HospitalityConfig,
) -> float:
    """Weight in [0, 1]: 1 inside the opening window, decaying outside it or with signal age
    (age from `signal_time`)."""
    if prior.family == "opening" and estimate is not None:
        rel = (now.date() - estimate.estimated_open).days  # negative = before opening
        if -cfg.window_pre_days <= rel <= cfg.window_post_days:
            return 1.0
        outside = -cfg.window_pre_days - rel if rel < 0 else rel - cfg.window_post_days
        return 0.5 ** (outside / cfg.window_outside_half_life_days)
    if prior.half_life_days is None:
        return 1.0  # state signal, valid while last observed
    age_days = max(0.0, (_aware(now) - _aware(signal_time(signal))).total_seconds())
    return 0.5 ** (age_days / _SECONDS_PER_DAY / prior.half_life_days)


def _latest_by_venue(observations: Sequence[StackObservation]) -> dict[str, StackObservation]:
    out: dict[str, StackObservation] = {}
    for o in sorted(observations, key=lambda o: o.observed_at):
        out[o.venue_id] = o
    return out


def fit_score(
    group: Group,
    venues: Sequence[Venue],
    observations: Sequence[StackObservation],
    cfg: HospitalityConfig,
    signals: Sequence[Signal] = (),
) -> float:
    """Sum of configured fit weights for the criteria the group satisfies (0..1).

    `signals` are the group's own signals; a `fine_dining_service` one (a sommelier, captain or
    service-manager posting at a member venue's employer) satisfies that criterion.
    """
    members = [v for v in venues if v.group_id == group.group_id]
    latest = _latest_by_venue(observations)
    platforms = {p for v in members if (o := latest.get(v.venue_id)) for p in o.platforms}
    checks = {
        "multi_venue": len(members) >= 2 or len(group.venue_ids) >= 2,
        "reservation_platform": bool(RESERVATION & platforms),
        "events_program": bool(EVENTS & platforms),
        "accolade": _has_accolade(group, members, cfg.accolades),
        "full_service_class": any(v.license_description == "Restaurant" for v in members),
        "fine_dining_service": any(s.signal_type == "fine_dining_service" for s in signals),
    }
    return min(1.0, sum(w for k, w in cfg.fit_weights.items() if checks.get(k, False)))


_ACCOLADE_BOROUGH = re.compile(
    r"^(?P<name>.*?)\s*\((?P<borough>Manhattan|Brooklyn|Queens|Bronx|Staten Island)\)$",
    re.IGNORECASE,
)


def _accolade_key(name: str) -> str:
    """Accent-folded normalized name ("Shmoné" and "SHMONE" agree)."""
    folded = unicodedata.normalize("NFKD", name)
    return normalize_name("".join(c for c in folded if not unicodedata.combining(c)))


def _has_accolade(group: Group, members: Sequence[Venue], accolades: Sequence[str]) -> bool:
    """A listed group id, or a member venue (or the group) with exactly a listed name.

    Exact after normalization, never fuzzy: short restaurant names have namesakes one letter
    apart ("Sushi Sho" vs "SUSHI SHOP"). An entry may name its borough, "Name (Manhattan)",
    and then only a venue whose ZIP is in that borough matches.
    """
    if group.group_id in accolades:
        return True
    for entry in accolades:
        m = _ACCOLADE_BOROUGH.match(entry)
        name, borough = (m["name"], m["borough"].lower()) if m else (entry, None)
        key = _accolade_key(name)
        if not key:
            continue
        for v in members:
            if _accolade_key(v.name) == key and (
                borough is None or borough_of_zip(v.zip_code) == borough
            ):
                return True
        if borough is None and _accolade_key(group.name) == key:
            return True
    return False


def _opening_dedupe(
    rows: Sequence[tuple[Signal, SignalPrior, float, float]], cfg: HospitalityConfig
) -> tuple[set[str], dict[str, str]]:
    """Which signals count toward p_window, and why the rest were zeroed.

    Opening evidence (pending / issued / not-yet-inspected) is one fact per venue: only the
    strongest counts. Then only the strongest `max_opening_venues_per_group` venues count.
    People-family signals (hires, staffing changes) are capped too: only the strongest
    `max_people_signals_per_group` count per group. Press-derived types in
    `one_per_venue_signals` count once per venue however many articles report them. Every other
    signal counts independently.
    """
    evidence = set(cfg.opening_evidence_signals)
    counted = {sig.signal_id for sig, *_ in rows if sig.signal_type not in evidence}
    notes: dict[str, str] = {}
    by_venue: dict[str, list[tuple[Signal, float]]] = {}
    for sig, _prior, _weight, raw in rows:
        if sig.signal_type in evidence:
            by_venue.setdefault(sig.entity_id, []).append((sig, raw))
    best: dict[str, tuple[Signal, float]] = {}
    for venue_id, items in by_venue.items():
        ordered = sorted(items, key=lambda x: (-x[1], x[0].signal_id))
        best[venue_id] = ordered[0]
        for sig, _ in ordered[1:]:
            notes[sig.signal_id] = (
                f"folded into strongest opening signal {ordered[0][0].signal_id} for this venue"
            )
    ranked = sorted(best.items(), key=lambda kv: (-kv[1][1], kv[0]))
    for rank, (venue_id, (sig, _raw)) in enumerate(ranked):
        if rank < cfg.max_opening_venues_per_group:
            counted.add(sig.signal_id)
        else:
            notes[sig.signal_id] = (
                f"beyond venue cap: only the strongest {cfg.max_opening_venues_per_group} "
                f"venues' opening terms count (venue {venue_id})"
            )
    once = set(cfg.one_per_venue_signals)
    by_kind: dict[tuple[str, str], list[tuple[Signal, float]]] = {}
    for sig, _prior, _weight, raw in rows:
        if sig.signal_type in once:
            by_kind.setdefault((sig.entity_id, sig.signal_type), []).append((sig, raw))
    for items in by_kind.values():
        ordered = sorted(items, key=lambda x: (-x[1], x[0].signal_id))
        for sig, _ in ordered[1:]:
            counted.discard(sig.signal_id)
            notes[sig.signal_id] = (
                f"another {sig.signal_type} for the same venue already counts "
                f"({ordered[0][0].signal_id})"
            )
    cap = cfg.max_people_signals_per_group
    people = sorted(
        ((sig, raw) for sig, prior, _w, raw in rows if prior.family == "people"),
        key=lambda x: (-x[1], x[0].signal_id),
    )
    for sig, _raw in people[cap:]:
        counted.discard(sig.signal_id)
        notes[sig.signal_id] = f"capped: only the strongest {cap} people signals count per group"
    return counted, notes


def operator_names(
    group: Group, venues: Sequence[Venue], licenses_by_id: Mapping[str, LicenseRecord]
) -> list[str]:
    """Group, venue and licensee (legal / DBA) names to screen for contract operators."""
    names = [group.name]
    for venue in venues:
        names.append(venue.name)
        for lic_id in venue.license_ids:
            if (lic := licenses_by_id.get(lic_id)) is not None:
                names.extend((lic.legal_name, lic.dba))
    return [n for n in names if n]


def contract_operator_reason(names: Iterable[str], cfg: HospitalityConfig) -> str | None:
    """`cfg.disqualify_reason` if any name matches a contract-operator pattern, else None.

    Names are normalized (lowercase, punctuation and corp suffixes dropped) before matching.
    """
    patterns = [re.compile(p, re.IGNORECASE) for p in cfg.disqualify_name_patterns]
    for name in names:
        norm = normalize_name(name)
        if norm and any(p.search(norm) for p in patterns):
            return cfg.disqualify_reason
    return None


def non_restaurant_name_reason(names: Iterable[str], cfg: HospitalityConfig) -> str | None:
    """`non_restaurant_name:<reason>` for the first configured reason any name matches."""
    norms = [n for n in (normalize_name(name) for name in names) if n]
    for reason, raw in cfg.non_restaurant_name_patterns.items():
        patterns = [re.compile(p, re.IGNORECASE) for p in raw]
        if any(p.search(n) for p in patterns for n in norms):
            return f"non_restaurant_name:{reason}"
    return None


def _premises_label(
    venue: Venue, licenses_by_id: Mapping[str, LicenseRecord], cfg: HospitalityConfig
) -> str | None:
    rule = cfg.non_restaurant_premises
    if venue.zip_code in rule.zip_codes:
        return rule.zip_codes[venue.zip_code]
    descriptions = [
        lic.description for lid in venue.license_ids if (lic := licenses_by_id.get(lid))
    ]
    labels = {rule.license_descriptions.get(d) for d in descriptions}
    if not descriptions or None in labels:
        return None  # no premises evidence, or at least one restaurant-type license
    return "+".join(sorted(labels))  # type: ignore[arg-type]


def premises_reason(
    venues: Sequence[Venue], licenses_by_id: Mapping[str, LicenseRecord], cfg: HospitalityConfig
) -> str | None:
    """`non_restaurant_premises:<label>` when EVERY venue is a non-restaurant premises, else None.

    Data, not names: the zip code (airport property) and the SLA license description. A venue
    without premises evidence (a press-only venue, no license) is never non-restaurant.
    """
    labels: set[str] = set()
    for venue in venues:
        label = _premises_label(venue, licenses_by_id, cfg)
        if label is None:
            return None
        labels.add(label)
    return "non_restaurant_premises:" + "+".join(sorted(labels)) if labels else None


def _tie_facts(
    rows: Sequence[tuple[Signal, SignalPrior, float, float]],
    counted: set[str],
    estimates: Mapping[str, WindowEstimate],
    venues: Sequence[Venue],
    now: datetime,
) -> tuple[date | None, int | None, date | None]:
    """(opening date nearest today, its distance in days, newest contributing signal date)."""
    inspected = {v.venue_id: v.first_inspection_date for v in venues}
    today = now.date()
    openings: list[date] = []
    latest: date | None = None
    for sig, prior, _weight, raw in rows:
        if sig.signal_id not in counted or raw <= 0 or prior.family in ("relationship", "fit"):
            continue
        seen = _aware(signal_time(sig)).date()
        latest = seen if latest is None or seen > latest else latest
        if prior.family != "opening":
            continue
        est = estimates.get(sig.entity_id)
        when = est.estimated_open if est is not None else inspected.get(sig.entity_id)
        if when is not None:
            openings.append(when)
    if not openings:
        return None, None, latest
    nearest = min(openings, key=lambda d: (abs((d - today).days), d))
    return nearest, abs((nearest - today).days), latest


def score_group(
    group: Group,
    signals: Sequence[Signal],
    estimates: dict[str, WindowEstimate],
    venues: Sequence[Venue],
    observations: Sequence[StackObservation],
    cfg: HospitalityConfig,
    now: datetime,
    *,
    is_customer: bool,
    disqualified_reason: str | None,
) -> ScoredAccount:
    """Score one group: priority = p_window * (0.5 + 0.5 * fit) * relationship."""
    own = {group.group_id, *group.venue_ids}
    rows: list[tuple[Signal, SignalPrior, float, float]] = []
    for sig in sorted((s for s in signals if s.entity_id in own), key=lambda s: s.signal_id):
        prior = cfg.priors[sig.signal_type]
        weight = window_weight(sig, prior, estimates.get(sig.entity_id), now, cfg)
        rows.append((sig, prior, weight, prior.precision * weight))
    counted, notes = _opening_dedupe(rows, cfg)

    contributions: list[Contribution] = []
    window_ps: list[float] = []
    alumni = False
    for sig, prior, weight, raw in rows:
        fit_only = prior.family == "fit"
        contribution = raw if sig.signal_id in counted and not fit_only else 0.0
        note = f"fit evidence ({sig.signal_type}), not window evidence" if fit_only else ""
        contributions.append(
            Contribution(
                signal_id=sig.signal_id,
                signal_type=sig.signal_type,
                precision=prior.precision,
                weight=weight,
                contribution=contribution,
                note=notes.get(sig.signal_id, note),
            )
        )
        if fit_only:
            continue
        if prior.family == "relationship":
            alumni = alumni or sig.signal_type == "alumni_edge"
        else:
            window_ps.append(contribution)
    p_window = noisy_or(window_ps)
    fit = fit_score(group, venues, observations, cfg, [sig for sig, *_ in rows])
    relationship = 1.0 + cfg.relationship_boost if alumni else 1.0
    priority = 0.0 if disqualified_reason else p_window * (0.5 + 0.5 * fit) * relationship
    opening_date, gap, latest = _tie_facts(rows, counted, estimates, venues, now)
    return ScoredAccount(
        group_id=group.group_id,
        p_window=p_window,
        fit=fit,
        relationship=relationship,
        priority=priority,
        contributions=tuple(contributions),
        disqualified_reason=disqualified_reason,
        is_customer=is_customer,
        opening_date=opening_date,
        opening_gap_days=gap,
        latest_signal_on=latest,
    )


def zero_out(account_inputs: ScoreInputs, signal_type: str) -> ScoredAccount:
    """Rescore with every signal of `signal_type` removed (same other inputs)."""
    kept = tuple(s for s in account_inputs.signals if s.signal_type != signal_type)
    return score_group(**account_inputs.model_copy(update={"signals": kept}).kwargs())


# Priorities closer than this are one score (float noise is not a ranking difference).
TIE_DECIMALS = 9


def _tie_key(a: ScoredAccount) -> float:
    return round(a.priority, TIE_DECIMALS)


def rank_prospects(accounts: Sequence[ScoredAccount]) -> list[ScoredAccount]:
    """Cold prospects only (no customers, no disqualified), by priority desc.

    Equal priorities are a tie the score cannot separate; they are ordered by a stated rule:
    the opening nearest today first (the buying moment), then the most recent contributing
    signal, then group_id. `tie_blocks` reports which ranks share a score.
    """
    eligible = [a for a in accounts if not a.is_customer and a.disqualified_reason is None]

    def key(a: ScoredAccount) -> tuple[float, float, bool, int, str]:
        gap = float(a.opening_gap_days) if a.opening_gap_days is not None else math.inf
        newest = a.latest_signal_on
        return (
            -_tie_key(a),
            gap,
            newest is None,
            -(newest.toordinal() if newest else 0),
            a.group_id,
        )

    return sorted(eligible, key=key)


def tie_blocks(ranked: Sequence[ScoredAccount]) -> dict[str, tuple[int, int]]:
    """group_id -> (first rank, last rank) for every group sharing its priority with another.

    Ranks are 1-based positions in `ranked`; groups with a unique priority are absent.
    """
    out: dict[str, tuple[int, int]] = {}
    start = 0
    for i in range(1, len(ranked) + 1):
        if i == len(ranked) or _tie_key(ranked[i]) != _tie_key(ranked[start]):
            if i - start > 1:
                for a in ranked[start:i]:
                    out[a.group_id] = (start + 1, i)
            start = i
    return out
