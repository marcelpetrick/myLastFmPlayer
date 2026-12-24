from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PyQt6.QtCore import QTranslator
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "my_lastfm_player"
    / "translations"
    / "my_lastfm_player_de.ts"
)


def load_translation_catalog(path: Path = CATALOG_PATH) -> dict[str, set[str]]:
    """Return the source strings of the Qt catalog, grouped by context."""

    catalog: dict[str, set[str]] = {}
    for context in ET.parse(path).getroot().iter("context"):
        name = context.findtext("name", default="")
        catalog.setdefault(name, set()).update(
            message.findtext("source", default="") for message in context.iter("message")
        )
    return catalog


class CatalogCheckingTranslator(QTranslator):
    """Record every application string lookup that is missing from the catalog.

    Installed for the whole test session, it sees each ``tr()`` and
    ``QCoreApplication.translate()`` call. A context or source string that the
    catalog does not know would stay untranslated for every user, so the test that
    triggered it fails. Qt's own strings (contexts starting with ``Q``) are ignored.
    It never translates anything itself, so the English text is unchanged.
    """

    def __init__(self, catalog: dict[str, set[str]]) -> None:
        super().__init__()
        self.catalog = catalog
        self.violations: list[tuple[str, str]] = []

    def translate(  # pylint: disable=unused-argument
        self,
        context: str | None,
        source_text: str | None,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str | None:
        context = context or ""
        source_text = source_text or ""
        if context.startswith("Q") and context not in self.catalog:
            return None
        if source_text not in self.catalog.get(context, set()):
            self.violations.append((context, source_text))
        # None is a null QString: "no translation here", so Qt falls back.
        return None

    def isEmpty(self) -> bool:  # noqa: N802 - Qt override
        return False


class UnsafeKillpgError(AssertionError):
    """A test tried to signal a process group it does not own."""


def make_killpg_guard(real_killpg: Callable[[int, int], None]) -> Callable[[int, int], None]:
    """Wrap ``real_killpg`` so that it only ever reaches a child of this process.

    ``killpg(0)`` signals the test run itself and ``killpg(1)`` is ``kill(-1)``, which
    signals every process of the user. The target is accepted only while it is a direct,
    not yet reaped child, so its pid cannot belong to anything else.
    """

    def is_own_child(pid: int) -> bool:
        if pid <= 1 or pid == os.getpgrp():
            return False
        try:
            # WNOWAIT only looks: the exit status stays available for the real owner.
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return False
        return True

    def guarded_killpg(pid: int, sig: int) -> None:
        if not is_own_child(pid):
            raise UnsafeKillpgError(
                f"Refused os.killpg({pid}, {sig}): pid {pid} is not an unreaped child in its "
                "own process group. A test with a fake process must stub killpg."
            )
        real_killpg(pid, sig)

    return guarded_killpg


@pytest.fixture(scope="session", autouse=True)
def killpg_guard() -> Iterator[Callable[[int, int], None] | None]:
    """Keep tests, and mutants run by them, from signalling foreign processes."""

    if os.name == "nt":  # Windows has no os.killpg.
        yield None
        return
    real_killpg = os.killpg
    guard = make_killpg_guard(real_killpg)
    os.killpg = guard
    try:
        yield guard
    finally:
        os.killpg = real_killpg


@pytest.fixture(scope="session", autouse=True)
def isolated_user_data(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep tests, and mutants run by them, away from the user's real library and settings.

    A controller built without a repository would otherwise write to the real data
    directory. Only the opt-in live write test reads the real credentials.
    """

    if os.environ.get("MY_LASTFM_PLAYER_RUN_LASTFM_WRITE_E2E") == "1":
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("xdg-data")))
        patch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))
        yield


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    if not hasattr(app, "catalog_translator"):
        app.catalog_translator = CatalogCheckingTranslator(load_translation_catalog())
        app.installTranslator(app.catalog_translator)
    return app


@pytest.fixture(autouse=True)
def fail_on_string_missing_from_translation_catalog() -> Iterator[None]:
    """Fail the test when it looked up a UI string the translation catalog lacks.

    Translators only run while a QApplication exists, which the ``qapp`` fixture
    creates on first use; tests before that are not checked.
    """

    yield
    translator: CatalogCheckingTranslator | None = getattr(
        QApplication.instance(), "catalog_translator", None
    )
    if translator is None or not translator.violations:
        return
    context, source_text = translator.violations[0]
    translator.violations.clear()
    pytest.fail(
        "UI string missing from the translation catalog: "
        f"context={context!r}, source={source_text!r}"
    )


@pytest.fixture(autouse=True)
def fail_on_unhandled_qt_slot_exception() -> Iterator[None]:
    """Turn an exception raised inside a Qt slot into a test failure.

    Without a custom ``sys.excepthook`` PyQt aborts the whole process on such an
    exception, which kills the pytest run (and every mutmut worker) instead of
    failing the one test that triggered it.
    """

    errors: list[BaseException] = []
    previous_hook = sys.excepthook
    sys.excepthook = lambda _type, value, _traceback: errors.append(value)
    try:
        yield
    finally:
        sys.excepthook = previous_hook
    if errors:
        pytest.fail(f"Unhandled exception in a Qt slot: {errors[0]!r}")
