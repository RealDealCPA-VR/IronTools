"""A custom metric: how much of the description text a parser preserved (higher is better)."""


def description_chars(case_input, output, expected):
    if not isinstance(output, dict):
        return 0.0
    return float(len(str(output.get("description", ""))))
