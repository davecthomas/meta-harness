# 3. Issues bring their repos

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs part 2.

## Problem

Once the plan sets a goal's repos (part 2), an issue the operator picks, or one that joins late, may be in a repo the
plan never named.

## What we want

- An issue the operator picks brings its repo into the goal and its scope.
- In a planned goal, the plan gives a Jira issue with no `Repo:` line its repo, and approval records it on the issue's
  link in Muxxy. Muxxy leaves the Jira issue's text as it is.
- An issue that gains the goal's label after approval, in a repo the goal lacks, follows the existing rule for issues
  that join late. Inside the scope, it waits for Add to plan at Chill and Standard, and joins with its repo at
  Assertive and YOLO. Outside the scope, Muxxy holds it, with a button that adds the repo to the scope. At Assertive
  and YOLO, Muxxy sets it aside with the same button.
- Add issues and the Label field list the goal's repos first, then its scope.

| Need | Button | When |
|---|---|---|
| An issue that joins late is in a repo outside the scope | Add the repo to the scope | Chill and Standard. Set aside at Assertive and YOLO |

## Pull requests

1. **A picked issue brings its repo,** and approval records a Jira issue's repo on its link.
2. **Late issues,** with the hold outside the scope and its button, and the order of repos in Add issues and the
   Label field.

## Checks

- The principles tests ask the new need at Chill and Standard, and set it aside at Assertive and YOLO.
- A test that Muxxy writes nothing to a Jira issue's text when approval records its repo.
