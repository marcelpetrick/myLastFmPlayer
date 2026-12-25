#!/usr/bin/env bash
set -u
set -o pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${ROOT_DIR}/.venv"
PYTHON="${VENV_DIR}/bin/python"
APP="${VENV_DIR}/bin/my-lastfm-player"
RUN_APP=true
OPEN_REPORTS=true
RUN_MUTATION=false
REPORT_DIR=""
PIPELINE_LOG_DIR=""
REMOVE_PIPELINE_LOG_DIR=true

declare -a SUMMARY_LINES=()

VENV_OK=0
INSTALL_OK=0
LINT_OK=0
PYLINT_OK=0
MYPY_OK=0
TRANSLATIONS_OK=0
DOCS_OK=0
TESTS_OK=0
SPHINX_OK=0
CLEAN_OK=0
BUILD_OK=0
WHEEL_OK=0
PACKAGE_INSTALL_OK=0
IMPORT_OK=0
SBOM_OK=0
OPEN_COVERAGE_OK=0
OPEN_DOCS_OK=0
LAUNCH_OK=0
OPEN_REPORT_COMMAND=""
RUFF_DETAILS=""
PYLINT_DETAILS=""
MYPY_DETAILS=""
DOCS_DETAILS=""
SPHINX_DETAILS=""
TESTS_DETAILS=""
PACKAGE_BUILD_DETAILS=""
WHEEL_DETAILS=""
IMPORT_DETAILS=""
SBOM_DETAILS=""
TRANSLATION_DETAILS=""

print_usage() {
    cat <<EOF
Usage: ./localPipeline.sh [--noRun] [--noOpen] [--mutation] [--report-dir PATH]

Local project pipeline:
  1. Create or reuse .venv
  2. Install the project with development dependencies
  3. Run Ruff linting
  4. Run Pylint static analysis and the mypy type check
  5. Report translation completion for each Qt .ts catalog
  6. Check required documentation
  7. Build Sphinx documentation with warnings treated as errors
  8. Run pytest with coverage, generate htmlcov/index.html, and require at least
     99% line coverage and 99% branch coverage, each on its own
  9. Open generated HTML reports when possible
  10. Remove stale package build artifacts
  11. Build source and wheel distributions
  12. Install the freshly built wheel
  13. Verify that the installed package imports and exposes its version
  14. Build and validate the CycloneDX and SPDX SBOMs of the wheel in sbom/
  15. Launch the installed application once by default
      Use --noRun to suppress application launch
      Use --noOpen to suppress opening the HTML reports (for automated runs)
  16. With --mutation, run the mutation-testing gate (tools/run_mutation_tests.sh,
      minimum score MUTATION_SCORE_MIN, default 99%); takes several minutes
  17. Print a final stage-by-stage summary with useful stage details

Generated HTML reports are opened with MY_LASTFM_PLAYER_REPORT_BROWSER when set,
then firefox, then xdg-open, then open.

Use --report-dir to preserve stage logs, JUnit XML, coverage XML, environment
metadata, and the final summary. Without it, those trace files are temporary.
EOF
}

log() {
    printf '[INFO] %s\n' "$*"
}

warn() {
    printf '[WARN] %s\n' "$*" >&2
}

error() {
    printf '[ERROR] %s\n' "$*" >&2
}

mark_result() {
    local label="$1"
    local status="$2"
    local details="$3"
    SUMMARY_LINES+=("$(printf '%-16s : %-4s %s' "${label}" "${status}" "${details}")")
}

run_with_log() {
    local log_path="$1"
    shift

    mkdir -p "${PIPELINE_LOG_DIR}"
    "$@" 2>&1 | tee "${log_path}"
    return "${PIPESTATUS[0]}"
}

