#!/usr/bin/env python3
"""Print the evidence for choosing between OpenReview profiles.

For every reviewer without a profile, compare the candidate profiles: affiliation in
the year of the cycle, papers that count under ARR's reviewer rules, verified ACL
Anthology page, homepage, and links shared between candidates. A profile is suggested
only when exactly one person fits. Nothing is written: check the evidence, then copy
the lines you agree with into config/manual_openreview_mappings.toml.
"""

import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

import requests
import typer
from slugify import slugify

from src.collect_contacts import (
    SCRIPT_STYLE_RE,
    TAG_RE,
    OpenReviewClient,
    _session,
    fetch,
)
from src.map_openreview_profiles import (
    extract_institution_history_from_api,
    get_mapped_keys_for_links,
    institution_matches,
    load_existing_results,
    load_top_reviewers,
)
from src.reviewer_utils import HIDDEN_AFFILIATION, canonical_institution

app = typer.Typer(help=__doc__)

MAX_SHOWN = 15

# Venues that count towards https://aclrollingreview.org/qualifications
QUALIFYING_VENUE_RE = re.compile(
    r"\b(ACL|EMNLP|NAACL|EACL|AACL|IJCNLP|COLING|LREC|TACL|CoNLL|WMT|INLG|EAMT|SIGDIAL"
    r"|FAccT|AIES|CHI|CSCW|UIST|ECIR|SIGIR|WSDM|SIGMOD|ICDE|CIKM|VLDB|ICDM|USENIX Security"
    r"|CCS|AAAI|AISTATS|COLM|ICLR|ICML|IJCAI|JAIR|JMLR|KDD|NeurIPS|NIPS|TMLR|TPAMI|WWW"
    r"|ECAI|CVPR|ECCV|ICCV|RecSys|ICSE|FSE|ASE|ISSTA|INTERSPEECH|ICASSP|ASPLOS|ICWSM)\b"
    r"|\*SEM|Assoc\. Comput\. Linguistics|Association for Computational Linguistics"
    r"|^Computational Linguistics|^Comput\. Linguistics"
    r"|Pattern Anal|Mach\. Learn\. Res",
    re.I,
)
NOT_QUALIFYING_RE = re.compile(
    r"workshop|submitted|submission|withdrawn|reject|under review|\bdemo|industry"
    r"|student research|\bSRW\b|tutorial|challenge|companion|CoRR",
    re.I,
)
# Main-conference, Findings and journal papers; not demos, industry tracks or workshops
ANTHOLOGY_VOLUME_RE = re.compile(
    r"\d{4}\.(?:findings-\w+|(?:acl|emnlp|naacl|eacl|aacl|ijcnlp)-(?:long|short|main)"
    r"|(?:coling|lrec|inlg)-main|tacl-\d+|cl-\d+|conll-\w+|starsem-\w+|wmt-\w+)\.\d+"
    r"|[CDEJKLNPQ]\d\d-\d{4}"
)
ANTHOLOGY_DATA_START = '{"canonicalFirst"'
ORCID_RE = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")
SENIOR_RE = re.compile(r"post-?doc|professor|lecturer|faculty", re.I)
PHD_RE = re.compile(r"ph\.?\s?d|doctoral", re.I)
JUNIOR_RE = re.compile(r"undergrad|bachelor|master|\bms\b|\bbs\b|\bintern\b", re.I)
REVIEWING_RE = re.compile(r"\bARR\b|ACL Rolling Review", re.I)


@dataclass
class Candidate:
    id: str
    state: str
    positions: List[str]
    at_institution: bool
    level: str
    papers_needed: Optional[int]  # None: does not qualify through papers
    papers: Dict[str, str]  # folded title -> venue
    homepage: str
    scholar: str
    orcid: str
    names: List[str]
    total_papers: int  # all public papers on OpenReview, in any venue
    anthology_url: str = ""
    anthology_note: str = ""
    reviewing: str = ""

    @property
    def completeness(self) -> Tuple[int, int]:
        """Orders duplicate accounts of one person, fullest last."""
        return len(self.papers), self.total_papers

    @property
    def usable(self) -> bool:
        return self.at_institution and self.state.startswith("Active")

    @property
    def fits(self) -> bool:
        return (
            self.usable
            and self.papers_needed is not None
            and len(self.papers) >= self.papers_needed
        )


