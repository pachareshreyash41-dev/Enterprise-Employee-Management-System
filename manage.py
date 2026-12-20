"""
Django's command-line utility for administrative tasks.
"""

import os
import sys


def main() -> None:
    """Run administrative commands."""

    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE",
        "config.settings.development",
    )

    try:
        from django.core.management import execute_from_command_line

    except ImportError as exc:
        raise ImportError(
            "Django could not be imported. Install the project "
            "dependencies using:\n"
            "python -m pip install -r requirements/development.txt"
        ) from exc

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