extract_ruff_details() {
    local log_path="$1"

    if grep -q "All checks passed" "${log_path}"; then
        printf '%s\n' "0 violations"
        return
    fi

    local found_line
    found_line="$(grep -E "Found [0-9]+ error" "${log_path}" | tail -n 1 || true)"
    if [[ -n "${found_line}" ]]; then
        printf '%s\n' "${found_line}"
        return
    fi

    printf '%s\n' "see Ruff output"
}

extract_pylint_details() {
    local log_path="$1"
    local score_line
    local score

    score_line="$(grep -E "rated at [-0-9.]+/10" "${log_path}" | tail -n 1 || true)"
    if [[ -n "${score_line}" ]]; then
        score="${score_line#*rated at }"
        score="${score%% *}"
        awk -v score="${score}" 'BEGIN { split(score, parts, "/"); printf "%s (%.0f%%)\n", score, parts[1] / parts[2] * 100 }'
        return
    fi

    printf '%s\n' "see Pylint output"
}

extract_test_details() {
    local log_path="$1"
    local coverage_line
    local result_line

    coverage_line="$(grep -E "Total coverage: [0-9.]+%" "${log_path}" | tail -n 1 || true)"
    result_line="$(grep -E "=+ .*(passed|failed|skipped).*=+" "${log_path}" | tail -n 1 || true)"
    result_line="${result_line//=/}"
    result_line="${result_line#"${result_line%%[![:space:]]*}"}"
    result_line="${result_line%"${result_line##*[![:space:]]}"}"

    if [[ -n "${coverage_line}" && -n "${result_line}" ]]; then
        printf '%s; %s\n' "${coverage_line#*Total coverage: }" "${result_line}"
        return
    fi
    if [[ -n "${coverage_line}" ]]; then
        printf '%s coverage\n' "${coverage_line#*Total coverage: }"
        return
    fi
    if [[ -n "${result_line}" ]]; then
        printf '%s\n' "${result_line}"
        return
    fi

    printf '%s\n' "see pytest output"
}

extract_package_build_details() {
    local log_path="$1"
    local built_line

    built_line="$(grep -E "Successfully built " "${log_path}" | tail -n 1 || true)"
    if [[ -n "${built_line}" ]]; then
        printf '%s\n' "${built_line}"
        return
    fi

    printf '%s\n' "source and wheel distributions built"
}

print_summary() {
    {
        printf '\n========== Local Pipeline Summary ==========\n'
        local line
        for line in "${SUMMARY_LINES[@]}"; do
            printf '%s\n' "${line}"
        done
        printf '============================================\n'
    } | tee "${PIPELINE_LOG_DIR}/summary.txt"
}

detect_open_command() {
    if [[ -n "${MY_LASTFM_PLAYER_REPORT_BROWSER:-}" ]]; then
        printf '%s\n' "${MY_LASTFM_PLAYER_REPORT_BROWSER}"
    fi

    printf '%s\n' "firefox"
    printf '%s\n' "xdg-open"
    printf '%s\n' "open"
}

open_html_report() {
    local report_label="$1"
    local report_path="$2"
    local open_command=""
    local opener_pid=0

    if [[ ! -f "${report_path}" ]]; then
        warn "${report_label} was not found: ${report_path}"
        return 1
    fi

    log "${report_label}: ${report_path}"
    while IFS= read -r open_command; do
        if [[ -z "${open_command}" ]]; then
            continue
        fi
        if ! command -v "${open_command}" >/dev/null 2>&1; then
            continue
        fi
        log "Opening ${report_label} with '${open_command}'."
        "${open_command}" "${report_path}" >/dev/null 2>&1 &
        opener_pid=$!

        sleep 1
        if kill -0 "${opener_pid}" >/dev/null 2>&1; then
            disown "${opener_pid}" >/dev/null 2>&1 || true
            OPEN_REPORT_COMMAND="${open_command}"
            return 0
        fi

        if wait "${opener_pid}"; then
            OPEN_REPORT_COMMAND="${open_command}"
            return 0
        fi
        warn "Could not open ${report_label} with '${open_command}'. Trying next opener."
    done < <(detect_open_command)

    warn "No supported opener could open ${report_label}. Open it manually at: ${report_path}"
    return 1
}

parse_arguments() {
    while [[ "$#" -gt 0 ]]; do
        case "$1" in
            --noRun)
                RUN_APP=false
                shift
                ;;
            --noOpen)
                OPEN_REPORTS=false
                shift
                ;;
            --mutation)
                RUN_MUTATION=true
                shift
                ;;
            --report-dir)
                if [[ "$#" -lt 2 || -z "$2" ]]; then
                    error "--report-dir requires a path."
                    print_usage
                    exit 2
                fi
                REPORT_DIR="$2"
                shift 2
                ;;
            --help|-h)
                print_usage
                exit 0
                ;;
            *)
                error "Unknown argument: $1"
                print_usage
                exit 2
                ;;
        esac
    done
}

