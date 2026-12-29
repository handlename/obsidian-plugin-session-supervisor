import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS / "python" / "scripts")]

# The commands look for transcripts there: never in the user's own.
os.environ["CLAUDE_CONFIG_DIR"] = str(TESTS / "no-claude-config")

import pytest  # noqa: E402
import svctl_compare  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--svctl-compare", metavar="BINARY", help="compare the Go port with this build of cmd/compare")


def pytest_configure(config):
    binary = config.getoption("--svctl-compare")
    config.svctl = None
    if binary:
        import state_tool

        config.svctl = svctl_compare.Go(binary)
        svctl_compare.install(state_tool, config.svctl)


@pytest.fixture(autouse=True)
def same_as_go(request):
    """Fails a test in which Go gave another result, also when the code under test caught an error."""
    go = request.config.svctl
    before = len(go.differences) if go else 0
    yield
    if go and go.differences[before:]:
        pytest.fail(f"{len(go.differences) - before} differences from Go:\n" + "\n".join(go.differences[before:][:20]), pytrace=False)


COUNTS = {"calls": "compared with Go", "not_compared": "not compared"}


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node):
    """Adds up the counts of the processes of pytest-xdist."""
    if node.config.svctl:
        for key in COUNTS:
            getattr(node.config.svctl, key).update(getattr(node, "workeroutput", {}).get(key, {}))


def pytest_sessionfinish(session):
    config = session.config
    if config.svctl and hasattr(config, "workeroutput"):
        config.workeroutput.update({key: dict(getattr(config.svctl, key)) for key in COUNTS})


def pytest_terminal_summary(terminalreporter, config):
    if config.svctl:
        for key, title in COUNTS.items():
            if counts := getattr(config.svctl, key):
                terminalreporter.write_line(f"{title}: " + "; ".join(f"{name} {n}" for name, n in sorted(counts.items())))


def pytest_unconfigure(config):
    if config.svctl:
        config.svctl.close()
