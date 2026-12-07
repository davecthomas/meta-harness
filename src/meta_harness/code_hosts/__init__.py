"""Muxxy's code host: one interface (`base.CodeHost`) and its GitHub adapter (docs/specs/service-classes/09-code-host.md).

    host = code_hosts.of(work)
    runs = await host.check_runs(repo, sha)

`of()` with no work follows the work in effect at each call. The types every call answers with are named here, and
so are the adapter's helpers that read text or run git in a workspace and call no host, such as `pr_number`.
"""

from typing import TYPE_CHECKING, Any

from meta_harness.code_hosts import github
from meta_harness.code_hosts.base import (
    CodeHostError,
    AlertsPartlyRead,
    Ticket,
    Published,
    WorkflowChange,
    ApprovalNeeded,
    CheckRun,
    ChecksState,
    PullRequest,
    Release,
    CodeHost,
)
from meta_harness.code_hosts.github import GitHub
from meta_harness.work import Work

if TYPE_CHECKING:
    from meta_harness.code_hosts.github import (
        PR_LABEL as PR_LABEL,
        COMMIT_NAME as COMMIT_NAME,
        COMMIT_EMAIL as COMMIT_EMAIL,
        TICKET_PATTERN as TICKET_PATTERN,
        GITHUB_REPO_PATTERN as GITHUB_REPO_PATTERN,
        READ_CODE as READ_CODE,
        WRITE_CODE as WRITE_CODE,
        READ_ISSUES as READ_ISSUES,
        OPEN_PULL_REQUEST as OPEN_PULL_REQUEST,
        READ_CHECKS as READ_CHECKS,
        REVIEW as REVIEW,
        READ_PULL_REQUEST as READ_PULL_REQUEST,
        READ_ACTIONS as READ_ACTIONS,
        READ_CODE_ALERTS as READ_CODE_ALERTS,
        READ_DEPENDENCY_ALERTS as READ_DEPENDENCY_ALERTS,
        NOT_GRANTED as NOT_GRANTED,
        ALERTS_OFF as ALERTS_OFF,
        RATE_LIMITED as RATE_LIMITED,
        REFUSED_POST as REFUSED_POST,
        ALERT_KINDS as ALERT_KINDS,
        WRITE_ACTIONS as WRITE_ACTIONS,
        ACTIONS_RUN as ACTIONS_RUN,
        PASSING_CONCLUSIONS as PASSING_CONCLUSIONS,
        PR_URL_PATTERN as PR_URL_PATTERN,
        CHECK_SUMMARY_CHARS as CHECK_SUMMARY_CHARS,
        alerts_setup as alerts_setup,
        NO_WORKFLOWS_HERE as NO_WORKFLOWS_HERE,
        workflow_change as workflow_change,
        LOCAL_USES as LOCAL_USES,
        MAX_ACTION_FILES as MAX_ACTION_FILES,
        apps as apps,
        WORKFLOWS_DIR as WORKFLOWS_DIR,
        ACTIONS_DIR as ACTIONS_DIR,
        WORKFLOW_PUSH_REFUSED as WORKFLOW_PUSH_REFUSED,
        CLONE_DONE as CLONE_DONE,
        is_local as is_local,
        refuse_unlisted_local as refuse_unlisted_local,
        reader as reader,
        branch_at as branch_at,
        created_files as created_files,
        committed_files as committed_files,
        pr_number as pr_number,
        ACTIONS_APP as ACTIONS_APP,
        DEPENDABOT_JOB as DEPENDABOT_JOB,
        DEPENDABOT_EVENT as DEPENDABOT_EVENT,
        DEPENDABOT_PATH as DEPENDABOT_PATH,
        READ_RUNS_MOST as READ_RUNS_MOST,
        JOB_LOG_CHARS as JOB_LOG_CHARS,
        JOB_LOGS_MOST as JOB_LOGS_MOST,
        LOG_STAMP as LOG_STAMP,
        LOG_ERROR as LOG_ERROR,
        log_tail as log_tail,
        checks_state as checks_state,
        REOPEN_TRIES as REOPEN_TRIES,
        REOPEN_WAIT_SECONDS as REOPEN_WAIT_SECONDS,
        COVERAGE_MARK as COVERAGE_MARK,
        COVERAGE_CHARS as COVERAGE_CHARS,
        COVERAGE_AUTHOR as COVERAGE_AUTHOR,
        checkout as checkout,
        MERGE as MERGE,
        COMPARE_FILES as COMPARE_FILES,
        BROUGHT as BROUGHT,
        HUNK as HUNK,
        hunk_lines as hunk_lines,
        recorded_head as recorded_head,
        merge_local as merge_local,
        run_git as run_git,
        refuse_nested_repos as refuse_nested_repos,
        DIFF_CHARS as DIFF_CHARS,
        workspace_diff as workspace_diff,
    )

