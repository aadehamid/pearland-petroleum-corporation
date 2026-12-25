# Shared settings for the three check scripts: scripts/check.sh, scripts/check_quint.sh
# and scripts/check_web_e2e.sh. Each sources this file as its first step after it moves
# to the repository root, so every program it starts inherits the setting. That includes
# uv started from Python, as scripts/quint_checks.py does. scripts/test_check_env.py
# fails when one of the three does not, and when another tracked shell script under
# scripts/ runs uv. A uv command a person runs by hand does not get the setting.
#
# One override remains. A uv configuration file that sets `exclude-newer-package` for a
# package replaces the cutoff for that package. This repository tracks no uv.toml.
#
# uv resolves each `--with` package that names no version to the newest release
# published before this instant. The same commit then resolves the same packages on
# every run, and an upstream release cannot break the checks until this date moves.
#
# To take newer releases, move the date in a pull request of its own and run all three
# check scripts. A package first published after this instant does not resolve until
# the date moves.
export UV_EXCLUDE_NEWER="2026-12-24T21:28:00Z"
