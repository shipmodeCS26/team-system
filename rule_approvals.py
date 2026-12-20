"""Approval records for client rule packages: the one place they are kept (Issue #70).

Each record is public-safe: who approved (role), when, the exact rule-package version that
was approved, and a reference to the private evidence. No private content belongs here.

The version must equal the package's `version` (a hash of the rules being run). When a
package changes, its version changes, and the old approval no longer applies until a new
record is added. See `client_rules.approval_status`.
"""

APPROVALS: dict[str, dict] = {
    # "muravai": {"approver_role": "...", "date": "YYYY-MM-DD", "version": "<RULES.version>",
    #             "evidence_ref": "..."},  # not on file yet (blueprint C10 / D7)
}
