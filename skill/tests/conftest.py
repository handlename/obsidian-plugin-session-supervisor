import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / "scripts")]

import pytest  # noqa: E402
import svctl_compare  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--svctl-compare", metavar="BINARY", help="compare the ported functions with this build of cmd/compare")


def pytest_configure(config):
    binary = config.getoption("--svctl-compare")
    config.svctl = None
    if binary:
        import state_tool

        config.svctl = svctl_compare.Go(binary)
        svctl_compare.install(state_tool, config.svctl)


def pytest_sessionfinish(session):
    if session.config.svctl and session.config.svctl.differences:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, config):
    if config.svctl:
        counts = ", ".join(f"{name} {n}" for name, n in sorted(config.svctl.calls.items()))
        terminalreporter.write_line(f"compared with Go: {counts}")
        for difference in config.svctl.differences:
            terminalreporter.write_line(f"different: {difference}")


def pytest_unconfigure(config):
    if config.svctl:
        config.svctl.close()
