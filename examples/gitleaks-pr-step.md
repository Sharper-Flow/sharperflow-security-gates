# PR secret scan in an existing job

Check out the caller repository with full history, then invoke the composite on
pull requests. Replace `<full-release-sha>` and the version comment with a
released commit containing the action.

```yaml
steps:
  - uses: actions/checkout@df4cb1c069e1874edd31b4311f1884172cec0e10 # v6
    with:
      fetch-depth: 0
  - name: Scan pull-request secrets
    if: github.event_name == 'pull_request'
    uses: Sharper-Flow/sharperflow-security-gates/.github/actions/gitleaks@<full-release-sha> # vX.Y.Z
```

`scan-mode: auto` scans the pull-request merge-parent range. If the parents do
not resolve, or the checkout is not the pull-request merge commit, the action
scans full history instead. A shallow checkout or an empty or unscannable diff
fails closed. The optional `gitleaks-image` and `gitleaks-config` inputs
override the pinned image and caller-relative config. This step does not replace
the required source gate in the [CI standard](../docs/ci-standard.md#3-security-gate-permanent-and-required).
