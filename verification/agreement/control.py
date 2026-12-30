"""Named comparator failures required of the RTL and mapped mutants."""

import re

# Every program with a taken conditional branch, and the comparator's own
# controls (they start from traces that agree).
MUST_FAIL = ("agree_taken_jz", "agree_control_flow", "agree_helper_ret",
             "agree_cmp_branch_irq", "agree_reserved_operand",
             "agree_wrap_fetch", "comparator_rejects_altered_traces")
# What a comparator report looks like (agreement.compare): the cycle, and
# the field or the row shift.
REPORT = re.compile(r"cycle \d+(, field [\w\[\]]+|: the RTL trace)")


def missed_named_tests(tests: dict, excerpt=str) -> dict:
    """Return the reason each required test missed a comparator failure.

    Format the first 120 characters of an unrelated failure with `excerpt`.
    A missing or null message has an empty excerpt.
    """
    missed = {}
    for name in MUST_FAIL:
        test = tests.get(name)
        if test is None:
            missed[name] = "absent"
            continue
        message = test.get("error_message") or ""
        if test["status"] != "failed":
            missed[name] = test["status"]
        elif not REPORT.search(message):
            missed[name] = (f"failed for another reason: "
                            f"{excerpt(message[:120])}")
    return missed
