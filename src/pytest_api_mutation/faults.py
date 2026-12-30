"""The faults that are put into a JSON response, one at a time."""

import copy
from dataclasses import dataclass
from typing import Any

CHANGED, REMOVED, EMPTIED, STATUS = "changed", "removed", "emptied", "status 500"
Step = str | int


@dataclass(frozen=True)
class Fault:
    kind: str
    path: tuple[Step, ...] = ()

    @property
    def field(self) -> str:
        """A readable place, such as $.items[].price. List positions are left out."""
        return "$" + "".join("[]" if isinstance(s, int) else f".{s}" for s in self.path)

    def apply(self, data: Any) -> Any:
        """Returns a damaged copy. Data without this field comes back unchanged."""
        data = copy.deepcopy(data)
        if self.kind == STATUS:
            return data
        if not self.path:
            return _damage(self.kind, data)
        holder = data
        try:
            for step in self.path[:-1]:
                holder = holder[step]
            last = self.path[-1]
            if self.kind == REMOVED:
                del holder[last]
            else:
                holder[last] = _damage(self.kind, holder[last])
        except (KeyError, IndexError, TypeError):
            pass
        return data


def _damage(kind: str, value: Any) -> Any:
    """A wrong value of the same type, so that only a real check notices it."""
    if kind == EMPTIED:
        return []
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return value + "x"
    return "x"  # null becomes a value


def faults_for(data: Any) -> list[Fault]:
    """Every fault for one response. Only the first entry of each list is damaged."""
    found = [Fault(STATUS)]

    def visit(value: Any, path: tuple[Step, ...]) -> None:
        if isinstance(value, dict) and value:
            for key, child in value.items():
                visit(child, (*path, key))
        elif isinstance(value, list) and value:
            found.append(Fault(EMPTIED, path))
            visit(value[0], (*path, 0))
        elif not isinstance(value, (dict, list)):
            found.append(Fault(CHANGED, path))
            if path and isinstance(path[-1], str):
                found.append(Fault(REMOVED, path))

    visit(data, ())
    return found
