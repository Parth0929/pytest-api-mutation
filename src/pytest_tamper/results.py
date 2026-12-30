"""Gathers what each test noticed, and sums it up per field."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .faults import CHANGED, EMPTIED, REMOVED, STATUS

CHECKED, PRESENCE, MISSED = "checked", "presence only", "not checked"
_ID = re.compile(r"\d+|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9a-f]{24,64}", re.I)


def endpoint(method: str, url: str) -> str:
    """GET /users/{id}: ids and the query are left out, so that similar calls group."""
    path = urlsplit(url).path or "/"
    return f"{method} " + "/".join("{id}" if _ID.fullmatch(s) else s for s in path.split("/"))


@dataclass
class Results:
    """`trials` holds one plain dict per fault, so that xdist workers can send them."""

    trials: list[dict] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # test -> reason
    capped: dict[str, int] = field(default_factory=dict)  # test -> faults not tried

    def merge(self, data: dict) -> None:
        self.trials += data["trials"]
        self.skipped |= data["skipped"]
        self.capped |= data["capped"]

    def as_dict(self) -> dict:
        return {"trials": self.trials, "skipped": self.skipped, "capped": self.capped}

    def endpoints(self) -> dict[str, dict[str, str]]:
        """endpoint -> part of the response -> checked, presence only or not checked."""
        noticed: dict[tuple[str, str], dict[str, bool]] = {}
        for trial in self.trials:
            part = "status code" if trial["kind"] == STATUS else trial["field"]
            if trial["kind"] == EMPTIED:
                part += " (empty list)"
            kinds = noticed.setdefault((trial["endpoint"], part), {})
            kinds[trial["kind"]] = kinds.get(trial["kind"], False) or trial["noticed"]
        table: dict[str, dict[str, str]] = {}
        for (place, part), kinds in sorted(noticed.items()):
            if any(seen for kind, seen in kinds.items() if kind in (CHANGED, EMPTIED, STATUS)):
                state = CHECKED
            else:
                state = PRESENCE if kinds.get(REMOVED) else MISSED
            table.setdefault(place, {})[part] = state
        return table

    def blind_tests(self) -> dict[str, int]:
        """Tests that passed with every fault, and how many faults that was."""
        seen: dict[str, list[bool]] = {}
        for trial in self.trials:
            seen.setdefault(trial["test"], []).append(trial["noticed"])
        return {test: len(noticed) for test, noticed in seen.items() if not any(noticed)}

    def score(self) -> tuple[int, int]:
        states = [state for parts in self.endpoints().values() for state in parts.values()]
        return states.count(CHECKED), len(states)

    def summary(self) -> dict:
        checked, total = self.score()
        return {"checked": checked, "total": total, "endpoints": self.endpoints(),
                "blind_tests": self.blind_tests(), "skipped": self.skipped, "capped": self.capped}
