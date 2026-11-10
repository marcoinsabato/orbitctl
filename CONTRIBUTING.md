# Contributing

Thanks for looking. orbit is small on purpose; this file says how to keep it
that way.

## Setup

```bash
git clone https://github.com/marcoinsabato/orbitctl && cd orbitctl
python3 -m venv .venv
.venv/bin/pip install -e '.[ui]'
```

To use your checkout on a real project, point a project at it:

```bash
cd ~/my-server && ~/orbitctl/.venv/bin/orbit plan --all
```

Every command ships the engine from your checkout to the server.
- `plan` and the commands that read accept uncommitted changes.
- `apply` refuses to start while the engine has uncommitted changes, just like
  the project. What runs on a server is always a commit.

## Tests

```bash
python3 -m unittest              # standard library only: the dashboard's tests are skipped
.venv/bin/python -m unittest     # with Textual: all of them
```

The tests need no server. They run against a fake project in `tests/fixture/`,
and cover these areas:
- reading `site.env` and `server.env`;
- the files generated for each site;
- restricted SSH keys;
- `.env` handling;
- the DNS providers, with a fake `urlopen`;
- the shipped archive;
- the dashboard, with Textual's pilot.

If you change a generated file, the test with the expected output must change
too. On a real server, `orbit plan --all` must then show only the differences
you meant.

CI runs the tests on Python 3.11 to 3.14, `shellcheck` on `bootstrap.sh` and
the deploy templates, and a package build.

## Rules

- **Standard library only.** orbit runs on the server with Ubuntu's Python
  (3.12 on 24.04), with nothing installed. The one exception is Textual, for
  `orbit ui`, as the optional `ui` extra; only `tui.py` imports it. Please
  open an issue before proposing a new dependency.
- **Python 3.11+** on the operator's computer: no syntax newer than 3.11, such
  as PEP 701 f-strings with nested quotes of the same kind.
- **Errors say what to do.** Raise `SrvError(message, hint)`; the hint is
  printed as `how to fix: ...`. Prefer a hint that is a command the user can
  run.
- **Commands that read have `--json`.** Keep the JSON stable: scripts and
  agents depend on it.
- **No interactive questions** except for secrets and explicit confirmations,
  and every confirmation can be skipped with `--yes`.
- **Secrets never pass through arguments or output.** Values come from stdin
  or `getpass`. The JSON and the text output contain names, never values.
- **Destructive commands need `--yes`.** Without it, show what would happen.
- **Fixtures use reserved names only**: `example.com`, `example.org`,
  `example.net` and the `.test` top-level domain (RFC 2606), and IP addresses
  from `192.0.2.0/24`, `198.51.100.0/24` and `203.0.113.0/24` (RFC 5737).
- **English** for code, messages, comments and documentation.
- **Documentation:** a change of behavior updates `docs/` in the same commit.

## Adding a DNS provider

A provider is a class in `src/orbitctl/dns.py`:

```python
class ExampleProvider(Provider):
    name = "example"                       # DNS_PROVIDER=example in server.env
    label = "Example DNS"
    KEYS = ("EXAMPLE_API_TOKEN",)          # asked by orbit dns init, saved in ~/.config/srv/example.env
    KEYS_HELP = "A token from https://dns.example.com/account/tokens, with zone edit rights"

    def zones(self) -> list[str]: ...
    def records(self, zone, sub=None, ftype=None) -> list[dict]: ...
    def create(self, zone, sub, ftype, target, ttl) -> None: ...
    def update(self, record, changes) -> None: ...   # changes: "target" and/or "ttl"
    def delete(self, record) -> None: ...
    def commit(self, zones) -> None: ...             # nothing to do if changes are live at once


PROVIDERS = {"ovh": OvhProvider, "example": ExampleProvider}
```

`records()` returns dicts with `name` (the full name), `zone`, `id`, `type`,
`target` and `ttl`. `sub` is the name relative to the zone, and `""` means
the zone's apex. Use `self.urlopen` for HTTP, so the tests can replace it.
Add tests next to the OVH ones in `tests/test_orbit.py`, and a section in
`docs/dns.md`.

## Commits

Small commits with a prefix: `feat:`, `fix:`, `refactor:`, `docs:`, `test:`,
`chore:`. Explain the *why* in the body when it isn't obvious.

## Releases

1. Bump `__version__` in `src/orbitctl/__init__.py` and commit.
2. Tag and push: `git tag v0.2.0 && git push origin main v0.2.0`.
3. The `Release` workflow checks that the tag matches the version, runs the
   tests, publishes to PyPI with trusted publishing (no token in the
   repository) and creates the GitHub release with the built files.
