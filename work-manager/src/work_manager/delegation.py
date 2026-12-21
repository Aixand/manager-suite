"""Static, typed bindings from a public operation to its transaction-local service."""

from collections.abc import Callable
from functools import wraps
from typing import Concatenate, Generic, ParamSpec, TypeVar

Owner = TypeVar("Owner")
Service = TypeVar("Service")
P = ParamSpec("P")
R = TypeVar("R")


class Methods(Generic[Owner, Service]):
    """Bind explicit methods while retaining their signatures and source metadata."""

    def __init__(self, resolve: Callable[[Owner], Service]) -> None:
        self.resolve = resolve

    def __call__(
        self, operation: Callable[Concatenate[Service, P], R]
    ) -> Callable[Concatenate[Owner, P], R]:
        @wraps(operation)
        def dispatch(owner: Owner, /, *args: P.args, **kwargs: P.kwargs) -> R:
            return operation(self.resolve(owner), *args, **kwargs)

        return dispatch
