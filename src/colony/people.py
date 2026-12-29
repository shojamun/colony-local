"""The agents' names, for the people who look at the floor. What they wear is in `wardrobe`.

They chose them themselves: each was asked in turn, told what it does and which were taken. The
models aren't told: with a name and words on what to care about before every request, the front
desk and the quality check did as well as before, and squad leads split requests worse (38 of 52
right, not 42 of 53; December 2026). The others weren't measured.
"""

from __future__ import annotations

from colony.schemas import Role

# one for each squad, for those who work in squads
NAMES: dict[Role, tuple[str, ...]] = {
    Role.FRONT_DESK: ("Lumi",),
    Role.MANAGER: ("Ember",),
    Role.SQUAD_LEAD: ("Koda", "Rune", "Juno", "Silo", "Riven", "Hollis"),
    Role.EXECUTOR: ("Vesper", "Cedar", "Astra", "Bram", "Zale", "Fenn"),
    Role.TESTER: ("Sola", "Puck", "Wren", "Lyra", "Oren", "Mica"),
    Role.RESEARCHER: ("Arlo",),
    Role.QUALITY: ("Thistle",),
    Role.ART_DIRECTOR: ("Fable",),
    Role.BEST_PRACTICE: ("Cairn",),
    Role.REPORTER: ("Marrow",),
    Role.EFFICIENCY: ("Quill",),
    Role.LOG_REVIEWER: ("Flint",),
    Role.UI_DESIGNER: ("Moss",),
    Role.UI_INSPECTOR: ("Nova",),
    Role.AUDITOR: ("Echo",),
}


def role_of(agent: str) -> Role | None:
    """The role behind a name on the floor, such as "lead-2"."""
    base = agent.partition("-")[0]
    base = "squad_lead" if base == "lead" else base
    return Role(base) if base in list(Role) else None


def called(agent: str) -> str:
    """Their name, or "". There can be more squads than names, so these come round again."""
    role, squad = role_of(agent), agent.partition("-")[2]
    if role is None:
        return ""
    names = NAMES[role]
    return names[(int(squad) - 1) % len(names) if squad.isdigit() else 0]
