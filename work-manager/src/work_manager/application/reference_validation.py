from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.work import ExternalReference


def reference_key(reference: ExternalReference) -> tuple[str, str | None, str | None]:
    return reference.uri.strip(), reference.revision, reference.anchor


def checked_reference(reference: ExternalReference) -> ExternalReference:
    uri = reference.uri.strip()
    try:
        locator = urlsplit(uri)
        query_names = {key.lower() for key, _ in parse_qsl(locator.query)}
        secret_keys = {
            "token",
            "access_token",
            "api_key",
            "password",
            "signature",
            "sig",
        }
        valid = bool(uri) and not any(ord(char) < 32 for char in uri)
        credentials = locator.password is not None or (
            locator.scheme in {"http", "https"} and locator.username is not None
        )
        if valid and not credentials and not query_names.intersection(secret_keys):
            return replace(reference, uri=uri)
    except ValueError:
        pass
    raise WorkManagerError(
        ErrorCode.INVALID_EXTERNAL_REFERENCE,
        "Provide a nonempty locator without embedded credentials",
    )


def checked_references(
    references: tuple[ExternalReference, ...],
) -> tuple[ExternalReference, ...]:
    unique: dict[tuple[str, str | None, str | None], ExternalReference] = {}
    for entry in references:
        value = checked_reference(entry)
        unique.setdefault(reference_key(value), value)
    return tuple(unique.values())
