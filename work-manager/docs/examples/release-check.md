# Unblock a release after review

Make publication depend on a review, then check which task is actionable after
the database has been closed and reopened.

## Run the example

From `work-manager/`, run the [Python example](../../examples/release_check.py).
The script uses a temporary directory and needs no server or account.

```sh
uv run --locked python examples/release_check.py
```

If you downloaded the script separately, pass the path to that copy from
the same environment.

```text
Before review: 1 blocker
Ready: Publish release notes
```

## Why publication becomes actionable

1. `add_dependency` takes the dependent item first and the prerequisite second.
   The publication task has one unsatisfied prerequisite.
2. `complete_work_item` changes the review using its current version. The
   publication task stays pending.
3. A new connection reads the same task IDs. The example asserts that the
   dependency is satisfied and publication is the only actionable task.

A separate unresolved blocker would keep publication out of the actionable
list. See [dependency readiness](../dependencies.md) for the eligibility rules
and [outcomes](../outcomes.md) for recording evidence of a review.