# Read from the adapter's module when asked for, so a test that replaces one there replaces it for every caller.
HELPERS = frozenset(
    {
        "PR_LABEL",
        "COMMIT_NAME",
        "COMMIT_EMAIL",
        "TICKET_PATTERN",
        "GITHUB_REPO_PATTERN",
        "READ_CODE",
        "WRITE_CODE",
        "READ_ISSUES",
        "OPEN_PULL_REQUEST",
        "READ_CHECKS",
        "REVIEW",
        "READ_PULL_REQUEST",
        "READ_ACTIONS",
        "READ_CODE_ALERTS",
        "READ_DEPENDENCY_ALERTS",
        "NOT_GRANTED",
        "ALERTS_OFF",
        "RATE_LIMITED",
        "REFUSED_POST",
        "ALERT_KINDS",
        "WRITE_ACTIONS",
        "ACTIONS_RUN",
        "PASSING_CONCLUSIONS",
        "PR_URL_PATTERN",
        "CHECK_SUMMARY_CHARS",
        "alerts_setup",
        "NO_WORKFLOWS_HERE",
        "workflow_change",
        "LOCAL_USES",
        "MAX_ACTION_FILES",
        "apps",
        "WORKFLOWS_DIR",
        "ACTIONS_DIR",
        "WORKFLOW_PUSH_REFUSED",
        "CLONE_DONE",
        "is_local",
        "refuse_unlisted_local",
        "reader",
        "branch_at",
        "created_files",
        "committed_files",
        "pr_number",
        "ACTIONS_APP",
        "DEPENDABOT_JOB",
        "DEPENDABOT_EVENT",
        "DEPENDABOT_PATH",
        "READ_RUNS_MOST",
        "JOB_LOG_CHARS",
        "JOB_LOGS_MOST",
        "LOG_STAMP",
        "LOG_ERROR",
        "log_tail",
        "checks_state",
        "REOPEN_TRIES",
        "REOPEN_WAIT_SECONDS",
        "COVERAGE_MARK",
        "COVERAGE_CHARS",
        "COVERAGE_AUTHOR",
        "checkout",
        "MERGE",
        "COMPARE_FILES",
        "BROUGHT",
        "HUNK",
        "hunk_lines",
        "recorded_head",
        "merge_local",
        "run_git",
        "refuse_nested_repos",
        "DIFF_CHARS",
        "workspace_diff",
    }
)


def __getattr__(name: str) -> Any:
    if name in HELPERS:
        return getattr(github, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def of(work: Work | None = None) -> GitHub:
    """The code host for this work, or with none, for whatever work is in effect when each call is made."""
    return GitHub(work)


__all__ = [
    "CodeHostError",
    "AlertsPartlyRead",
    "Ticket",
    "Published",
    "WorkflowChange",
    "ApprovalNeeded",
    "CheckRun",
    "ChecksState",
    "PullRequest",
    "Release",
    "CodeHost",
    "GitHub",
    "github",
    "of",
]
