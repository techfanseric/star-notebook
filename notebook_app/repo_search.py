"""Search the current profile's public GitHub Star metadata locally.

The repository catalogue is deliberately kept in the profile's SQLite file.
Only active, public Stars are considered, and this module never calls the
Karakeep API or reads another profile.  Descriptions are copied from GitHub by
the Stars synchronizer and are used as searchable evidence for native answers.
"""

import json
import math
import re
import sqlite3
from collections import Counter
from contextlib import closing

from . import local

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


def _tokens(value):
    if not isinstance(value, str):
        return []
    return [token.lower() for token in _TOKEN.findall(value)]


def _folder(scope):
    if scope not in ("demo", "personal", local.PUBLIC_STARS_PROFILE):
        raise ValueError("请选择演示库或我的收藏。")
    folder = local.DATA / scope
    if not (folder / "keys.json").is_file():
        return None
    return folder


def _cached_descriptions(db):
    """Read descriptions from legacy page snapshots when available."""
    descriptions = {}
    try:
        rows = db.execute("SELECT items FROM star_pages").fetchall()
    except sqlite3.Error:
        return descriptions
    for (encoded,) in rows:
        try:
            batch = json.loads(encoded)
        except (TypeError, ValueError, RecursionError):
            continue
        if not isinstance(batch, list):
            continue
        for item in batch:
            if not isinstance(item, dict):
                continue
            description = item.get("description")
            repo_id = item.get("repo_id")
            if isinstance(repo_id, int) and isinstance(description, str) and description:
                descriptions[repo_id] = description
    return descriptions


def has_repositories(scope):
    """Return whether this profile has active public GitHub Stars."""
    folder = _folder(scope)
    if folder is None or not (folder / "state.sqlite3").is_file():
        return False
    try:
        database_uri = (folder / "state.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(database_uri, uri=True)) as db:
            row = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stars'"
            ).fetchone()
            if not row:
                return False
            return bool(
                db.execute(
                    "SELECT 1 FROM stars WHERE active=1 AND private=0 LIMIT 1"
                ).fetchone()
            )
    except sqlite3.Error:
        return False


def search(scope, terms, *, limit=8):
    """Return locally ranked public Star repositories for English terms.

    ``terms`` may be a string or a sequence of strings.  A score combines
    exact repository-name matches, description matches, and inverse document
    frequency.  The result shape intentionally matches ``guide_actions`` so
    callers can merge both evidence sources before generation.
    """
    folder = _folder(scope)
    if folder is None or not (folder / "state.sqlite3").is_file():
        return []
    if isinstance(terms, str):
        terms = [terms]
    query_tokens = []
    phrases = []
    for term in terms or ():
        if not isinstance(term, str):
            continue
        clean = " ".join(term.strip().split())
        if not clean:
            continue
        phrases.append(clean.lower())
        query_tokens.extend(_tokens(clean))
    query_tokens = list(dict.fromkeys(query_tokens))
    if not query_tokens:
        return []
    try:
        database_uri = (folder / "state.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(database_uri, uri=True)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(stars)")}
            if not columns:
                return []
            description_expr = "description" if "description" in columns else "''"
            rows = db.execute(
                f"""SELECT repo_id,full_name,url,{description_expr},private,active
                    FROM stars WHERE active=1 AND private=0"""
            ).fetchall()
            cached = _cached_descriptions(db)
    except sqlite3.Error:
        return []

    corpus = []
    for repo_id, full_name, url, description, private, active in rows:
        description = description or cached.get(repo_id, "")
        name_tokens = _tokens(full_name.replace("/", " "))
        description_tokens = _tokens(description)
        all_tokens = set(name_tokens + description_tokens)
        corpus.append(
            {
                "repo_id": repo_id,
                "full_name": full_name,
                "url": url,
                "description": description,
                "name_tokens": name_tokens,
                "description_tokens": description_tokens,
                "all_tokens": all_tokens,
            }
        )
    if not corpus:
        return []

    document_frequency = Counter(
        token for row in corpus for token in row["all_tokens"]
    )
    document_count = len(corpus)
    scored = []
    for row in corpus:
        # A repository name alone can identify a project but cannot support a
        # capability answer.  Leave description-less rows to Karakeep's normal
        # search, where its page content may provide evidence.
        if not row["description"].strip():
            continue
        name = row["full_name"].lower()
        description = row["description"].lower()
        score = 0.0
        for token in query_tokens:
            if token in row["name_tokens"]:
                score += 8.0
            elif any(part == token for part in row["name_tokens"]):
                score += 6.0
            if token in row["description_tokens"]:
                score += 2.5
            elif token in description:
                score += 0.5
            if token in row["all_tokens"]:
                score += math.log((document_count + 1) / (document_frequency[token] + 1))
        for phrase in phrases:
            if phrase in name:
                score += 10.0
            elif phrase in description:
                score += 2.0
        if score <= 0:
            continue
        scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1]["full_name"].lower()))
    if scored:
        # Keep only candidates close to the best direct match.  A broad token
        # such as ``AI`` or ``GitHub`` must not pull a generic toolkit into a
        # focused capability answer merely because it appears in the summary.
        floor = scored[0][0] * 0.55
        scored = [item for item in scored if item[0] >= floor]
    return [
        {
            "title": row["full_name"],
            "url": row["url"],
            "excerpt": " ".join(row["description"].split())[:800],
        }
        for _, row in scored[: max(0, min(limit, 20))]
    ]