prepare_report_directory() {
    if [[ -n "${REPORT_DIR}" ]]; then
        PIPELINE_LOG_DIR="$(realpath -m "${REPORT_DIR}")"
        REMOVE_PIPELINE_LOG_DIR=false
    else
        PIPELINE_LOG_DIR="${TMPDIR:-/tmp}/myLastFmPlayer-pipeline-$$"
    fi

    mkdir -p "${PIPELINE_LOG_DIR}"
    rm -f \
        "${PIPELINE_LOG_DIR}/build.log" \
        "${PIPELINE_LOG_DIR}/clean-build.log" \
        "${PIPELINE_LOG_DIR}/coverage.xml" \
        "${PIPELINE_LOG_DIR}/coverage-gate.log" \
        "${PIPELINE_LOG_DIR}/coverage-score.json" \
        "${PIPELINE_LOG_DIR}/dependencies.log" \
        "${PIPELINE_LOG_DIR}/docs.log" \
        "${PIPELINE_LOG_DIR}/environment.txt" \
        "${PIPELINE_LOG_DIR}/import-check.log" \
        "${PIPELINE_LOG_DIR}/junit.xml" \
        "${PIPELINE_LOG_DIR}/pylint.log" \
        "${PIPELINE_LOG_DIR}/pytest.log" \
        "${PIPELINE_LOG_DIR}/ruff.log" \
        "${PIPELINE_LOG_DIR}/sbom.log" \
        "${PIPELINE_LOG_DIR}/sphinx.log" \
        "${PIPELINE_LOG_DIR}/summary.txt" \
        "${PIPELINE_LOG_DIR}/translations.log" \
        "${PIPELINE_LOG_DIR}/wheel-install.log"
    trap 'if [[ "${REMOVE_PIPELINE_LOG_DIR}" == true ]]; then rm -rf "${PIPELINE_LOG_DIR}"; fi' EXIT
}

write_environment_metadata() {
    local metadata_path="${PIPELINE_LOG_DIR}/environment.txt"
    {
        printf 'application_version=%s\n' "$("${PYTHON}" -c 'from my_lastfm_player.version import __version__; print(__version__)')"
        printf 'commit=%s\n' "$(git -C "${ROOT_DIR}" rev-parse HEAD 2>/dev/null || true)"
        printf 'generated_at=%s\n' "$(date --utc +'%Y-%m-%dT%H:%M:%SZ')"
        printf 'github_run_id=%s\n' "${GITHUB_RUN_ID:-local}"
        printf 'github_run_attempt=%s\n' "${GITHUB_RUN_ATTEMPT:-local}"
        printf 'runner_os=%s\n' "${RUNNER_OS:-local}"
        printf 'python=%s\n' "$("${PYTHON}" --version 2>&1)"
        printf 'pip=%s\n' "$("${PYTHON}" -m pip --version)"
        printf 'ruff=%s\n' "$("${PYTHON}" -m ruff --version)"
        printf 'pylint=%s\n' "$("${PYTHON}" -m pylint --version | head -n 1)"
        printf 'pytest=%s\n' "$("${PYTHON}" -m pytest --version)"
        printf 'sphinx=%s\n' "$("${PYTHON}" -m sphinx --version)"
        printf 'graphviz=%s\n' "$(dot -V 2>&1 || true)"
    } > "${metadata_path}"
}