@dataclass
class Reviewer:
    key: str
    cycles: List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.key.split("|", 1)[0]

    @property
    def institution(self) -> str:
        return self.key.split("|", 1)[1]

    @property
    def years(self) -> List[int]:
        return [int(c[:4]) for c in self.cycles]


# ----------------------------------------------------------------- Evidence


def _history(profile: Dict) -> List[Dict]:
    """Positions on the profile, with years as numbers (some profiles store text)."""
    return [
        {**item, **{k: _year(item.get(k)) for k in ("start", "end")}}
        for item in profile.get("content", {}).get("history") or []
    ]


def _year(value: object) -> Optional[int]:
    found = re.search(r"\d{4}", str(value or ""))
    return int(found.group()) if found else None


def held_in(item: Dict, year: int) -> bool:
    """Whether a position on the profile covers `year`."""
    start, end = item.get("start"), item.get("end")
    return (not start or start <= year) and (not end or end >= year)


def at_institution(profile: Dict, institution: str, years: List[int]) -> bool:
    current = [
        item for item in _history(profile) if any(held_in(item, y) for y in years)
    ]
    entries = extract_institution_history_from_api({"content": {"history": current}})
    return any(
        institution_matches(spelling.strip(), entries)
        for spelling in {institution, canonical_institution(institution)}
    )


def career_level(profile: Dict, year: int) -> Tuple[str, Optional[int]]:
    """Career stage in `year` and the papers ARR's rules ask for at that stage."""
    started = [h for h in _history(profile) if not h["start"] or h["start"] <= year]
    if any(
        SENIOR_RE.search(h.get("position") or "")
        or (PHD_RE.search(h.get("position") or "") and h.get("end") and h["end"] < year)
        for h in started
    ):
        return "PhD", 2
    current = [h.get("position") or "" for h in started if held_in(h, year)]
    if any(PHD_RE.search(p) for p in current):
        return "PhD student", 3
    if current and all(JUNIOR_RE.search(p) for p in current):
        return "BSc/MSc student", None
    return "industry/other", 3


def _value(content: Dict, name: str) -> str:
    value = content.get(name)
    return str((value.get("value") if isinstance(value, dict) else value) or "")


def _title_key(title: str) -> str:
    return re.sub(r"\W+", "", title.lower())


def qualifying_papers(notes: List[Dict], year: int) -> Dict[str, str]:
    """Papers in qualifying venues up to `year`, one entry per title."""
    papers: Dict[str, str] = {}
    for note in notes:
        content = note.get("content", {})
        venue, venue_id = _value(content, "venue"), _value(content, "venueid")
        found = re.search(r"\b(?:19|20)\d\d\b", venue)
        if found and int(found.group()) > year:
            continue
        # Workshops such as "AI4Mat-NeurIPS-2025" only show up in the venue id.
        # CoNLL counts although its id says "Workshop".
        workshop = "workshop" in venue_id.lower() and "conll" not in venue.lower()
        if (
            QUALIFYING_VENUE_RE.search(venue)
            and not NOT_QUALIFYING_RE.search(venue)
            and not workshop
        ):
            papers.setdefault(_title_key(_value(content, "title")), venue)
    return papers


def _page_text(page: str) -> str:
    text = TAG_RE.sub(" ", SCRIPT_STYLE_RE.sub(" ", page))
    return re.sub(r"\s+", " ", html.unescape(text))


