"""
Clean a GitHub repository dataset before semantic or model-based analysis.

The script applies a small set of conservative, generic checks and then detects
near-duplicate repositories from README text. It is intended for research
corpora collected from GitHub, not for any particular topic.

Expected inputs
---------------
1) METADATA_CSV: one row per repository. Required columns:
   - full_name        e.g. owner/repository
   Optional columns used when available:
   - owner_login
   - archived
   - forks_count
   - created_at

2) README_JSONL: one JSON object per line. Required key:
   - full_name
   Expected keys:
   - readme_text
   - readme_status

Outputs
-------
- github_repos_cleaned.csv            repositories that remain after cleaning
- github_repos_cleaning_audit.csv     every repository + exclusion reason
- github_repos_similarity.csv         similar README pairs above report floor
- github_repos_collapse_decisions.csv duplicate groups and selected survivor
- github_cleaning_summary.csv         counts for each stage

Edit the CONFIGURATION section below, then run:

    python clean_github_repos.py
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
from tqdm import tqdm


# =============================================================================
# CONFIGURATION
# =============================================================================

METADATA_CSV = Path("data/github_repos.csv")
README_JSONL = Path("data/github_readmes.jsonl")
OUTPUT_DIR = Path("outputs")

# Generic rules. Conservative defaults: only remove cases that are usually
# structural noise. Archived repositories are kept unless explicitly disabled.
REMOVE_ARCHIVED = False
REMOVE_NO_USABLE_README = True
REMOVE_PERSONAL_PROFILES = True
REMOVE_CONTENT_LISTS = True

# Optional name-based exclusions. Leave empty for the most conservative setup.
# Example: [r"^awesome[-_]", r"paper[-_]?list"]
NAME_EXCLUSION_PATTERNS: list[str] = []

# README statuses counted as successfully fetched.
USABLE_README_STATUSES = {"ok", "ok_via_download_url"}

# Near-duplicate settings.
SHINGLE_K = 8
SIZE_RATIO_WINDOW = 0.80
SIMILARITY_REPORT_FLOOR = 0.30
COLLAPSE_THRESHOLD = 0.99
SAME_NAME_THRESHOLD = 0.90


# =============================================================================
# GENERIC EXCLUSION RULES
# =============================================================================

PROFILE_SIGNALS = re.compile(
    r"github-readme-stats|readme-typing-svg|streak-stats\.demolab|top-langs|"
    r"profile-summary-card|github-profile-trophy|"
    r"i'?m currently working on|currently learning|reach me at|ask me about|"
    r"socials?:|connect with me|about me\b|hi[, ]*(there)?[! ]*👋|"
    r"special ✨ repository because",
    re.IGNORECASE,
)

# Used only to recognise paper/reference collections. These are not topic terms.
PAPER_DOMAINS = re.compile(
    r"arxiv\.org|openreview\.net|aclanthology\.org|ieeexplore\.ieee\.org|"
    r"doi\.org|semanticscholar\.org|paperswithcode\.com|dl\.acm\.org",
    re.IGNORECASE,
)

CODE_BLOCK = re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", re.DOTALL)
BULLET_WITH_LINK = re.compile(
    r"^\s*(?:[-*+]|\d+\.)\s+.*\[[^\[\]]*?\]\(https?://[^)]+\).*$",
    re.MULTILINE,
)
TABLE_ROW_WITH_LINK = re.compile(
    r"^\s*\|.*\[[^\[\]]*?\]\(https?://[^)]+\).*\|\s*$",
    re.MULTILINE,
)
ANY_LINK = re.compile(
    r'\[[^\[\]]*?\]\(https?://[^)]+\)|<a\s[^>]*href=["\']https?://[^"\']+["\'][^>]*>',
    re.IGNORECASE,
)
BARE_URL = re.compile(r'(?<!\]\()(?<!href=")https?://\S+', re.IGNORECASE)

MEGA_AGGREGATOR_LINK_THRESHOLD = 500
PAPER_LIST_HIGH_THRESHOLD = 100
PAPER_LIST_LOW_THRESHOLD = 10
PAPER_LINK_DENSITY_THRESHOLD = 2.65  # links per 1,000 characters
LINK_LINE_SHARE_THRESHOLD = 50.0     # percent


def is_archived(row: pd.Series) -> bool:
    value = row.get("archived")
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value) if pd.notna(value) else False


def is_personal_profile(full_name: str, text: str) -> bool:
    """Detect GitHub profile README repositories conservatively.

    GitHub profile repositories usually have owner == repository name. That
    condition alone is not enough, because organisations may use the same naming
    pattern. A profile-style text marker is therefore also required.
    """
    full_name = str(full_name)
    if "/" not in full_name:
        return False
    owner, repo = full_name.split("/", 1)
    return owner.strip().lower() == repo.strip().lower() and bool(PROFILE_SIGNALS.search(text))


def has_non_citation_code_block(text: str) -> bool:
    for block in CODE_BLOCK.findall(text):
        lower = block.lower()
        if (
            "@inproceedings" not in lower
            and "@article" not in lower
            and "@misc" not in lower
            and len(block.strip()) > 10
        ):
            return True
    return False


def pct_link_lines(text: str) -> float:
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        return 0.0
    n_link_lines = len(BULLET_WITH_LINK.findall(text)) + len(TABLE_ROW_WITH_LINK.findall(text))
    return n_link_lines / len(lines) * 100


def total_any_links(text: str) -> int:
    return len(ANY_LINK.findall(text)) + len(BARE_URL.findall(text))


def is_content_list(text: str) -> bool:
    """Detect obvious paper/reference/link collections.

    The thresholds are intentionally conservative. A repository with many links
    is not automatically a list: real projects often contain badges, citations,
    demos, and related work.
    """
    paper_links = len(PAPER_DOMAINS.findall(text))

    if paper_links >= PAPER_LIST_HIGH_THRESHOLD:
        return True

    if PAPER_LIST_LOW_THRESHOLD <= paper_links < PAPER_LIST_HIGH_THRESHOLD:
        density = paper_links / (len(text) / 1000) if text else 0.0
        link_line_share = pct_link_lines(text)
        if density > PAPER_LINK_DENSITY_THRESHOLD or link_line_share > LINK_LINE_SHARE_THRESHOLD:
            return not has_non_citation_code_block(text)

    if total_any_links(text) >= MEGA_AGGREGATOR_LINK_THRESHOLD:
        return True

    return False


def matches_name_exclusion(full_name: str) -> bool:
    if not NAME_EXCLUSION_PATTERNS:
        return False
    name = str(full_name).split("/")[-1]
    return any(re.search(pattern, name, flags=re.IGNORECASE) for pattern in NAME_EXCLUSION_PATTERNS)


def classify(row: pd.Series) -> str:
    """Return the first generic exclusion rule that fires, or 'kept'."""
    full_name = str(row.get("full_name", ""))

    if REMOVE_ARCHIVED and is_archived(row):
        return "archived"

    if NAME_EXCLUSION_PATTERNS and matches_name_exclusion(full_name):
        return "name_pattern"

    if REMOVE_NO_USABLE_README and row.get("readme_status", "") not in USABLE_README_STATUSES:
        return "no_usable_readme"

    text = row.get("readme_text", "")
    if pd.isna(text):
        text = ""
    text = str(text)

    if REMOVE_PERSONAL_PROFILES and is_personal_profile(full_name, text):
        return "personal_profile"

    if REMOVE_CONTENT_LISTS and is_content_list(text):
        return "content_list"

    return "kept"


# =============================================================================
# NEAR-DUPLICATE DETECTION
# =============================================================================


def shingles(text: str, k: int = SHINGLE_K) -> set[str]:
    normalized = " ".join(str(text).split()).lower()
    if len(normalized) < k:
        return set()
    return {normalized[i : i + k] for i in range(len(normalized) - k + 1)}


def jaccard(shingle_map: dict[str, set[str]], a: str, b: str) -> float | None:
    if a not in shingle_map or b not in shingle_map:
        return None
    sa, sb = shingle_map[a], shingle_map[b]
    if not sa or not sb:
        return None
    return len(sa & sb) / len(sa | sb)


def similarity_pairs(df: pd.DataFrame) -> pd.DataFrame:
    """Return similar README pairs at or above SIMILARITY_REPORT_FLOOR."""
    full_names = df["full_name"].tolist()

    if "owner_login" in df.columns:
        owner_map = dict(zip(df["full_name"], df["owner_login"]))
    else:
        owner_map = {name: str(name).split("/", 1)[0] if "/" in str(name) else "" for name in full_names}

    print("Building README shingle sets...")
    shingle_map = {
        name: shingles(text)
        for name, text in zip(full_names, df["readme_text"])
    }

    rows: list[dict] = []

    def record(a: str, b: str, same_owner: bool, sim: float) -> None:
        if sim >= SIMILARITY_REPORT_FLOOR:
            rows.append(
                {
                    "full_name_a": a,
                    "full_name_b": b,
                    "same_owner": same_owner,
                    "similarity": sim,
                }
            )

    # Same-owner repositories: compare exhaustively within each owner.
    by_owner: dict[str, list[str]] = {}
    for name in full_names:
        owner = owner_map.get(name, "")
        if owner:
            by_owner.setdefault(owner, []).append(name)

    for names in by_owner.values():
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                sim = jaccard(shingle_map, names[i], names[j])
                if sim is not None:
                    record(names[i], names[j], True, sim)

    # Different owners: compare only pairs that could mathematically reach the
    # required Jaccard range based on shingle-set size.
    sizes = {name: len(shingle_map[name]) for name in full_names}
    ordered = sorted((name for name in full_names if sizes[name] > 0), key=lambda n: sizes[n])

    print(f"Comparing {len(ordered)} repositories for near-duplicates...")
    for i in tqdm(range(len(ordered)), mininterval=5):
        a = ordered[i]
        owner_a = owner_map.get(a, "")
        max_allowed = sizes[a] / SIZE_RATIO_WINDOW

        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            if sizes[b] > max_allowed:
                break
            if owner_a and owner_a == owner_map.get(b, ""):
                continue
            sim = jaccard(shingle_map, a, b)
            if sim is not None:
                record(a, b, False, sim)

    return pd.DataFrame(rows)


class UnionFind:
    """Small disjoint-set implementation for duplicate groups."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def repo_name(full_name: str) -> str:
    return str(full_name).split("/")[-1].lower()


