import sys


def main() -> None:
    try:
        from work_manager.interfaces.cli import main as cli
    except ModuleNotFoundError as exc:
        if exc.name != "typer":
            raise
        print(
            "Install aixand-work-manager[cli] to use the work-manager command.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    cli()


if __name__ == "__main__":
    main()
