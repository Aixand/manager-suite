"""Generate the public OpenAPI document with no database access."""

import json

from work_manager.interfaces.rest import create_app
from work_manager.interfaces.settings import ServerSettings


def main() -> None:
    specification = create_app(ServerSettings()).openapi()
    print(json.dumps(specification, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
