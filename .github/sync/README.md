# Game dependency sync

The kit's main and Vita3K's games branches call sync-game.yml for each supported game.
Vita3K pins both the reusable workflow and its helper checkout to one kit commit.
Advance both references together when deploying a helper change.

Each source repository needs Actions contents write access for its codex/<game>
branches. SYNC_REPOS_TOKEN needs contents and pull requests write access on the
game repositories. Clones are public. Only the publish job receives write credentials.

Run Sync shared submodule to sibling games on the shared branch with dry_run enabled
to check the current candidates without changing refs. Use lowercase targets such as
vita-recomps/re-nova. Changes confined to these sync files skip automatic publication.

The validator starts at codex/<game> or the installed gitlink if the branch is absent.
It refuses a branch that does not contain the installed pin. Resolve conflicts or
divergent pins manually on the game-specific dependency branch, then rerun the workflow.
Do not reset the branch to upstream. Previously proposed pins must also be ancestors.
An already integrated upstream is a no-op.

The validator checks ancestry, runs the kit tests and stages actual setup files for
kit updates, or compiles the profile parity check and checks game files, profile
assignments and game hooks for Vita3K updates. It runs the available game-specific
tests without proprietary data. These checks do not prove gameplay or platform parity.
Review CI, packaging and gameplay before merging the generated PR.

A separate runner reconstructs the merge, verifies the same tree and input revisions,
then pushes the dependency before updating the single gitlink on sync/<dependency>.
Both pushes must fast-forward. A failed second push can leave a tested dependency ahead
of the game pin. Rerunning reuses it. Run the synthetic Git tests locally with
`python -I -m unittest discover -s .github/sync`.
