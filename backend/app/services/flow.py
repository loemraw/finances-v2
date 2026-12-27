"""Where money came from and where it went: the budget's figures between any two days, as a flow.

Each place that brought money is a source. All of that is one sum, which goes on to groups such as
Food and from there to the categories in them, or stays.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from datetime import date, timedelta
from decimal import Decimal, localcontext

from ..books import Books
from ..money import plain
from ..schemas import FlowLinkOut, FlowNodeOut, FlowOut, FlowPartOut, Kind
from .errors import DomainValidationError
from .overview import is_category
from .tally import Places, Tally

# Enough to add up the largest amounts without rounding.
_DIGITS = 100
_IN, _LEFT, _BEFORE = "in", "left", "before"


def read_flow(books: Books, since: date, until: date) -> FlowOut:
    """Both days are included."""
    if since > until:
        raise DomainValidationError("The first day can't be after the last one.")
    return books.at_once(lambda: _read(books, since, until))


def _read(books: Books, since: date, until: date) -> FlowOut:
    # Later transactions don't count yet, and there may be no day after the last one.
    tally = Tally(books, since, min(until, date.today()) + timedelta(days=1))
    questions = tally.questions
    answers = books.outputs(*questions.values()) if questions else []
    tally.read(dict(zip(questions, answers, strict=True)))
    money_in, money_out = tally.add_up([tally.ins, tally.outs])
    with localcontext(prec=_DIGITS):
        drawing = _Drawing(tally)
        return FlowOut.model_validate(
            {
                "from": str(since),
                "to": str(until),
                "in": tally.total(money_in),
                "out": tally.total(money_out),
                "left": tally.total(tally.left),
                "nodes": drawing.nodes,
                "links": drawing.links,
            }
        )


class _Drawing:
    """The figures as nodes and links. What has no price can't be drawn."""

    def __init__(self, tally: Tally) -> None:
        self.nodes: list[FlowNodeOut] = []
        self.links: list[FlowLinkOut] = []
        self._tally = tally
        self._places = tally.places
        self._ins = self._sizes(tally.ins)
        outs = self._sizes(tally.outs)
        if not self._ins and not outs:
            return
        money_in, money_out = _sum(self._ins.values()), _sum(outs.values())

        for name, size in _largest_first(self._ins):
            self._add(f"in:{name}", self._places.title(name), size, 0, self._search({name}, name))
            self._link(f"in:{name}", _IN, size)
        if money_out > money_in:
            self._add(_BEFORE, "What was there", money_out - money_in, 0)
            self._link(_BEFORE, _IN, money_out - money_in)
        # Together with what was there, it's all that went out.
        middle = "Money out" if money_out > money_in else "Money in"
        self._add(_IN, middle, max(money_in, money_out), 1)

        groups: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
        for name, size in outs.items():
            groups[self._places.group_of(name)][name] = size
        for group, size in _largest_first({name: _sum(m.values()) for name, m in groups.items()}):
            self._add_group(group, size, groups[group])
        if money_in > money_out:
            self._add(_LEFT, "Left over", money_in - money_out, 2)
            self._link(_IN, _LEFT, money_in - money_out)
        self.nodes.sort(key=lambda node: node.column)

    def _add_group(self, group: str, size: Decimal, members: Mapping[str, Decimal]) -> None:
        query = self._search_all(group, self._places.group_of)
        self._add(f"group:{group}", self._places.title(group), size, 2, query)
        self._link(_IN, f"group:{group}", size)
        if members.keys() == {group}:
            return
        lines: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
        for name, part in members.items():
            lines[self._places.line_in_group(name)][name] = part
        for line, part in _largest_first({name: _sum(m.values()) for name, m in lines.items()}):
            label = _name_in(group, line, lines.keys(), self._places)
            query = self._search_all(line, self._places.line_in_group)
            parts = [] if len(lines[line]) < 2 else self._parts(label, line, lines[line])
            self._add(f"out:{line}", label, part, 3, query, parts)
            self._link(f"group:{group}", f"out:{line}", part)

    def _parts(self, label: str, line: str, members: Mapping[str, Decimal]) -> list[FlowPartOut]:
        return [
            FlowPartOut(
                label=f"{label} itself"
                if name == line
                else _name_in(line, name, members.keys(), self._places),
                value=plain(size),
                query=self._search({name}, name),
            )
            for name, size in _largest_first(members)
        ]

    def _search_all(self, line: str, line_of: Callable[[str], str]) -> str:
        """Finds everything in a line, except places that brought money. Those are sources."""
        known = self._places.all | {line}
        whole = {name for name in known if line_of(name) == line}
        return self._search(whole - self._ins.keys(), line)

    def _sizes(self, names: Iterable[str]) -> dict[str, Decimal]:
        happened, main = self._tally.happened, self._tally.main
        return {name: abs(happened[name][main]) for name in names if main in happened[name]}

    def _search(self, names: Set[str], line: str) -> str:
        return self._tally.search(self._places.pattern(names, line))

    def _add(
        self,
        id: str,
        label: str,
        value: Decimal,
        column: int,
        query: str | None = None,
        parts: Sequence[FlowPartOut] = (),
    ) -> None:
        node = FlowNodeOut(
            id=id, label=label, value=plain(value), column=column, query=query, parts=list(parts)
        )
        self.nodes.append(node)

    def _link(self, source: str, target: str, value: Decimal) -> None:
        self.links.append(FlowLinkOut(source=source, target=target, value=plain(value)))


def _name_in(group: str, name: str, members: Set[str], places: Places) -> str:
    """What a place is called next to its group, as in the parts of a line on Budgets."""
    if name == group:
        return f"{places.title(name)} itself"
    if is_category(name):
        inside = name.startswith(f"{group}:")
        return name[len(group) + 1 :].replace(":", ": ") if inside else places.title(name)
    loans = [member for member in members if places.kind(member) == Kind.LOAN]
    if name not in loans:
        return places.title(name)
    return f"Principal of {places.title(name)}" if len(loans) > 1 else "Principal"


def _largest_first(sizes: Mapping[str, Decimal]) -> Sequence[tuple[str, Decimal]]:
    return sorted(sizes.items(), key=lambda one: (-one[1], one[0]))


def _sum(numbers: Iterable[Decimal]) -> Decimal:
    return sum(numbers, Decimal(0))