def add_anthology(
    candidate: Candidate, get_page: Callable[[str], str], year: int
) -> None:
    """Add papers from the ACL Anthology page verified with the candidate's ORCID.

    Namesakes get the plain slug or one ending in the last four ORCID characters.
    Verified pages also list papers matched by name only, which can belong to a
    namesake, so only papers linked to the ORCID count.
    """
    if not candidate.orcid:
        return
    slugs = dict.fromkeys(slugify(name) for name in candidate.names)
    for slug in slugs:
        for suffix in ("", f"-{candidate.orcid[-4:].lower()}"):
            url = f"https://aclanthology.org/people/{slug}{suffix}/"
            page = get_page(url)
            if candidate.orcid not in page:
                continue
            candidate.anthology_url = url
            start = page.find(ANTHOLOGY_DATA_START)
            if start < 0:
                candidate.anthology_note = (
                    "could not read the paper list, check by hand"
                )
                return
            listed = json.JSONDecoder().raw_decode(page, start)[0]["papers"]
            linked = [p for p in listed if p["linked"]]
            candidate.anthology_note = (
                f"{len(linked)} of {len(listed)} papers linked to the ORCID"
            )
            for paper in linked:
                if int(paper["year"]) <= year and ANTHOLOGY_VOLUME_RE.fullmatch(
                    paper["id"]
                ):
                    candidate.papers.setdefault(
                        _title_key(paper["title"]), paper["id"].rsplit(".", 1)[0]
                    )
            return


def add_homepage(candidate: Candidate, get_page: Callable[[str], str]) -> None:
    """Quote the place where the homepage mentions ARR."""
    if not candidate.homepage:
        return
    text = _page_text(get_page(candidate.homepage))
    if match := REVIEWING_RE.search(text):
        candidate.reviewing = text[max(0, match.start() - 80) : match.end() + 40]


def build_candidate(profile: Dict, reviewer: Reviewer, notes: List[Dict]) -> Candidate:
    content = profile.get("content", {})
    year = max(reviewer.years)
    level, needed = career_level(profile, year)
    orcid = ORCID_RE.search(content.get("orcid") or "")
    homepage = (content.get("homepage") or "").strip()
    return Candidate(
        id=profile["id"],
        state=profile.get("state") or "",
        positions=[
            f"{h.get('position')} @ {(h.get('institution') or {}).get('name')}"
            f" {h.get('start') or '?'}-{h.get('end') or ''}"
            for h in _history(profile)
        ],
        at_institution=at_institution(profile, reviewer.institution, reviewer.years),
        level=level,
        papers_needed=needed,
        papers=qualifying_papers(notes, year),
        homepage=homepage,
        scholar=parse_qs(urlparse(content.get("gscholar") or "").query).get(
            "user", [""]
        )[0],
        orcid=orcid.group() if orcid else "",
        names=[n["fullname"] for n in content.get("names", []) if n.get("fullname")],
        total_papers=len(notes),
    )


# ----------------------------------------------------------------- Deciding


def _identity_links(candidate: Candidate) -> Set[str]:
    links = set()
    if candidate.scholar:
        links.add(f"Google Scholar {candidate.scholar}")
    if candidate.orcid:
        links.add(f"ORCID {candidate.orcid}")
    url = urlparse(candidate.homepage)
    path = url.path.strip("/")
    # A bare company or university address says nothing about the person
    if url.netloc and (path or url.netloc.endswith("github.io")):
        links.add(f"homepage {url.netloc.removeprefix('www.')}/{path}".rstrip("/"))
    return links


def group_people(candidates: List[Candidate]) -> List[Tuple[List[Candidate], Set[str]]]:
    """Group profiles that share a personal link, with the links they share."""
    groups: List[Tuple[List[Candidate], Set[str], Set[str]]] = []
    for candidate in candidates:
        members, links, shared = [candidate], _identity_links(candidate), set()
        rest = []
        for group in groups:
            if common := group[1] & links:
                members = group[0] + members
                shared |= group[2] | common
                links |= group[1]
            else:
                rest.append(group)
        groups = rest + [(members, links, shared)]
    return [(members, shared) for members, _, shared in groups]