def collapse_decisions(similar_pairs: pd.DataFrame, kept_df: pd.DataFrame) -> pd.DataFrame:
    """Group near-duplicates and choose one repository to retain.

    Collapse when:
    - README Jaccard similarity >= COLLAPSE_THRESHOLD, or
    - similarity >= SAME_NAME_THRESHOLD and repository names are identical.

    Within each duplicate group, prefer the repository with more forks. If forks
    tie or are missing, prefer the earlier repository by created_at.
    """
    if similar_pairs.empty:
        return pd.DataFrame(
            columns=[
                "full_name_dropped",
                "full_name_kept",
                "group_size",
                "decided_by",
                "dropped_forks_count",
                "kept_forks_count",
            ]
        )

    rule_a = similar_pairs["similarity"] >= COLLAPSE_THRESHOLD
    same_name = (
        similar_pairs["full_name_a"].apply(repo_name)
        == similar_pairs["full_name_b"].apply(repo_name)
    )
    rule_b = (similar_pairs["similarity"] >= SAME_NAME_THRESHOLD) & same_name
    high = similar_pairs[rule_a | rule_b]

    if high.empty:
        return pd.DataFrame(
            columns=[
                "full_name_dropped",
                "full_name_kept",
                "group_size",
                "decided_by",
                "dropped_forks_count",
                "kept_forks_count",
            ]
        )

    forks_series = kept_df["forks_count"] if "forks_count" in kept_df.columns else pd.Series(index=kept_df.index, dtype=float)
    forks_map = dict(zip(kept_df["full_name"], forks_series))

    if "created_at" in kept_df.columns:
        created_series = pd.to_datetime(kept_df["created_at"], errors="coerce", utc=True)
    else:
        created_series = pd.Series(pd.NaT, index=kept_df.index)
    created_map = dict(zip(kept_df["full_name"], created_series))

    uf = UnionFind()
    for a, b in zip(high["full_name_a"], high["full_name_b"]):
        uf.union(a, b)

    groups: dict[str, list[str]] = {}
    for name in set(high["full_name_a"]) | set(high["full_name_b"]):
        groups.setdefault(uf.find(name), []).append(name)

    decisions: list[dict] = []
    max_ts = pd.Timestamp.max.tz_localize("UTC")

    for members in groups.values():
        def sort_key(name: str):
            forks = forks_map.get(name)
            created = created_map.get(name)
            fork_rank = -float(forks) if pd.notna(forks) else float("inf")
            created_rank = created if pd.notna(created) else max_ts
            return (fork_rank, created_rank)

        ranked = sorted(members, key=sort_key)
        keeper = ranked[0]

        for dropped in ranked[1:]:
            dropped_forks = forks_map.get(dropped)
            kept_forks = forks_map.get(keeper)
            decided_by = "created_at_tiebreak" if dropped_forks == kept_forks else "forks_count"
            decisions.append(
                {
                    "full_name_dropped": dropped,
                    "full_name_kept": keeper,
                    "group_size": len(members),
                    "decided_by": decided_by,
                    "dropped_forks_count": dropped_forks,
                    "kept_forks_count": kept_forks,
                }
            )

    return pd.DataFrame(decisions)


