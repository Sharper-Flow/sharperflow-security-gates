# Sharper Flow Security Gates

Reusable, low-cost CI security gates **and the org CI standard** for Sharper Flow
repositories.

The CI contract every Sharper Flow app conforms to is defined in
**[`docs/ci-standard.md`](docs/ci-standard.md)**. This repo is the source of truth
for that standard: the reusable workflows, the shared setup composites, and the
org branch-protection ruleset all live here.

## Targets

- Python API repositories (PokeEdge backend).
- JavaScript/TypeScript web repositories (PokeEdge Web).

## Gates included

| Area | Tool | Purpose |
|---|---|---|
| SAST | Semgrep CE | Python/FastAPI (or JS/TS) security rules + repo custom rules; Python gate also ships bounded FastAPI taint rules for direct request input → process/network sinks |
| Python security lint | Bandit | High-severity/high-confidence Python AST checks |
| Dependencies | OSV Scanner | Known vulnerabilities from lockfiles |
| Secrets | Gitleaks CLI | Hardcoded secret detection without GitHub Secret Protection |
| Filesystem/container | Trivy | CVEs, IaC misconfig, secrets, image deploy gate |

The security gate is **permanent and required** under the standard — not a pilot.
Apps invoke it as a job inside their CI workflow and require only the single
`Sharperflow CI Gate` summary check (see the standard). Each Python or
JavaScript gate runs its scanners serially in one `Security scan` job to reduce
per-job minute rounding. A scanner failure fails the job without preventing
independent later scanners from running.

The packaged FastAPI taint rules are intentionally narrow: Semgrep CE tracks these
flows intraprocedurally, so the gate does **not** claim full cross-function or
cross-file dataflow coverage. Opengrep remains advisory/revisit rather than a
required gate.

## Reusable workflows

