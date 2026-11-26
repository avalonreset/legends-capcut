# Contributing

Read `docs/AGENT-RECIPE.md` and `docs/CAPCUT-928-INTERNALS.md` first. Keep one registered router skill (`skills/cto-legends/SKILL.md`, a byte-exact copy pinned by `docs/router-provenance.json`), zero mandatory third-party pip dependencies, private media and project files outside the repository, and CapCut format claims tied to drafts you have opened and verified in CapCut Desktop.

## Development setup

Python 3.11 or newer is required.

```sh
git clone https://github.com/avalonreset/legends-capcut.git
cd legends-capcut
python -m pip install -e ".[test,beats]"
```

## Validation checks

Run the verification suite before opening a pull request:

```sh
python -m pytest tests -v
python scripts/check_release.py --root .
```

Add hermetic tests for new compiler fields, patcher operations, validator rules and safety guards. Tests must use synthetic media generated in a temporary folder and must never touch a real CapCut drafts folder or the network.

Use plain language without em dashes or en dashes, and keep LF line endings everywhere.
