"""Utilities for reviewer identification and data processing."""

import json
import os
import re
import tomllib
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, Optional

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

_DOUBLED_NAME_RE = re.compile(r"^\s*(.+?)\s*,\s*\1\s*$")
_EDGE_PUNCT_RE = re.compile(r"^[\s,;.\-–]+|[\s,;\-–]+$")


def _clean_institution(name: str) -> str:
    """Tidy one spelling: whitespace, stray edge punctuation, and exact repeats
    ("Tsinghua University, Tsinghua University")."""
    name = _EDGE_PUNCT_RE.sub("", " ".join((name or "").split()))
    match = _DOUBLED_NAME_RE.match(name)
    return match.group(1) if match else name


def institution_key(name: str) -> str:
    """Comparison key: ignores case, punctuation, accents and a leading "The"."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    folded = re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()
    return re.sub(r"^the ", "", folded)


@lru_cache(maxsize=1)
def _institution_aliases() -> Dict[str, str]:
    """Hand-checked spellings of the same place (config/institution_aliases.toml)."""
    path = Path("config/institution_aliases.toml")
    if not path.exists():
        return {}
    aliases = tomllib.loads(path.read_text(encoding="utf-8")).get("aliases", {})
    return {institution_key(k): v for k, v in aliases.items()}


def _resolve_institution(name: str) -> str:
    cleaned = _clean_institution(name)
    alias = _institution_aliases().get(institution_key(cleaned))
    return _clean_institution(alias) if alias else cleaned


@lru_cache(maxsize=1)
def _display_name_by_key() -> Dict[str, str]:
    """For every group of spellings, the one with the most Great Reviews in ARR's data
    (ties: more rows, then without a leading "The", then alphabetical)."""
    tallies: Dict[str, Dict[str, list]] = {}
    for cycle_file in Path("data/raw").glob("*.json"):
        with open(cycle_file, "r", encoding="utf-8") as f:
            for row in json.load(f):
                spelling = _resolve_institution(row.get("institution", ""))
                tally = tallies.setdefault(institution_key(spelling), {}).setdefault(
                    spelling, [0, 0]
                )
                tally[0] += int(row.get("recognized", 0) or 0)
                tally[1] += 1
    return {
        key: max(
            spellings.items(),
            key=lambda kv: (
                kv[1][0],
                kv[1][1],
                not kv[0].lower().startswith("the "),
                kv[0],
            ),
        )[0]
        for key, spellings in tallies.items()
    }


def canonical_institution(name: str) -> str:
    """The single display name for an institution, however ARR's data spells it.

    Spellings that differ only in case, punctuation, accents or a leading "The", plus
    the hand-checked aliases, share one name: the spelling with the most Great Reviews.
    "X, Y" is otherwise left alone, since Y is often a parent university
    ("Department of Computer Science, University of Washington").
    """
    resolved = _resolve_institution(name)
    return _display_name_by_key().get(institution_key(resolved), resolved)


def format_cycle(cycle: str) -> str:
    """Human-readable ARR cycle label: '2024_12' or '2024-12' -> 'Dec 2024'."""
    year, _, month = cycle.replace("-", "_").partition("_")
    if not (year.isdigit() and month.isdigit() and 1 <= int(month) <= 12):
        return cycle
    return f"{_MONTHS[int(month) - 1]} {year}"


def get_reviewer_unique_id(
    name: str, institution: str, openreview_id: Optional[str] = None
) -> Optional[str]:
    """
    Get the unique identifier for a reviewer (only if they have an OpenReview ID).

    Args:
        name: The reviewer's full name
        institution: The reviewer's institution
        openreview_id: Optional OpenReview profile ID

    Returns:
        The OpenReview profile ID if available, None otherwise
    """
    # Only return actual OpenReview IDs, don't generate fake ones
    return openreview_id if openreview_id else None


@lru_cache(maxsize=1)
def load_manual_mappings() -> Dict[str, str]:
    """
    Load the manual OpenReview profile mappings from TOML file.

    Returns:
        Dictionary mapping "name|institution" to OpenReview profile ID
    """
    manual_file = Path("config/manual_openreview_mappings.toml")

    if not manual_file.exists():
        return {}

    with open(manual_file, "rb") as f:
        data = tomllib.load(f)

    return data.get("mappings", {})


@lru_cache(maxsize=1)
def load_institution_overrides() -> Dict[str, str]:
    """
    Load display-institution overrides for reviewers with visible affiliations.

    Returns:
        Dictionary mapping OpenReview profile ID to the institution to display
    """
    manual_file = Path("config/manual_openreview_mappings.toml")

    if not manual_file.exists():
        return {}

    with open(manual_file, "rb") as f:
        data = tomllib.load(f)

    hidden = load_hidden_affiliations()
    return {
        profile_id: institution
        for profile_id, institution in data.get("institution_overrides", {}).items()
        if profile_id not in hidden
    }


def load_reviewer_mappings() -> Dict[str, Dict]:
    """
    Load the OpenReview profile mappings.

    Returns:
        Dictionary containing mapping data
    """
    mapping_file = Path("data/openreview_profile_mapping.json")

    if not mapping_file.exists():
        return {}

    with open(mapping_file, "r", encoding="utf-8") as f:
        return json.load(f)


def get_reviewer_openreview_id(
    name: str, institution: str, mappings: Dict[str, Dict]
) -> Optional[str]:
    """
    Get the OpenReview profile ID for a reviewer.

    Args:
        name: The reviewer's full name
        institution: The reviewer's institution
        mappings: The OpenReview mappings data

    Returns:
        The OpenReview profile ID if found, None otherwise
    """
    if institution == HIDDEN_AFFILIATION:
        # Rows whose affiliation was hidden at download: resolve by name, but only
        # among the people who asked for it.
        return _hidden_affiliation_ids_by_name(mappings).get(name)

    key = f"{name}|{institution}"

    # Check manual mappings first (highest priority)
    manual_mappings = load_manual_mappings()
    if key in manual_mappings:
        return manual_mappings[key]

    # Check single matches from automatic mapping
    if key in mappings.get("single_matches", {}):
        profiles = mappings["single_matches"][key]["openreview_profiles"]
        return profiles[0] if profiles else None

    # Multiple matches are evidence only; do not choose an arbitrary profile.
    # Resolve these through a manual mapping before including them.

    return None


@lru_cache(maxsize=1)
def load_excluded_reviewers() -> FrozenSet[str]:
    """OpenReview IDs of reviewers who asked to be removed from the site.

    Read from the EXCLUDED_REVIEWERS environment variable (IDs separated by commas,
    spaces or newlines). CI fills it from a GitHub Actions secret, so the repository
    never lists who opted out.
    """
    raw = os.getenv("EXCLUDED_REVIEWERS", "")
    return frozenset(i for i in re.split(r"[\s,]+", raw) if i)


def is_excluded_reviewer(
    name: str, institution: str, mappings: Dict[str, Dict]
) -> bool:
    """Whether this raw ARR row belongs to an excluded reviewer."""
    excluded = load_excluded_reviewers()
    return (
        bool(excluded)
        and get_reviewer_openreview_id(name, institution, mappings) in excluded
    )


HIDDEN_AFFILIATION = "Affiliation not shown"


@lru_cache(maxsize=1)
def load_hidden_affiliations() -> FrozenSet[str]:
    """OpenReview IDs of reviewers who asked for their affiliation not to be shown.

    Read from the HIDDEN_AFFILIATIONS environment variable (IDs separated by commas,
    spaces or newlines), filled from a GitHub Actions secret in CI.
    """
    raw = os.getenv("HIDDEN_AFFILIATIONS", "")
    return frozenset(i for i in re.split(r"[\s,]+", raw) if i)


_HIDDEN_BY_NAME: Optional[Dict[str, str]] = None


def _hidden_affiliation_ids_by_name(mappings: Dict[str, Dict]) -> Dict[str, str]:
    global _HIDDEN_BY_NAME
    if _HIDDEN_BY_NAME is None:
        hidden = load_hidden_affiliations()
        index: Dict[str, str] = {}
        candidates = list(load_manual_mappings().items()) + [
            (key, (entry.get("openreview_profiles") or [None])[0])
            for key, entry in mappings.get("single_matches", {}).items()
        ]
        for key, openreview_id in candidates:
            if openreview_id in hidden:
                index[key.split("|", 1)[0]] = openreview_id
        _HIDDEN_BY_NAME = index
    return _HIDDEN_BY_NAME


def hides_affiliation(name: str, institution: str, mappings: Dict[str, Dict]) -> bool:
    """Whether this raw ARR row belongs to someone whose affiliation is hidden."""
    hidden = load_hidden_affiliations()
    return (
        bool(hidden)
        and get_reviewer_openreview_id(name, institution, mappings) in hidden
    )


def build_reviewer_database() -> Dict[str, Dict]:
    """
    Build a comprehensive reviewer database with only reviewers who have OpenReview IDs.

    Returns:
        Dictionary mapping OpenReview profile IDs to their data
    """
    reviewer_db = {}
    mappings = load_reviewer_mappings()

    # Load all reviewer data from different sources
    raw_data_dir = Path("data/raw")
    metrics_dir = Path("data/metrics")

    # Get all reviewers from top_people_absolute.json
    top_people_file = metrics_dir / "top_people_absolute.json"
    if top_people_file.exists():
        with open(top_people_file, "r", encoding="utf-8") as f:
            top_people = json.load(f)

        for reviewer in top_people:
            name = reviewer["name"]
            institution = reviewer["institution"]
            openreview_id = get_reviewer_openreview_id(name, institution, mappings)

            # Only include reviewers with actual OpenReview IDs (and not opted out;
            # this file can predate the exclusion when metrics are stale)
            if not openreview_id or openreview_id in load_excluded_reviewers():
                continue

            reviewer_db[openreview_id] = {
                "name": name,
                "institution": institution,
                "openreview_id": openreview_id,
                "unique_id": openreview_id,
                "total_recognized": reviewer.get("recognized", 0),
                "total_reviewed": reviewer.get("reviewed", 0),
                "recognition_rate": reviewer.get("recognition_rate", 0.0),
                "cycles": {},
                "achievements": [],
            }

    # Add cycle-specific data
    for cycle_file in sorted(raw_data_dir.glob("*.json")):
        cycle_name = cycle_file.stem

        with open(cycle_file, "r", encoding="utf-8") as f:
            cycle_data = json.load(f)

        for reviewer in cycle_data:
            name = reviewer["name"]
            institution = reviewer["institution"]
            openreview_id = get_reviewer_openreview_id(name, institution, mappings)

            # Only include reviewers with actual OpenReview IDs
            if not openreview_id:
                continue

            # Add to database if not already there, or update existing entry
            if openreview_id not in reviewer_db:
                reviewer_db[openreview_id] = {
                    "name": name,
                    "institution": canonical_institution(institution),
                    "openreview_id": openreview_id,
                    "unique_id": openreview_id,
                    "total_recognized": 0,
                    "total_reviewed": 0,
                    "recognition_rate": 0.0,
                    "cycles": {},
                    "achievements": [],
                }
            else:
                # Update name and institution to most recent version
                # (cycles are processed in chronological order)
                reviewer_db[openreview_id]["name"] = name
                reviewer_db[openreview_id]["institution"] = canonical_institution(
                    institution
                )

            # Every name|institution pair this reviewer appeared under, so per-cycle
            # tables can still link rows that use an older name or affiliation.
            keys = reviewer_db[openreview_id].setdefault("source_keys", [])
            for key in (
                f"{name}|{institution}",
                f"{name}|{canonical_institution(institution)}",
            ):
                if key not in keys:
                    keys.append(key)

            # Add cycle-specific data
            reviewer_db[openreview_id]["cycles"][cycle_name] = {
                "recognized": int(reviewer.get("recognized", 0)),
                "reviewed": int(reviewer.get("reviewed", 0)),
                "percentage": float(reviewer.get("percentage", 0.0)),
            }

    # Display institution: manual override wins over the most recent ARR affiliation
    for openreview_id, institution in load_institution_overrides().items():
        if openreview_id in reviewer_db:
            reviewer_db[openreview_id]["institution"] = institution

    # Recalculate overall totals from cycle data for all reviewers
    for openreview_id, reviewer_data in reviewer_db.items():
        total_recognized = 0
        total_reviewed = 0

        for cycle_data in reviewer_data["cycles"].values():
            total_recognized += cycle_data["recognized"]
            total_reviewed += cycle_data["reviewed"]

        # Update totals (this will override values from top_people_absolute.json)
        reviewer_data["total_recognized"] = total_recognized
        reviewer_data["total_reviewed"] = total_reviewed
        reviewer_data["recognition_rate"] = (
            total_recognized / total_reviewed if total_reviewed > 0 else 0.0
        )

    return reviewer_db


def calculate_achievements(reviewer_db: Dict[str, Dict]) -> Dict[str, Dict]:
    """
    Calculate achievements (badges) for all reviewers.

    Args:
        reviewer_db: The reviewer database

    Returns:
        Updated reviewer database with achievements
    """
    # Calculate overall rankings - Recognition Count Rankings tie-breaking
    overall_ranking = sorted(
        reviewer_db.values(),
        key=lambda x: (
            x["total_recognized"],
            x["recognition_rate"],
            x["total_reviewed"],
        ),
        reverse=True,
    )

    # Assign overall achievement badges
    for i, reviewer in enumerate(overall_ranking):
        unique_id = reviewer["unique_id"]
        rank = i + 1

        if rank == 1:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_1",
                    "title": "Top 1 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank == 2:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_2",
                    "title": "Top 2 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank == 3:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_3",
                    "title": "Top 3 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank <= 5:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_5",
                    "title": "Top 5 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank <= 10:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_10",
                    "title": "Top 10 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank <= 20:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_20",
                    "title": "Top 20 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank <= 50:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_50",
                    "title": "Top 50 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )
        elif rank <= 100:
            reviewer_db[unique_id]["achievements"].append(
                {
                    "type": "overall_top_100",
                    "title": "Top 100 Overall",
                    "description": f"Ranked #{rank} among all reviewers",
                    "rank": rank,
                }
            )

    # Calculate cycle-specific rankings using raw data (same as frontend)
    data_dir = Path("data/raw")
    if not data_dir.exists():
        print("No raw data directory found for cycle rankings")
        return reviewer_db

    mappings = load_reviewer_mappings()

    for cycle_file in sorted(data_dir.glob("*.json")):
        cycle = cycle_file.stem
        label = format_cycle(cycle)

        # Load raw cycle data (same source as frontend)
        with cycle_file.open("r", encoding="utf-8") as f:
            raw_data = json.load(f)

        # Use shared ranking logic
        cycle_ranking = process_and_rank_cycle_data(raw_data)

        # Assign cycle-specific badges
        for i, reviewer_data in enumerate(cycle_ranking):
            rank = i + 1

            # Resolve through the OpenReview mapping so reviewers who changed
            # affiliation still get badges for their earlier cycles.
            unique_id = get_reviewer_openreview_id(
                reviewer_data["name"], reviewer_data["source_institution"], mappings
            )
            if unique_id not in reviewer_db:
                continue

            if rank == 1:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_1_{cycle}",
                        "title": f"Top 1 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank == 2:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_2_{cycle}",
                        "title": f"Top 2 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank == 3:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_3_{cycle}",
                        "title": f"Top 3 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank <= 5:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_5_{cycle}",
                        "title": f"Top 5 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank <= 10:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_10_{cycle}",
                        "title": f"Top 10 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank <= 20:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_20_{cycle}",
                        "title": f"Top 20 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank <= 50:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_50_{cycle}",
                        "title": f"Top 50 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )
            elif rank <= 100:
                reviewer_db[unique_id]["achievements"].append(
                    {
                        "type": f"cycle_top_100_{cycle}",
                        "title": f"Top 100 in {label}",
                        "description": f"Ranked #{rank} in {label}",
                        "rank": rank,
                        "cycle": cycle,
                    }
                )

    return reviewer_db


def cycle_reviewer_rank_key(reviewer: dict) -> tuple[int, float, int, str]:
    """Ranking criteria shared by cycle tables and OpenReview mapping tools."""
    reviewed = int(reviewer.get("reviewed", 0))
    return (
        int(reviewer.get("recognized", 0)),
        float(reviewer.get("percentage", 0.0)) / 100 if reviewed > 0 else 0,
        reviewed,
        reviewer.get("name", "").lower(),
    )


def process_and_rank_cycle_data(raw_data: list) -> list:
    """
    Process and rank reviewer data using consistent sorting criteria.
    This ensures frontend and backend use identical ranking logic.
    """
    # Normalize data
    processed_data = []
    for reviewer in raw_data:
        processed_reviewer = {
            "name": reviewer.get("name", ""),
            "institution": canonical_institution(reviewer.get("institution", "")),
            # ARR's own spelling, needed for the OpenReview lookup; not published
            "source_institution": reviewer.get("institution", ""),
            "reviewed": int(reviewer.get("reviewed", 0)),
            "recognized": int(reviewer.get("recognized", 0)),
            "percentage": float(reviewer.get("percentage", 0.0)),
        }
        processed_data.append(processed_reviewer)

    processed_data.sort(key=cycle_reviewer_rank_key, reverse=True)

    return processed_data


def generate_cycle_reviewer_files() -> None:
    """
    Generate pre-ranked reviewer data files for each cycle.
    This eliminates the need for JavaScript to process raw data.
    """
    print("Generating cycle-specific reviewer ranking files...")

    # Load all raw cycle data
    data_dir = Path("data/raw")
    if not data_dir.exists():
        print("No raw data directory found. Run 'make data' first.")
        return

    metrics_dir = Path("data/metrics")
    metrics_dir.mkdir(parents=True, exist_ok=True)

    # Process each cycle file
    for cycle_file in sorted(data_dir.glob("*.json")):
        cycle_name = cycle_file.stem

        # Load and process raw data for this cycle
        with cycle_file.open("r", encoding="utf-8") as f:
            raw_data = json.load(f)

        # Use shared ranking logic
        processed_data = process_and_rank_cycle_data(raw_data)

        # Save to cycle-specific file
        output_file = metrics_dir / f"reviewers_{cycle_name}.json"
        with output_file.open("w", encoding="utf-8") as f:
            json.dump(
                [
                    {k: v for k, v in row.items() if k != "source_institution"}
                    for row in processed_data
                ],
                f,
                ensure_ascii=False,
                indent=2,
            )

        print(f"  Generated {output_file} with {len(processed_data)} reviewers")


def generate_reviewer_data() -> None:
    """
    Generate the complete reviewer database with unique IDs and achievements.
    Saves the data to a JSON file for use in site generation.
    """
    print("Building reviewer database...")
    reviewer_db = build_reviewer_database()

    print("Calculating achievements...")
    reviewer_db = calculate_achievements(reviewer_db)

    # Generate cycle-specific ranking files
    generate_cycle_reviewer_files()

    # Save to file
    output_file = Path("data/reviewers_database.json")
    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(reviewer_db, f, indent=2, ensure_ascii=False)

    print(f"Generated reviewer database with {len(reviewer_db)} reviewers")
    print(f"Saved to: {output_file}")

    # Generate summary statistics
    total_with_openreview = sum(1 for r in reviewer_db.values() if r["openreview_id"])
    total_achievements = sum(len(r["achievements"]) for r in reviewer_db.values())

    print(f"- Reviewers with OpenReview IDs: {total_with_openreview}")
    print(f"- Total achievements: {total_achievements}")


if __name__ == "__main__":
    generate_reviewer_data()