Pin with a full commit SHA plus a `# vX.Y.Z` version comment (see
[Pin policy](docs/ci-standard.md#5-pin-policy-lbp-supply-chain)). The dependency
updater — Renovate or Dependabot, one per ecosystem per repo (see
[Dependency updates](docs/ci-standard.md#dependency-updates-renovate-or-dependabot))
— maintains both.

```yaml
jobs:
  security:
    uses: Sharper-Flow/sharperflow-security-gates/.github/workflows/python-security-gate.yml@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
    permissions:
      contents: read
    with:
      python-version: "3.13"
      scan-paths: "api services clients models core common repositories integrations utils"
      lockfile-path: "uv.lock"
```

Both source gates accept an optional `runner` string for the scan job's runner
label. Omitted or empty values use `ubuntu-latest`.

**PR diff scanning:** both source gates accept `scan-mode` (`auto` by default).
On `pull_request` and `merge_group` runs the gate scans only the PR diff, so
PRs stop failing on findings already on the target branch. Push, schedule, and
workflow_dispatch runs always scan the full tree. A scheduled job that must
rescan everything passes `scan-mode: "full"`:

```yaml
  security-full:
    uses: Sharper-Flow/sharperflow-security-gates/.github/workflows/python-security-gate.yml@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
    permissions:
      contents: read
    with:
      scan-mode: "full"   # keep findings already on main visible
      lockfile-path: "uv.lock"
```

JavaScript/TypeScript:

```yaml
permissions: {}

jobs:
  security:
    uses: Sharper-Flow/sharperflow-security-gates/.github/workflows/javascript-security-gate.yml@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
    permissions:
      contents: read
    with:
      scan-paths: "src scripts infra"
      lockfile-path: "bun.lock"
```

Container image gate (deploy-time):

```yaml
jobs:
  image-security:
    uses: Sharper-Flow/sharperflow-security-gates/.github/workflows/container-security-gate.yml@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
    with:
      image-ref: "ghcr.io/OWNER/IMAGE:${{ github.sha }}"
```

### PR secret scan in an existing job

The Gitleaks composite scans the caller checkout without another job. Use it
when a PR-only secret scan is needed; it does not replace the required source
gate. Check out with `fetch-depth: 0` first. Replace `<full-release-sha>` with
the full SHA of a release that contains this action and its version comment:

```yaml
- uses: actions/checkout@df4cb1c069e1874edd31b4311f1884172cec0e10 # v6
  with:
    fetch-depth: 0
- if: github.event_name == 'pull_request'
  uses: Sharper-Flow/sharperflow-security-gates/.github/actions/gitleaks@<full-release-sha> # vX.Y.Z
```

The action accepts `scan-mode` (default `auto`), `gitleaks-image` (default
`zricethezav/gitleaks:v8.30.0`) and `gitleaks-config` (default empty). It uses
the same fail-closed range and scan scripts as the source gates. An unresolved
base, or a checkout other than the pull-request or merge-queue event's commit,
falls back to full history.
A shallow checkout or an empty or unscannable diff fails closed.
See the [example](examples/gitleaks-pr-step.md) and
[standard](docs/ci-standard.md#pr-only-secret-scanning-in-an-existing-job).

## Shared setup composites

Setup is defined once and consumed cross-repo (never copy-pasted):

```yaml
- uses: Sharper-Flow/sharperflow-security-gates/.github/actions/setup-python-uv@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
  with:
    python-version: "3.13"
    # Lightweight lane: repo-owned group names; install only what this job needs.
    sync-args: "--only-group lint --frozen"

- uses: Sharper-Flow/sharperflow-security-gates/.github/actions/setup-python-uv@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
  with:
    python-version: "3.13"
    # Full test/build lane: broad install is explicit, not implicit.
    sync-args: "--all-groups --frozen"

- uses: Sharper-Flow/sharperflow-security-gates/.github/actions/setup-python-uv@4606d0547f41ea7edacfd40ff90c7b71d3449e3f  # v0.4.0
  with:
    python-version: "3.13"
    # Setup-only lane: install Python + uv, restore cache, skip dependency sync.
    sync-enabled: "false"
```

`sync-args` keeps the compatibility default `--all-groups`; new workflows should
set explicit repo-owned groups and use `--frozen` for CI determinism.

| Composite | Path |
|---|---|
| Python + uv | `.github/actions/setup-python-uv` |
| Bun + Node | `.github/actions/setup-bun-node` |
| Trivy executable | `.github/actions/setup-trivy` |
| Gitleaks scan | `.github/actions/gitleaks` |

When `bun-version` is omitted, setup-bun reads the caller's `packageManager`
field; an explicit pinned version takes precedence. Pinned Bun executables use
the upstream executable cache, separate from the Bun dependency cache. The
Trivy composite installs v0.70.0 with the upstream executable cache; the
JavaScript security gate uses the same composite for its filesystem scan and
optional SBOM.

## Branch protection (org ruleset)

Protection is applied once as an org-level Ruleset, not per-repo by hand:
`rulesets/sharperflow-app-protection.json` + `scripts/apply-ruleset.sh`. Required
check = `Sharperflow CI Gate` only; **non-strict + squash-only** (PRs merge serially
via native auto-merge; no branch-up-to-date churn — see
[Merge serialization](docs/ci-standard.md#merge-serialization-strict-off-squash-only-auto-merge));
enforced for admins; no required human review. **Precondition:** every targeted repo
must have `allow_squash_merge: true` before applying, or all merges block. See the
[standard](docs/ci-standard.md#6-branch-protection-org-rulesets).

> **Release automation:** the default is **tag-only** — semantic-release pushes a
> tag, not a commit to the default branch, so the ruleset keeps `bypass_actors: []`
> (no bypass).
> Apply with `scripts/apply-ruleset.sh --no-release-bypass`. A ruleset bypass
> (`--bypass-app-id <App ID>`) is an **escape hatch** only for repos that must push
> release commits to `main`. See
> [Release automation](docs/ci-standard.md#release-automation).

## Design posture

- Fail only on high-signal issues by default.
- Prefer repo-owned config over hosted dashboards.
- No paid GitHub Advanced Security dependency. No SonarCloud LOC usage.
- Pin org `uses:` by SHA + version comment.

See **[`docs/ci-standard.md`](docs/ci-standard.md)** for the full contract and the
[conformance checklist](docs/ci-standard.md#conformance-checklist-for-an-app-repo).