prepare_virtual_environment() {
    if [[ -x "${PYTHON}" ]]; then
        log "Using existing virtual environment: ${VENV_DIR}"
        return 0
    fi

    log "Creating virtual environment: ${VENV_DIR}"
    python3 -m venv "${VENV_DIR}"
}

install_development_dependencies() {
    log "Installing project with development dependencies."
    run_with_log "${PIPELINE_LOG_DIR}/dependencies.log" "${PYTHON}" -m pip install -e ".[dev]"
}

run_lint() {
    log "Running Ruff lint check."
    local log_path="${PIPELINE_LOG_DIR}/ruff.log"

    if run_with_log "${log_path}" "${PYTHON}" -m ruff check .; then
        RUFF_DETAILS="$(extract_ruff_details "${log_path}")"
        return 0
    fi

    RUFF_DETAILS="$(extract_ruff_details "${log_path}")"
    return 1
}

run_pylint() {
    log "Running Pylint static analysis."
    local log_path="${PIPELINE_LOG_DIR}/pylint.log"

    if run_with_log "${log_path}" "${PYTHON}" -m pylint my_lastfm_player; then
        PYLINT_DETAILS="$(extract_pylint_details "${log_path}")"
        return 0
    fi

    PYLINT_DETAILS="$(extract_pylint_details "${log_path}")"
    return 1
}

run_mypy() {
    log "Running mypy type check."
    local log_path="${PIPELINE_LOG_DIR}/mypy.log"

    if run_with_log "${log_path}" "${PYTHON}" -m mypy; then
        MYPY_DETAILS="$(tail -n 1 "${log_path}")"
        return 0
    fi

    MYPY_DETAILS="$(grep -E "^Found [0-9]+ error" "${log_path}" | tail -n 1 || true)"
    MYPY_DETAILS="${MYPY_DETAILS:-see mypy output}"
    return 1
}

check_translations() {
    log "Checking Qt translation completion."
    local log_path="${PIPELINE_LOG_DIR}/translations.log"
    local catalog=""
    local language=""
    local source_count=0
    local unfinished_count=0
    local total_sources=0
    local total_unfinished=0
    local detail_parts=()
    : > "${log_path}"

    shopt -s nullglob
    for catalog in "${ROOT_DIR}"/my_lastfm_player/translations/*.ts; do
        language="$(basename "${catalog}")"
        language="${language#my_lastfm_player_}"
        language="${language%.ts}"
        source_count="$(grep -c "<source>" "${catalog}" || true)"
        unfinished_count="$(grep -c 'type="unfinished"' "${catalog}" || true)"
        total_sources=$((total_sources + source_count))
        total_unfinished=$((total_unfinished + unfinished_count))
        detail_parts+=("${language}: ${source_count} strings, ${unfinished_count} untranslated")
        log "Translations ${language}: ${source_count} strings, ${unfinished_count} untranslated"
        printf '%s: %s strings, %s untranslated\n' \
            "${language}" "${source_count}" "${unfinished_count}" >> "${log_path}"
    done
    shopt -u nullglob

    if [[ "${#detail_parts[@]}" -eq 0 ]]; then
        TRANSLATION_DETAILS="no .ts translation catalogs found"
        return 0
    fi

    local joined_details
    joined_details="$(printf '%s; ' "${detail_parts[@]}")"
    TRANSLATION_DETAILS="${joined_details%; } (total: ${total_sources} strings, ${total_unfinished} untranslated)"
    printf 'total: %s strings, %s untranslated\n' \
        "${total_sources}" "${total_unfinished}" >> "${log_path}"

    if [[ "${total_unfinished}" -eq 0 ]]; then
        return 0
    fi

    return 1
}

run_documentation_check() {
    log "Checking required documentation."
    local log_path="${PIPELINE_LOG_DIR}/docs.log"

    if run_with_log "${log_path}" "${PYTHON}" tools/check_docs.py; then
        DOCS_DETAILS="required docs present"
        return 0
    fi

    DOCS_DETAILS="see documentation check output"
    return 1
}

build_sphinx_documentation() {
    log "Building Sphinx documentation."
    local log_path="${PIPELINE_LOG_DIR}/sphinx.log"

    if run_with_log \
        "${log_path}" \
        "${PYTHON}" -m sphinx -W --keep-going -b html "${ROOT_DIR}/docs" "${ROOT_DIR}/docs/_build/html"; then
        SPHINX_DETAILS="HTML built with 0 warnings"
        return 0
    fi

    SPHINX_DETAILS="warnings-as-errors failed"
    return 1
}

run_coverage_gate() {
    log "Checking line and branch coverage separately."
    local log_path="${PIPELINE_LOG_DIR}/coverage-gate.log"
    local gate_status=0

    run_with_log \
        "${log_path}" \
        "${PYTHON}" tools/coverage_gate.py \
        "${PIPELINE_LOG_DIR}/coverage.xml" 99 "${PIPELINE_LOG_DIR}/coverage-score.json" || gate_status=1
    TESTS_DETAILS+="; $(sed -E 's/ coverage gate: / /; s/,.*/)/' "${log_path}" | paste -sd ' ')"
    return "${gate_status}"
}

