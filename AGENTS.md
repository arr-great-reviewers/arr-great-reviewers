# Adding a new ARR cycle

Steps for adding a cycle once ARR publishes it, e.g.
`https://stats.aclrollingreview.org/iterations/2026/october/`. The README explains the
commands in more detail.

Most of the time goes into waiting for OpenReview, which allows 126 name searches an
hour. October 2026 had 813 new reviewers and took 6 hours.

## 1. Add the data source

The stats page looks empty when fetched without JavaScript. Check the JSON instead:

```bash
curl -s https://stats.aclrollingreview.org/iterations/2026/october/great_reviewers_data.json | head
```

Add the cycle at the top of `config/data_sources.toml`. No other file lists the cycles.
Then run `make build-fast` to check that the site builds with it.

## 2. Log in to OpenReview

Name search needs a login. Log in to OpenReview in a browser and save its
`openreview.net` cookies to `openreview_cookies.json`. Git ignores this file, and the
README has more on it. The access token lasts about a day, so get a fresh one for each
cycle. Ask the maintainer before reading cookies from their browser, and never print the
values.

## 3. Map the new reviewers

```bash
caffeinate -i .venv/bin/python -m src.map_openreview_profiles incremental --workers 2
```

This looks up only reviewers who are not in `data/openreview_profile_mapping.json` yet,
and saves after every lookup, so it can be stopped and restarted. `caffeinate` keeps a
Mac awake. The count jumps by about 126 once an hour and stays flat in between. If it
has not moved for 75 minutes, check that the login still works and restart the command.

Leave out `--reprocess-no-matches` unless you want to retry old misses too. They use up
the same hourly limit.

## 4. Resolve the reviewers who are left

Most of them have several candidate profiles. Print the evidence for everyone in the
cycle who has no profile yet:

```bash
make compare-candidates CYCLES=2026_10
```

The script takes about a minute for 50 reviewers. It compares affiliations, papers,
ORCIDs, homepages and shared links, and suggests a profile when only one person fits. It
never edits the config. Read the evidence, then copy the lines you agree with into
`config/manual_openreview_mappings.toml`.

The script stays silent when anyone else could be the reviewer, so go through the rest by
hand. Pick a profile only if the evidence separates the candidates. The key is the name
and institution exactly as ARR spells them, including doubled names and trailing spaces.

Check in this order:

1. **Duplicate accounts.** Candidates that share a Google Scholar, homepage, GitHub or
   DBLP link are one person. Use the active profile with papers.
2. **Affiliation at the time of the cycle.** Rule out people who had left or had not
   arrived yet, and rejected or inactive profiles.
3. **ORCID.** ACL Anthology author pages show a verified ORCID. If it is the one on the
   OpenReview profile, the page is theirs. Some papers on it can still belong to a
   namesake, because the Anthology guesses for papers submitted without an ORCID. The
   script counts only papers linked to the ORCID.
4. **Homepage or CV.** Many people list "Reviewer: ACL ARR".
5. **ARR's reviewer rules** (https://aclrollingreview.org/qualifications). Since October
   2026, reviewers normally need 2 qualifying papers with a PhD, or 3 as a PhD student
   or in industry. Bachelor's and master's students do not qualify automatically. Some
   reviewers are approved by hand, so this is evidence and not proof.

Things that have gone wrong here:

- OpenReview paper lists are often incomplete. Before ruling someone out for having too
  few papers, check their homepage or the ACL Anthology
- The same paper can appear twice under different venue names, so count unique titles
- For cycles before 2026_08, the stored candidate lists can miss people. Search
  OpenReview by name again before picking, with
  `.venv/bin/python -m src.compare_candidates --cycles 2025_10 --search`
- If there is no match at all, look for a spelling difference. ARR wrote "UrAI" where
  OpenReview has "Ur-AI"
- DBLP and logged-out OpenReview requests are blocked by bot checks. Use the OpenReview
  login, and skip DBLP

If two candidates still fit, leave the reviewer unlinked. They stay in the cycle's table
without a profile page, which is better than crediting the wrong person.

## 5. Build, commit and deploy

```bash
make build
.venv/bin/python -m src.map_openreview_profiles check --top-n-per-cycle 100 --cycles 2026_10
```

The build takes about 2 minutes, or 10 on a busy machine. Check that the pages of the
reviewers you mapped by hand include the new cycle.

Commit the data source, the mapping file and the manual mappings, with a subject like
`chore(data): add 2026/10 cycle and map its reviewers`. Pushing to `main` deploys the
live site, so ask the maintainer first.

After the deploy, check on the live site that:

- the new cycle's page loads with the right number of reviewers
- a few of the hand-mapped profiles load
- reviewers with a hidden affiliation still show "Affiliation not shown"

## Opt-outs and hidden affiliations

The `EXCLUDED_REVIEWERS` and `HIDDEN_AFFILIATIONS` lists are GitHub Actions secrets and
cannot be read back. Ask the maintainer who is on them. Do not guess, and do not write
the names in this repository, in commits or in pull requests.

Local builds do not apply these lists unless you set the variables. If you do, set them
for that one command only: they change the files in `data/raw`, and an exported variable
affects every later build in the same shell.
