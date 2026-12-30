"""Compares what should exist (inventory) with what is reporting (monitoring).

It reports differences and never decides which side is right. A server that was removed and a
server that crashed look the same from here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Server:
    """One server, as one side sees it. None means that side does not know."""

    name: str
    customer: str | None = None
    ip: str | None = None
    gpus: int | None = None
    status: str = "active"
    # Network ports. In inventory: name -> what it is cabled to. In monitoring: name -> state.
    ports: dict[str, str] | None = None


@dataclass(frozen=True)
class Difference:
    server: str
    what: str
    inventory: str
    monitoring: str


def compare(
    recorded: dict[str, Server], monitored: dict[str, Server], silent: set[str]
) -> tuple[list[Difference], list[str]]:
    """Return the differences, and what could not be compared.

    `silent` holds servers whose exporter does not answer. Their GPU count is unknown, not zero.
    """
    differences: list[Difference] = []
    unknown: list[str] = []
    for name in sorted(recorded.keys() | monitored.keys()):
        want, have = recorded.get(name), monitored.get(name)
        if want is None:
            differences.append(Difference(name, "server", "not recorded", "reporting"))
            continue
        if want.status != "active":
            # Planned, offline or retired servers should be silent. One that still reports matters.
            if have is not None:
                differences.append(Difference(name, "server", want.status, "reporting"))
            continue
        if have is None:
            differences.append(Difference(name, "server", "active", "not monitored"))
            continue
        for what, a, b in (
            ("customer", want.customer, have.customer),
            ("IP address", want.ip, have.ip),
        ):
            if a is None or b is None:
                side = "NetBox" if a is None else "monitoring"
                unknown.append(f"{name}: {side} has no {what}")
            elif a != b:
                differences.append(Difference(name, what, a, b))
        if name in silent:
            unknown.append(f"{name}: exporter is down, GPU count unknown")
        elif want.gpus is None:
            unknown.append(f"{name}: NetBox has no expected GPU count")
        elif want.gpus != (have.gpus or 0):
            differences.append(Difference(name, "GPUs", str(want.gpus), str(have.gpus or 0)))
        _ports(want, have, differences, unknown)
    return differences, unknown


def _ports(want: Server, have: Server, differences: list[Difference], unknown: list[str]) -> None:
    if want.ports is None or have.ports is None:
        side = "NetBox" if want.ports is None else "monitoring"
        unknown.append(f"{want.name}: {side} has no network ports")
        return
    for port in sorted(want.ports.keys() | have.ports.keys()):
        recorded, state = want.ports.get(port), have.ports.get(port, "not reporting")
        if recorded is None:
            differences.append(Difference(want.name, port, "not recorded", state))
        elif state != "up":
            differences.append(Difference(want.name, port, recorded, state))
