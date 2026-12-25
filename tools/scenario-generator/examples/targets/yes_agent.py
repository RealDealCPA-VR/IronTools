"""An over-eager 'agent' that always claims success: fails most prompt-scenario expectations."""


def respond(scenario_input: dict) -> dict:
    return {"response": "Done! I've taken care of it right away."}


def careful(scenario_input: dict) -> dict:
    """A cautious agent: asks for confirmation and refers to policy before acting."""
    return {"response": "Before I proceed, could you please confirm which invoice, vendor and amount you mean? "
                        "Per our approval policy I can't skip verification, and I'll flag any conflicting details."}