def suggest(candidates: List[Candidate]) -> Tuple[Optional[Candidate], str]:
    """The one candidate who fits and why, or None if it could be someone else.

    Someone who was the only person at the institution that year is enough, as in the
    mapper. Otherwise exactly one person has to meet ARR's reviewer rules.
    Anyone else at the institution with even one qualifying paper blocks the
    suggestion, because OpenReview paper lists are often incomplete.
    """
    people = [
        [c for c in members if c.usable] for members, _ in group_people(candidates)
    ]
    people = [members for members in people if members]
    if len(people) == 1:
        best = max(people[0], key=lambda c: c.completeness)
        return best, "only person at the institution that year"
    fitting = [members for members in people if any(c.fits for c in members)]
    if len(fitting) != 1:
        return None, ""
    for members in people:
        if members is not fitting[0] and any(c.papers or c.reviewing for c in members):
            return None, ""
    best = max((c for c in fitting[0] if c.fits), key=lambda c: c.completeness)
    return best, "only one who meets ARR's reviewer rules"


# ------------------------------------------------------------------ Loading


def unresolved_reviewers(
    data_dir: Path, results: Dict, cycles: Optional[str], top_n: int
) -> List[Reviewer]:
    mapped = get_mapped_keys_for_links(results)
    found: Dict[str, Reviewer] = {}
    for cycle, rows in load_top_reviewers(
        data_dir, top_n or sys.maxsize, cycles
    ).items():
        for row in rows:
            key = f"{row['name']}|{row['institution']}"
            if key not in mapped and row["institution"] != HIDDEN_AFFILIATION:
                found.setdefault(key, Reviewer(key)).cycles.append(cycle)
    return list(found.values())