run_tests_with_coverage() {
    log "Running pytest with coverage."
    local log_path="${PIPELINE_LOG_DIR}/pytest.log"

    if run_with_log \
        "${log_path}" \
        "${PYTHON}" -m pytest \
        --junitxml="${PIPELINE_LOG_DIR}/junit.xml" \
        --cov-report="xml:${PIPELINE_LOG_DIR}/coverage.xml"; then
        TESTS_DETAILS="$(extract_test_details "${log_path}")"
        run_coverage_gate
        return
    fi

    TESTS_DETAILS="$(extract_test_details "${log_path}")"
    return 1
}

open_coverage_report() {
    local coverage_index="${ROOT_DIR}/htmlcov/index.html"
    open_html_report "Coverage report" "${coverage_index}"
}

open_sphinx_documentation() {
    local docs_index="${ROOT_DIR}/docs/_build/html/index.html"
    open_html_report "Sphinx documentation" "${docs_index}"
}

clean_package_artifacts() {
    log "Removing stale package build artifacts."
    rm -rf "${ROOT_DIR}/build" "${ROOT_DIR}/dist" "${ROOT_DIR}/sbom" \
        "${ROOT_DIR}/my_lastfm_player.egg-info"
    printf 'Removed build/, dist/, sbom/, and my_lastfm_player.egg-info\n' \
        > "${PIPELINE_LOG_DIR}/clean-build.log"
}

build_package() {
    log "Building source and wheel distributions."
    local log_path="${PIPELINE_LOG_DIR}/build.log"

    if run_with_log "${log_path}" "${PYTHON}" -m build; then
        PACKAGE_BUILD_DETAILS="$(extract_package_build_details "${log_path}")"
        return 0
    fi

    PACKAGE_BUILD_DETAILS="package build failed"
    return 1
}

find_built_wheel() {
    find "${ROOT_DIR}/dist" -maxdepth 1 -name "my_lastfm_player-*.whl" -print -quit
}

install_built_wheel() {
    local wheel_path="$1"

    if [[ -z "${wheel_path}" || ! -f "${wheel_path}" ]]; then
        error "Built wheel was not found in ${ROOT_DIR}/dist."
        return 1
    fi

    log "Installing built wheel: ${wheel_path}"
    run_with_log \
        "${PIPELINE_LOG_DIR}/wheel-install.log" \
        "${PYTHON}" -m pip install --force-reinstall --no-deps "${wheel_path}"
}

