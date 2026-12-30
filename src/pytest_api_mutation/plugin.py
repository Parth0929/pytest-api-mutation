"""The pytest side: runs each passing test again, once per fault."""

import json
from pathlib import Path

import pytest
from _pytest.runner import CallInfo, runtestprotocol

from .faults import Fault, faults_for
from .results import CHECKED, Results, endpoint
from .tape import LIVE, OFF, RECORD, REPLAY, Patches, Tape


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("api_mutation", "break API responses to see what the tests miss")
    group.addoption("--api-mutation", action="store_true", help="run every passing test again with "
                    "faults in the JSON responses it receives")
    group.addoption("--api-mutation-live", action="store_true", help="like --api-mutation, but send the "
                    "requests again each time instead of replaying the first responses")
    group.addoption("--api-mutation-max", type=int, default=50, metavar="N",
                    help="faults to try per test, at most (default: 50)")
    group.addoption("--api-mutation-fail-under", type=float, metavar="PCT",
                    help="fail the run if less than PCT percent of the response parts are checked")
    group.addoption("--api-mutation-html", type=Path, metavar="FILE", help="write a report to open in a browser")
    group.addoption("--api-mutation-json", type=Path, metavar="FILE", help="write the results as JSON")


def pytest_configure(config: pytest.Config) -> None:
    if not (config.option.api_mutation or config.option.api_mutation_live):
        return
    if config.option.api_mutation_max < 1:
        raise pytest.UsageError("--api-mutation-max must be 1 or more")
    if config.getoption("usepdb", False):
        raise pytest.UsageError("--api-mutation makes tests fail on purpose, so it cannot run with --pdb")
    config.pluginmanager.register(ApiMutationPlugin(config), "pytest_api_mutation_run")


class _AfterItem:
    """Stands in for the next test, so that only this test's own fixtures are torn down."""

    def __init__(self, item: pytest.Item) -> None:
        self.parents = item.listchain()[:-1]

    def listchain(self) -> list:
        return self.parents


class ApiMutationPlugin:
    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.mode = LIVE if config.option.api_mutation_live else REPLAY
        self.tape = Tape()
        self.patches = Patches(self.tape)
        self.results = Results()

    def pytest_sessionstart(self) -> None:
        self.patches.install()

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> bool:
        item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
        stay = _AfterItem(item)
        self.tape.start(RECORD)
        reports = runtestprotocol(item, nextitem=stay)
        self.tape.start(OFF)
        plain_pass = all(r.passed and not hasattr(r, "wasxfail") for r in reports)
        stopping = item.session.shouldfail or item.session.shouldstop
        if plain_pass and not stopping:
            self._try_faults(item, stay)
        # The wider fixtures were kept for the extra runs. Now they can go.
        after = None if stopping else nextitem
        last = CallInfo.from_call(lambda: item.session._setupstate.teardown_exact(after),
                                  "teardown", (pytest.exit.Exception, KeyboardInterrupt))
        if last.excinfo:
            report = pytest.TestReport.from_item_and_call(item, last)
            item.ihook.pytest_runtest_logreport(report=report)
        item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
        return True

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self):
        self.tape.in_test = True
        try:
            return (yield)
        finally:
            self.tape.in_test = False

    def _passes(self, item: pytest.Item, stay: _AfterItem, fault: Fault | None = None,
                target: int = -1) -> bool:
        self.tape.start(self.mode, fault, target)
        try:
            return all(r.passed for r in runtestprotocol(item, log=False, nextitem=stay))
        finally:
            self.tape.mode = OFF

    def _try_faults(self, item: pytest.Item, stay: _AfterItem) -> None:
        received = [(n, e) for n, e in enumerate(self.tape.entries) if e.in_test]
        if not any(entry.is_json for _, entry in received):
            return
        # Run once without a fault. If that fails, a failure later would prove nothing.
        if not self._passes(item, stay):
            self.results.skipped[item.nodeid] = (
                "does not pass a second time" if self.mode == LIVE else
                "does not pass with replayed responses; try --api-mutation-live if sending the "
                "requests again is safe")
            return
        # When an app is tested in the same process, its own outgoing requests are recorded
        # too. A replay never reaches the app, so those can't be tried.
        reached = set(self.tape.used) if self.mode == REPLAY else {n for n, _ in received}
        plan = [(n if self.mode == REPLAY else place, entry, fault)
                for place, (n, entry) in enumerate(received)
                if entry.is_json and n in reached
                for fault in faults_for(entry.data)]
        limit = self.config.option.api_mutation_max
        if len(plan) > limit:
            self.results.capped[item.nodeid] = len(plan) - limit
        for target, entry, fault in plan[:limit]:
            self.results.trials.append({
                "test": item.nodeid, "endpoint": endpoint(entry.method, entry.url),
                "field": fault.field, "kind": fault.kind,
                "noticed": not self._passes(item, stay, fault, target)})

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        self.patches.remove()
        if hasattr(self.config, "workeroutput"):  # an xdist worker
            self.config.workeroutput["api_mutation"] = json.dumps(self.results.as_dict())
            return
        checked, total = self.results.score()
        wanted = self.config.option.api_mutation_fail_under
        if wanted is not None and session.exitstatus == 0 and 100 * checked < wanted * max(total, 1):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node) -> None:
        data = getattr(node, "workeroutput", {}).get("api_mutation")
        if data:
            self.results.merge(json.loads(data))

    def pytest_terminal_summary(self, terminalreporter) -> None:
        option = self.config.option
        summary = self.results.summary()
        if option.api_mutation_json:
            option.api_mutation_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        if option.api_mutation_html:
            template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
            data = json.dumps(summary).replace("<", "\\u003c")
            option.api_mutation_html.write_text(template.replace("__DATA__", data, 1), encoding="utf-8")
        self._print(terminalreporter, summary)

    def _print(self, out, summary: dict) -> None:
        out.section("api mutation: what your tests would miss")
        if not summary["total"]:
            out.line("No test received a JSON response through requests or httpx that could be tried.")
        for test, count in summary["blind_tests"].items():
            out.line(f"PASSES WHATEVER THE API RETURNS  {test}  ({count} faults, none noticed)", red=True)
        for place, parts in summary["endpoints"].items():
            missed = {part: state for part, state in parts.items() if state != CHECKED}
            if missed:
                out.line(place, bold=True)
                for part, state in missed.items():
                    out.line(f"  {state:14} {part}")
        for test, reason in summary["skipped"].items():
            out.line(f"not tried: {test} {reason}", yellow=True)
        for test, count in summary["capped"].items():
            out.line(f"stopped early: {test} has {count} more faults, see --api-mutation-max", yellow=True)
        if summary["total"]:
            percent = 100 * summary["checked"] / summary["total"]
            out.line(f"{summary['checked']} of {summary['total']} response parts are checked ({percent:.0f}%)")
        wanted = self.config.option.api_mutation_fail_under
        if wanted is not None and 100 * summary["checked"] < wanted * max(summary["total"], 1):
            out.line(f"FAILED: under the {wanted:g}% set by --api-mutation-fail-under", red=True)
