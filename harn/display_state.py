SPEC_PHASES = ("SPEC_DRAFTING", "RECORDING_SPEC")
PREPARATION = {"EXPLORE": "Explore preparation", "PRE_DRAFT_ASK": "Ask preparation"}


def display(state: str, mode: str | None = None) -> str:
    if state in SPEC_PHASES:
        return "Spec"
    if state in {"NEW", "PREPARING"} and mode != "CHOICE":
        return PREPARATION.get(mode, "Spec")
    return state


def display_sql(state: str, mode: str) -> str:
    paths = " ".join(f"WHEN '{key}' THEN '{label}'" for key, label in PREPARATION.items())
    return (f"CASE WHEN {state} IN {SPEC_PHASES} THEN 'Spec' "
            f"WHEN {state} IN ('NEW','PREPARING') AND {mode} IS NOT 'CHOICE' "
            f"THEN CASE {mode} {paths} ELSE 'Spec' END ELSE {state} END")
