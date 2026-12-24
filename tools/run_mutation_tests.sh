#!/usr/bin/env bash
# Mutation-testing gate: run mutmut over my_lastfm_player/ and fail unless the
# mutation score reaches MUTATION_SCORE_MIN percent (default 99).
#
# A mutant counts as detected when a test fails (killed), when mypy rejects it
# (caught by type check), when it hangs past mutmut's timeout, or when it crashes
# the test process. Survivors, untested and suspicious mutants count against the
# score. The summary is also written to mutants/mutation-score.json.
#
# Usage: tools/run_mutation_tests.sh [--report-only] [mutmut run arguments...]
#   --report-only  print the summary of the previous run without running mutmut
# Mutants run real code, so one can signal processes it should not. mutmut therefore
# runs in its own PID namespace, where it cannot see or signal anything else. Without
# namespace support the script refuses to run, except on a disposable GitHub runner.
#
# Extra arguments go to `mutmut run`, e.g. a mutant glob such as
# "my_lastfm_player.storage*" to re-check one module after adding tests.
set -u
set -o pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MUTMUT="${ROOT_DIR}/.venv/bin/mutmut"
PYTHON="${ROOT_DIR}/.venv/bin/python"
REPORT_ONLY=false
MUTATION_SCORE_MIN="${MUTATION_SCORE_MIN:-99}"

if [[ "${1:-}" == "--report-only" ]]; then
    REPORT_ONLY=true
    shift
fi

if [[ ! -x "${MUTMUT}" ]]; then
    printf '[ERROR] %s not found. Run ./localPipeline.sh --noRun --noOpen first.\n' "${MUTMUT}" >&2
    exit 2
fi

cd "${ROOT_DIR}" || exit 2
export QT_QPA_PLATFORM=offscreen
# The type-check pre-filter (type_check_command in pyproject.toml) calls `mypy`.
export PATH="${ROOT_DIR}/.venv/bin:${PATH}"

if [[ "${REPORT_ONLY}" == false ]]; then
    # A PID namespace does not isolate files: give mutants an empty home, so none can
    # change or wipe the real library, credentials, or settings.
    sandbox_home="$(mktemp -d)" || exit 2
    trap 'rm -rf -- "${sandbox_home}"' EXIT
    export HOME="${sandbox_home}"
    export XDG_DATA_HOME="${HOME}/data" XDG_CONFIG_HOME="${HOME}/config" XDG_CACHE_HOME="${HOME}/cache"

    # Never let mutants use the live services.
    unset MY_LASTFM_PLAYER_RUN_LASTFM_E2E MY_LASTFM_PLAYER_RUN_LASTFM_WRITE_E2E MY_LASTFM_PLAYER_RUN_YTDLP_E2E

    max_children="$(nproc 2>/dev/null || echo 4)"
    isolate=(unshare --user --map-current-user --pid --fork --kill-child --mount-proc)
    # Inside a new PID namespace the first process has pid 1.
    # shellcheck disable=SC2016 # expanded by the inner shell
    if [[ "$("${isolate[@]}" bash -c 'echo "$$"' 2>/dev/null)" == "1" ]]; then
        # bash stays as pid 1 and reaps orphans, so mutmut only waits for its own workers.
        # shellcheck disable=SC2016 # expanded by the inner shell
        isolate+=(bash -c '"$@"; exit "$?"' mutmut-init)
    elif [[ "${GITHUB_ACTIONS:-}" == "true" && "${RUNNER_ENVIRONMENT:-}" == "github-hosted" ]]; then
        printf '[WARN] No PID namespace available; relying on the disposable runner.\n' >&2
        isolate=(env)
    else
        printf '[ERROR] Cannot isolate mutmut in a PID namespace (unshare). Refusing to run:\n' >&2
        printf '        a mutant could signal every process of this user.\n' >&2
        exit 2
    fi
    "${isolate[@]}" "${MUTMUT}" run --max-children "${max_children}" "$@" || exit $?
fi

"${PYTHON}" "${ROOT_DIR}/tools/mutation_score.py" "${MUTATION_SCORE_MIN}"