# =============================================================================
# INPUT / OUTPUT
# =============================================================================


def load_data() -> pd.DataFrame:
    if not METADATA_CSV.exists():
        raise FileNotFoundError(f"Metadata file not found: {METADATA_CSV}")
    if not README_JSONL.exists():
        raise FileNotFoundError(f"README file not found: {README_JSONL}")

    readmes: dict[str, dict] = {}
    with README_JSONL.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            if "full_name" in record:
                readmes[record["full_name"]] = record

    df = pd.read_csv(METADATA_CSV)
    if "full_name" not in df.columns:
        raise ValueError("METADATA_CSV must contain a 'full_name' column.")

    df["readme_text"] = df["full_name"].map(
        lambda name: (readmes.get(name) or {}).get("readme_text", "")
    )
    df["readme_status"] = df["full_name"].map(
        lambda name: (readmes.get(name) or {}).get("readme_status", "missing")
    )
    df["readme_length"] = df["readme_text"].fillna("").astype(str).str.len()

    return df


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    audit_path = OUTPUT_DIR / "github_repos_cleaning_audit.csv"
    similarity_path = OUTPUT_DIR / "github_repos_similarity.csv"
    decisions_path = OUTPUT_DIR / "github_repos_collapse_decisions.csv"
    cleaned_path = OUTPUT_DIR / "github_repos_cleaned.csv"
    summary_path = OUTPUT_DIR / "github_cleaning_summary.csv"

    df = load_data()
    print(f"Loaded {len(df)} repositories")

    # 1) Generic rule-based cleaning
    df["exclusion_rule"] = df.apply(classify, axis=1)
    df.to_csv(audit_path, index=False)

    counts = df["exclusion_rule"].value_counts()
    kept = df[df["exclusion_rule"] == "kept"].drop(columns=["exclusion_rule"]).copy()
    print("\nRule-based cleaning:")
    print(counts.to_string())

    # 2) Near-duplicate detection
    kept = kept.dropna(subset=["readme_text"])
    similar_pairs = similarity_pairs(kept)
    similar_pairs.to_csv(similarity_path, index=False)

    decisions = collapse_decisions(similar_pairs, kept)
    decisions.to_csv(decisions_path, index=False)

    dropped = set(decisions["full_name_dropped"]) if not decisions.empty else set()
    cleaned = kept[~kept["full_name"].isin(dropped)].copy()
    cleaned.to_csv(cleaned_path, index=False)

    # 3) Summary
    summary_rows = [{"metric": "input_records", "value": len(df)}]
    summary_rows.extend(
        {"metric": f"excluded_{rule}", "value": int(n)}
        for rule, n in counts.items()
        if rule != "kept"
    )
    summary_rows.extend(
        [
            {"metric": "survived_rules", "value": len(kept)},
            {"metric": "collapsed_duplicates", "value": len(dropped)},
            {"metric": "final_records", "value": len(cleaned)},
        ]
    )
    pd.DataFrame(summary_rows).to_csv(summary_path, index=False)

    print(f"\nFinal dataset: {len(cleaned)} repositories")
    print(f"Saved to: {cleaned_path}")


if __name__ == "__main__":
    main()
