# Vita recompilation kit

Read the project guide below. If present, also read `AGENTS.local.md`,
`.agents/memory/MEMORY.md` and relevant linked topics before using local
fixtures. Keep durable machine and workflow changes in those private notes.

@AGENTS.local.md

Start with the [kit guide](README.md) and its
[shared maintenance procedure](README.md#maintaining-shared-changes).
The integration branch is `main`. Games consume their own kit pin under
`third_party/recomp`. Check the runtime pin and game manifest too.

## Compatibility and ownership

- Keep translation and runtime code in [recomp](recomp), reusable setup
  and packaging in [tools](tools), and title-specific overrides in the
  owning game. Preserve existing manifest fields, command-line options,
  exit codes and defaults unless a migration is part of the task.
- Preserve guest register, flag, memory and control-flow semantics. Add a
  minimal regression case for translation fixes. Regenerate from inputs
  instead of hand-editing generated output. Track fallback counts and
  compare behavior with dynarmic when changing instruction semantics.
- Keep [aot_abi.h](recomp/runtime/aot_abi.h) aligned with Vita3K's
  `vita3k/cpu/include/cpu/aot_abi.h`. Bump `AOT_ABI_VERSION` in both for
  interface changes. Rebuild consumers and check stale module detection.
- Validate inputs before replacing files. Test interrupted setup, invalid
  inputs, fresh installs and upgrades in scratch folders. Protect existing
  saves, settings and installed content. Never log licence values.
- Prefix shared work by layer, for example `tools:`, `setup:`, `install:`
  or `ci:`. For game-specific work use `ss-delta:`, `utakata:`,
  `re-nova:` or `vekta-mercenary:`.

## Choose checks by change

Run relevant tests from the kit root with Python 3.12. For example,

```sh
python -I tools/tests/test_fleet_audit.py
python -I -m unittest discover -s .github/sync
```

- For installer and tool changes select the relevant [tool tests](tools/tests).
  Use synthetic fixtures first. Verify CLI and GUI paths where they share
  parsing or state. Check each affected platform and report untested ones.
- For generator work use the [synthetic smoke test](recomp/tests/smoke_module.py)
  with the release toolchain. With authorized local inputs, run
  [guarded comparisons](recomp/run-tests.ps1) with `-Root` set to the game
  and `-Modules` selected from its manifest. Point `-Vita3kBuild` at a
  dynarmic-enabled build. Retain time and memory limits.
- For [release workflow](.github/workflows/release-reusable.yml) edits,
  check caller inputs, platform subsets, artifact names, archive layout,
  executable bits, macOS symlinks, checksums and provenance. The reusable
  workflow revision may differ from the game's submodule pin.
- For sync changes test [the guard](.github/sync/guard.py), including
  divergence and stale refs. Prefer dry runs for authorized workflow tests.
  Use fleet status to distinguish missing local history from divergent pins.

## Commits and integration

- Inspect the working tree, index, active branch and remotes first. Preserve
  unrelated work. Review each staged diff and make focused local commits.
- Keep game data, firmware, licences, generated game code, saves, captures,
  logs, signing material, private notes and machine paths out of Git.
  Use isolated copies of saves for tests. Keep installer output private.
- Use the configured noreply identity. Check the outgoing range with the
  kit's `tools/leak-scan.py check <base>..HEAD` from the repository being
  scanned. Keep the pre-push hook enabled. Push only with explicit approval
  to the intended remote and branch. Never force-push shared branches.
- Games pin this repository independently. Verify the exact revision under
  test. Publish authorized shared commits before proposing parent pin
  updates. Keep parent edits, tags and releases within the requested scope.
- The [sync workflow](.github/workflows/sync-submodules.yml) can propose
  changes for ss-delta, utakata and Re:NOVA. Check Vekta separately. Inspect
  the resulting game branch, gitlink diff and checks before merging. Preserve
  game-specific commits when shared and game histories diverge.
- Report the tested revisions, platforms and remaining gaps. For docs-only
  changes, check links, commands against their implementations and
  `git diff --cached --check`. No gameplay run is needed for prose alone.