verify_package_import() {
    log "Verifying package import and version."
    local import_output

    import_output="$(
        cd "${ROOT_DIR}/dist"
        "${PYTHON}" -c "import my_lastfm_player; print(f'Package import ok: {my_lastfm_player.__display_version__}')"
    )"
    printf '%s\n' "${import_output}" | tee "${PIPELINE_LOG_DIR}/import-check.log"
    IMPORT_DETAILS="${import_output#Package import ok: }"
}

build_sbom() {
    local wheel_path="$1"
    log "Building the CycloneDX and SPDX SBOMs."
    local log_path="${PIPELINE_LOG_DIR}/sbom.log"
    local commit
    commit="$(git -C "${ROOT_DIR}" rev-parse HEAD 2>/dev/null || true)"

    if run_with_log \
        "${log_path}" \
        "${PYTHON}" "${ROOT_DIR}/tools/build_sbom.py" \
        --wheel "${wheel_path}" --output-dir "${ROOT_DIR}/sbom" --commit "${commit}"; then
        SBOM_DETAILS="$(grep -E "^SBOM: " "${log_path}" | tail -n 1)"
        SBOM_DETAILS="${SBOM_DETAILS#SBOM: }"
        return 0
    fi

    SBOM_DETAILS="$(grep -F "[ERROR]" "${log_path}" | head -n 1 || true)"
    SBOM_DETAILS="${SBOM_DETAILS#\[ERROR\] }"
    SBOM_DETAILS="${SBOM_DETAILS:-see SBOM output}"
    return 1
}

launch_application() {
    if [[ ! -x "${APP}" ]]; then
        warn "Installed application command was not found or is not executable: ${APP}"
        return 1
    fi

    local app_pid=0

    log "Starting my-lastfm-player once. The pipeline will not restart it after the app exits."
    "${APP}" >/dev/null 2>&1 &
    app_pid=$!

    sleep 1
    if kill -0 "${app_pid}" >/dev/null 2>&1; then
        disown "${app_pid}" >/dev/null 2>&1 || true
        return 0
    fi

    wait "${app_pid}"
}

