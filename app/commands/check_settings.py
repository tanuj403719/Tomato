"""Checks the settings before anything starts.

    uv run python -m app.commands.check_settings

In production, Docker Compose runs it before all other containers. Without it, a
forgotten "change-me" would be noticed too late: PostgreSQL stores its password at the
very first start, and correcting the file afterwards would no longer change it.
"""

import sys

from pydantic import ValidationError

from app.core.config import Settings


# Turns an error of Pydantic into short lines for people.
def describe_problems(error: ValidationError) -> list[str]:
    """Return one line for each problem, without the rejected values.

    Args:
        error: What was wrong with the settings.

    Returns:
        For example ``["JWT_SECRET is a public example value"]``.
    """
    lines = []
    for problem in error.errors(include_url=False, include_input=False):
        # Rules about several settings together have no name, but name them in the text.
        name = ".".join(str(part) for part in problem["loc"]).upper()
        message = problem["msg"].removeprefix("Value error, ")
        if problem["type"] == "too_short":
            # Pydantic speaks of "items after validation".
            message = f"must have at least {problem['ctx']['min_length']} characters"
        # One rule reports everything it has found, separated by semicolons.
        lines += [f"{name}: {part}" if name else part for part in message.split("; ")]
    return lines


# Checks the settings.
def main() -> int:
    """Read the settings like the real programs do, and say whether they can be used.

    Returns:
        0 if everything is fine, otherwise 1. Compose starts nothing else then.
    """
    try:
        settings = Settings()
    except ValidationError as error:
        print("These settings must be corrected:", file=sys.stderr)
        for line in describe_problems(error):
            print(f"  - {line}", file=sys.stderr)
        # The rules about several settings are only checked if each one is valid alone.
        print("Then check again: there may be more.", file=sys.stderr)
        return 1
    print(f"The settings are fine (APP_ENV={settings.app_env})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
