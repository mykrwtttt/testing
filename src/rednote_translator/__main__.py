"""Allow ``python -m rednote_translator`` invocations."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