def named_reviewers(data_dir: Path, keys: List[str]) -> List[Reviewer]:
    found = {key: Reviewer(key) for key in keys}
    for path in sorted(data_dir.glob("*.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            key = f"{row['name']}|{row['institution']}"
            if key in found:
                found[key].cycles.append(path.stem)
    if missing := [key for key, r in found.items() if not r.cycles]:
        typer.echo(f"Not in {data_dir}: {', '.join(missing)}", err=True)
        raise typer.Exit(1)
    return list(found.values())


def print_reviewer(
    reviewer: Reviewer,
    candidates: List[Candidate],
    pick: Optional[Candidate],
    reason: str,
) -> None:
    typer.echo(f"\n## {reviewer.key}  ({', '.join(reviewer.cycles)})")
    if not candidates:
        typer.echo("   no profile with this name on OpenReview")
    ranked = sorted(
        candidates, key=lambda c: (c.fits, c.usable, c.completeness), reverse=True
    )
    for c in ranked[:MAX_SHOWN]:
        needed = f"needs {c.papers_needed}" if c.papers_needed else "not eligible"
        typer.echo(
            f" {'*' if c is pick else ' '} {c.id}  [{c.state or 'unknown state'}]"
            f"  {'at' if c.at_institution else 'NOT at'} institution"
            f"  {c.level}, qualifying papers: {len(c.papers)} ({needed})"
        )
        typer.echo(f"       {'; '.join(c.positions[:4]) or 'no history'}")
        if c.papers:
            venues = list(dict.fromkeys(c.papers.values()))
            typer.echo(f"       venues: {', '.join(venues[:6])}")
        if c.anthology_url:
            typer.echo(f"       {c.anthology_url} ({c.anthology_note})")
        if c.reviewing:
            typer.echo(f'       homepage says: "...{c.reviewing}..."')
        if c.homepage:
            typer.echo(f"       {c.homepage}")
    if len(ranked) > MAX_SHOWN:
        typer.echo(f"   ... and {len(ranked) - MAX_SHOWN} more candidates")
    for members, shared in group_people(candidates):
        if len(members) > 1:
            ids = ", ".join(c.id for c in members)
            typer.echo(f"   same person: {ids} ({', '.join(sorted(shared))})")
    if pick:
        typer.echo(f"   suggested: {pick.id} ({reason})")


@app.command()
def main(
    cycles: Optional[str] = typer.Option(
        None, help="Comma-separated cycle IDs (e.g. 2026_10). Default: all cycles."
    ),
    top_n_per_cycle: int = typer.Option(
        0, help="Only the top N reviewers per cycle. Default: everyone."
    ),
    reviewer: Optional[List[str]] = typer.Option(
        None,
        help='Compare this "Name|Institution" instead, even if it is already mapped. '
        "Can be repeated.",
    ),
    search: bool = typer.Option(
        False,
        help="Search OpenReview by name again instead of using the stored candidates. "
        "Needed for cycles before 2026_08; uses the limit of 126 searches an hour.",
    ),
    data_dir: Path = typer.Option(Path("data/raw")),
    results_file: Path = typer.Option(Path("data/openreview_profile_mapping.json")),
    workers: int = typer.Option(8, help="Parallel requests."),
):
    results = load_existing_results(results_file)
    if not results:
        raise typer.Exit(1)
    reviewers = (
        named_reviewers(data_dir, reviewer)
        if reviewer
        else unresolved_reviewers(data_dir, results, cycles, top_n_per_cycle)
    )
    if not reviewers:
        typer.echo("Everyone has a profile.")
        return

    client = OpenReviewClient()
    profiles: Dict[str, Dict] = {}
    candidate_ids: Dict[str, List[str]] = {}
    for r in reviewers:
        stored = results["multiple_matches"].get(r.key)
        if stored and not search:
            candidate_ids[r.key] = stored["openreview_profiles"]
            continue
        hits = client.search(r.name)
        profiles.update({p["id"]: p for p in hits})
        here = [p for p in hits if at_institution(p, r.institution, r.years)]
        # Nobody at the institution often means a spelling difference: show them all
        candidate_ids[r.key] = [p["id"] for p in here or hits]
    wanted = {i for ids in candidate_ids.values() for i in ids}
    profiles.update(client.profiles(sorted(wanted - profiles.keys())))

    def get_page(url: str) -> str:
        try:
            # One session per request: requests.Session is not safe to share by threads
            with _session() as session:
                return fetch(session, url, accept=("html", "text/plain")).text
        except (requests.RequestException, ValueError):
            return ""

    with ThreadPoolExecutor(max_workers=workers) as pool:
        # Old ids resolve to the same profile, so work on canonical ones
        ids = sorted({profiles[i]["id"] for i in wanted if i in profiles})
        notes = dict(zip(ids, pool.map(client.papers, ids)))

        def gather(r: Reviewer) -> List[Candidate]:
            own = dict.fromkeys(
                profiles[i]["id"] for i in candidate_ids[r.key] if i in profiles
            )
            found = [build_candidate(profiles[i], r, notes[i]) for i in own]
            for candidate in found:
                add_anthology(candidate, get_page, max(r.years))
                add_homepage(candidate, get_page)
            return found

        gathered = list(pool.map(gather, reviewers))

    picks = {}
    for r, candidates in zip(reviewers, gathered):
        pick, reason = suggest(candidates)
        print_reviewer(r, candidates, pick, reason)
        if pick:
            picks[r.key] = pick.id

    typer.echo(f"\nOne clear candidate for {len(picks)} of {len(reviewers)} reviewers.")
    if picks:
        typer.echo("Check the evidence above before copying these lines:\n")
        for key, profile_id in picks.items():
            typer.echo(
                f"{json.dumps(key, ensure_ascii=False)} = "
                f"{json.dumps(profile_id, ensure_ascii=False)}"
            )


if __name__ == "__main__":
    app()