main() {
    local wheel_path=""
    local exit_code=1

    parse_arguments "$@"
    prepare_report_directory

    if [[ "${RUN_APP}" == false ]]; then
        log "Application launch is suppressed because --noRun was provided."
    fi

    if prepare_virtual_environment; then
        VENV_OK=1
        mark_result "Virtualenv" "PASS" ".venv is available"
    else
        mark_result "Virtualenv" "FAIL" "Could not create or reuse .venv"
    fi

    if [[ "${VENV_OK}" -eq 1 ]]; then
        if install_development_dependencies; then
            INSTALL_OK=1
            mark_result "Dependencies" "PASS" "Editable install with dev dependencies completed"
            write_environment_metadata
        else
            mark_result "Dependencies" "FAIL" "Dependency installation failed"
        fi
    else
        mark_result "Dependencies" "SKIP" "Skipped because .venv is unavailable"
    fi

    if [[ "${INSTALL_OK}" -eq 1 ]]; then
        if run_lint; then
            LINT_OK=1
            mark_result "Ruff" "PASS" "${RUFF_DETAILS}"
        else
            mark_result "Ruff" "FAIL" "${RUFF_DETAILS}"
        fi

        if run_pylint; then
            PYLINT_OK=1
            mark_result "Pylint" "PASS" "${PYLINT_DETAILS}"
        else
            mark_result "Pylint" "FAIL" "${PYLINT_DETAILS}"
        fi

        if run_mypy; then
            MYPY_OK=1
            mark_result "Mypy" "PASS" "${MYPY_DETAILS}"
        else
            mark_result "Mypy" "FAIL" "${MYPY_DETAILS}"
        fi

        if check_translations; then
            TRANSLATIONS_OK=1
            mark_result "Translations" "PASS" "${TRANSLATION_DETAILS}"
        else
            mark_result "Translations" "FAIL" "${TRANSLATION_DETAILS}"
        fi

        if run_documentation_check; then
            DOCS_OK=1
            mark_result "Docs" "PASS" "${DOCS_DETAILS}"
        else
            mark_result "Docs" "FAIL" "${DOCS_DETAILS}"
        fi

        if build_sphinx_documentation; then
            SPHINX_OK=1
            mark_result "Sphinx" "PASS" "${SPHINX_DETAILS}"
        else
            mark_result "Sphinx" "FAIL" "${SPHINX_DETAILS}"
        fi

        if run_tests_with_coverage; then
            TESTS_OK=1
            mark_result "Tests+Coverage" "PASS" "${TESTS_DETAILS}"
        else
            mark_result "Tests+Coverage" "FAIL" "${TESTS_DETAILS}"
        fi
    else
        mark_result "Ruff" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Pylint" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Mypy" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Translations" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Docs" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Sphinx" "SKIP" "Skipped because dependencies are unavailable"
        mark_result "Tests+Coverage" "SKIP" "Skipped because dependencies are unavailable"
    fi

    if [[ "${OPEN_REPORTS}" == false ]]; then
        mark_result "Open Docs" "SKIP" "Suppressed by --noOpen"
    elif [[ "${SPHINX_OK}" -eq 1 ]]; then
        OPEN_REPORT_COMMAND=""
        if open_sphinx_documentation; then
            OPEN_DOCS_OK=1
            mark_result "Open Docs" "PASS" "Sphinx index.html was handed to ${OPEN_REPORT_COMMAND}"
        else
            mark_result "Open Docs" "WARN" "Sphinx path was printed but auto-open was unavailable or failed"
        fi
    else
        mark_result "Open Docs" "SKIP" "Skipped because Sphinx documentation was not generated"
    fi

    if [[ "${OPEN_REPORTS}" == false ]]; then
        mark_result "Open Coverage" "SKIP" "Suppressed by --noOpen"
    elif [[ -f "${ROOT_DIR}/htmlcov/index.html" ]]; then
        OPEN_REPORT_COMMAND=""
        if open_coverage_report; then
            OPEN_COVERAGE_OK=1
            mark_result "Open Coverage" "PASS" "htmlcov/index.html was handed to ${OPEN_REPORT_COMMAND}"
        else
            mark_result "Open Coverage" "WARN" "Coverage path was printed but auto-open was unavailable or failed"
        fi
    else
        mark_result "Open Coverage" "SKIP" "Skipped because coverage was not generated"
    fi

    if [[ "${LINT_OK}" -eq 1 && "${PYLINT_OK}" -eq 1 && "${MYPY_OK}" -eq 1 && "${TRANSLATIONS_OK}" -eq 1 && "${DOCS_OK}" -eq 1 && "${SPHINX_OK}" -eq 1 && "${TESTS_OK}" -eq 1 ]]; then
        if clean_package_artifacts; then
            CLEAN_OK=1
            mark_result "Clean Build" "PASS" "Stale package artifacts removed"
        else
            mark_result "Clean Build" "FAIL" "Could not remove stale package artifacts"
        fi
    else
        mark_result "Clean Build" "SKIP" "Skipped because a quality gate failed"
    fi

    if [[ "${CLEAN_OK}" -eq 1 ]]; then
        if build_package; then
            BUILD_OK=1
            mark_result "Package Build" "PASS" "${PACKAGE_BUILD_DETAILS}"
        else
            mark_result "Package Build" "FAIL" "${PACKAGE_BUILD_DETAILS}"
        fi
    else
        mark_result "Package Build" "SKIP" "Skipped because clean step failed"
    fi

    if [[ "${BUILD_OK}" -eq 1 ]]; then
        wheel_path="$(find_built_wheel)"
        if [[ -n "${wheel_path}" ]]; then
            WHEEL_OK=1
            WHEEL_DETAILS="$(basename "${wheel_path}")"
            mark_result "Wheel" "PASS" "${WHEEL_DETAILS}"
        else
            mark_result "Wheel" "FAIL" "No wheel was found in dist/"
        fi
    else
        mark_result "Wheel" "SKIP" "Skipped because package build failed"
    fi

    if [[ "${WHEEL_OK}" -eq 1 ]]; then
        if install_built_wheel "${wheel_path}"; then
            PACKAGE_INSTALL_OK=1
            mark_result "Wheel Install" "PASS" "Built wheel installed into .venv"
        else
            mark_result "Wheel Install" "FAIL" "Built wheel installation failed"
        fi
    else
        mark_result "Wheel Install" "SKIP" "Skipped because no wheel is available"
    fi

    if [[ "${PACKAGE_INSTALL_OK}" -eq 1 ]]; then
        if verify_package_import; then
            IMPORT_OK=1
            mark_result "Import Check" "PASS" "${IMPORT_DETAILS}"
        else
            mark_result "Import Check" "FAIL" "Installed package import failed"
        fi
    else
        mark_result "Import Check" "SKIP" "Skipped because wheel install failed"
    fi

    if [[ "${IMPORT_OK}" -eq 1 ]]; then
        if build_sbom "${wheel_path}"; then
            SBOM_OK=1
            mark_result "SBOM" "PASS" "${SBOM_DETAILS}"
        else
            mark_result "SBOM" "FAIL" "${SBOM_DETAILS}"
        fi
    else
        mark_result "SBOM" "SKIP" "Skipped because install verification failed"
    fi

    if [[ "${VENV_OK}" -eq 1 && "${INSTALL_OK}" -eq 1 && "${LINT_OK}" -eq 1 && "${PYLINT_OK}" -eq 1 && "${MYPY_OK}" -eq 1 && "${TRANSLATIONS_OK}" -eq 1 && "${DOCS_OK}" -eq 1 && "${SPHINX_OK}" -eq 1 && "${TESTS_OK}" -eq 1 && "${CLEAN_OK}" -eq 1 && "${BUILD_OK}" -eq 1 && "${WHEEL_OK}" -eq 1 && "${PACKAGE_INSTALL_OK}" -eq 1 && "${IMPORT_OK}" -eq 1 && "${SBOM_OK}" -eq 1 ]]; then
        exit_code=0
    fi

    if [[ "${RUN_MUTATION}" == false ]]; then
        mark_result "Mutation" "SKIP" "Opt-in: pass --mutation"
    elif [[ "${TESTS_OK}" -ne 1 ]]; then
        mark_result "Mutation" "SKIP" "Skipped because tests failed"
    else
        local mutation_log="${PIPELINE_LOG_DIR}/mutation.log"
        log "Running the mutation-testing gate."
        if run_with_log "${mutation_log}" "${ROOT_DIR}/tools/run_mutation_tests.sh"; then
            mark_result "Mutation" "PASS" "$(grep -E '^Mutation score:' "${mutation_log}" | tail -n 1)"
        else
            mark_result "Mutation" "FAIL" "$(grep -E '^Mutation (score|gate):' "${mutation_log}" | tr '\n' ' ')"
            exit_code=1
        fi
    fi

    if [[ "${IMPORT_OK}" -eq 1 ]]; then
        if [[ "${RUN_APP}" == true ]]; then
            if launch_application; then
                LAUNCH_OK=1
                mark_result "Launch App" "PASS" "my-lastfm-player was started once"
            else
                mark_result "Launch App" "WARN" "Launching the app failed; this does not affect the pipeline result"
            fi
        else
            mark_result "Launch App" "SKIP" "Suppressed by --noRun"
        fi
    else
        mark_result "Launch App" "SKIP" "Skipped because install verification failed"
    fi

    if [[ "${exit_code}" -eq 0 ]]; then
        log "localPipeline.sh completed successfully"
    else
        error "localPipeline.sh completed with failing mandatory stage(s)"
    fi
    print_summary
    exit "${exit_code}"
}

main "$@"
