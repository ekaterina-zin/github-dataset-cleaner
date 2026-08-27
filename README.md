# GitHub Research Cleaner

A small, configurable script for cleaning GitHub repository datasets before semantic, statistical, or model-based analysis.

The repository grew out of a research pipeline that used GitHub search results as data. The initial search produced a large amount of structural noise: profile repositories, reference lists, missing README content, and multiple repositories containing effectively the same project. The purpose of this script is to remove or flag those cases before more expensive or interpretive analysis begins.

The cleaner is deliberately conservative. It is not intended to decide whether a repository is relevant to a particular research topic. Topic-specific filtering belongs in the research project that uses the cleaner.

## What it does

The script currently provides four generic cleaning components:

1. **Missing README handling**  
   Repositories without usable README content can be excluded before text-based analysis.

2. **Personal profile detection**  
   GitHub profile README repositories are identified using both the `owner == repository name` convention and profile-style text markers. Requiring both conditions reduces the risk of removing legitimate organisation repositories.

3. **Reference and link-list detection**  
   Obvious paper collections and very large link aggregators can be removed using conservative link-count and link-density rules. The thresholds are intentionally high because real software projects may also contain many citations, badges, demos, and related-work links.

4. **Near-duplicate detection and collapse**  
   README documents are compared using Jaccard similarity over character shingles. Highly similar repositories are grouped, and one repository is retained from each duplicate group.

The script also produces an **audit file** that records the exclusion reason for every input repository, plus separate files for similarity pairs, duplicate-collapse decisions, and summary counts.

## What it does not do

The cleaner does not determine whether a repository belongs to a research topic or whether the project is scientifically meaningful, functional, maintained, or high quality.

For example, rules such as:

- requiring a particular keyword;
- excluding a domain-specific false positive;
- identifying a particular technology;
- making semantic relevance judgements;

should remain in the research-specific pipeline rather than being added to this generic cleaner.

This separation is intentional: **structural cleaning** should be reusable, while **research-specific filtering** should remain explicit in the study that uses it.

## Pipeline

```text
GitHub repository metadata + README text
                 ↓
       generic rule-based checks
                 ↓
         cleaning audit trail
                 ↓
        README similarity search
                 ↓
       near-duplicate grouping
                 ↓
          cleaned dataset
```

## Files

```text
github-dataset-cleaner/
├── clean_github_repos.py
├── README.md
└── .gitignore
```

`clean_github_repos.py` contains the full cleaning pipeline. The configuration section at the top of the file controls input paths, which generic rules are enabled, and the similarity thresholds.

## Input

The script expects two files.

### Repository metadata

A CSV with one row per repository:

```text
data/github_repos.csv
```

The only required column is:

- `full_name` — repository identifier in `owner/repository` format.

The following columns are optional but used when available:

- `owner_login`
- `archived`
- `forks_count`
- `created_at`

### README data

A JSONL file:

```text
data/github_readmes.jsonl
```

Each line should contain a repository record with:

```json
{
  "full_name": "owner/repository",
  "readme_text": "...",
  "readme_status": "ok"
}
```

By default, `ok` and `ok_via_download_url` are treated as successful README fetches.

## Configuration

The main settings are grouped at the top of `clean_github_repos.py`.

```python
REMOVE_ARCHIVED = False
REMOVE_NO_USABLE_README = True
REMOVE_PERSONAL_PROFILES = True
REMOVE_CONTENT_LISTS = True
```

Archived repositories are retained by default because being archived does not make a project irrelevant to research. They can be excluded if the design of a particular study requires it.

Optional repository-name exclusions can also be supplied:

```python
NAME_EXCLUSION_PATTERNS = [
    r"^awesome[-_]",
    r"paper[-_]?list",
]
```

The default is an empty list because name-based exclusions are more dependent on the research corpus.

Near-duplicate behaviour is controlled separately:

```python
SHINGLE_K = 8
SIZE_RATIO_WINDOW = 0.80
SIMILARITY_REPORT_FLOOR = 0.30
COLLAPSE_THRESHOLD = 0.99
SAME_NAME_THRESHOLD = 0.90
```

## Running the cleaner

Create and activate a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate
```

Install the dependencies:

```bash
pip install pandas tqdm
```

Place the input files at the paths specified in the configuration section and run:

```bash
python clean_github_repos.py
```

## Outputs

The script writes the following files to `outputs/`:

- `github_repos_cleaned.csv` — repositories retained after cleaning;
- `github_repos_cleaning_audit.csv` — every input repository and its exclusion rule;
- `github_repos_similarity.csv` — README pairs above the similarity reporting threshold;
- `github_repos_collapse_decisions.csv` — duplicate groups and the repository retained from each group;
- `github_cleaning_summary.csv` — counts at each cleaning stage.

Keeping these files separate makes the cleaning process inspectable. A repository is not simply removed: the reason for exclusion and the duplicate decisions remain available for review.

## Near-duplicate detection

The duplicate stage compares full README text rather than short repository descriptions.

README text is normalised and represented as overlapping character shingles. Jaccard similarity is then computed between candidate pairs. This is useful for detecting repositories that reproduce the same project under different accounts while remaining sensitive to large changes in the document.

The current collapse rules are deliberately strict:

- similarity of at least `0.99`; or
- similarity of at least `0.90` when the repository names are identical.

Duplicate pairs are converted into connected groups. Within each group, the script prefers the repository with the largest fork count; if that does not distinguish them, it prefers the earlier repository by creation date.

These thresholds are configurable and should be validated when the cleaner is applied to a substantially different corpus.

## Development status

**Work in progress.**

This repository is intended to evolve as it is applied to new GitHub research datasets. Existing rules may be revised, new generic checks may be added, and duplicate-detection methods may change as new failure modes are observed.

Changes should remain conservative and auditable. In particular, a new rule should only become part of the generic cleaner when it is useful across research topics; topic- or domain-specific exclusions should stay in the corresponding research repository.

The current version should therefore be treated as a transparent starting point rather than a finished or universal definition of how GitHub datasets must be cleaned.
