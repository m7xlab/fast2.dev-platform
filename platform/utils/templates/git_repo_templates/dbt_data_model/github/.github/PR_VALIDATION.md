# PR Validation

This repository uses automated validation to keep pull requests reviewable.

## PR Description Validation

The `validate-pr-description.yml` workflow checks:

1. **Summary Section** - Must contain at least 20 characters of actual content (not just template text)
2. **Type of Change** - At least one checkbox must be checked

## How It Works

- The validation runs automatically when a PR is opened, updated, or edited
- If validation fails, a comment will be posted on the PR explaining what needs to be fixed
- The check will show as ❌ Failed until the PR description is properly filled out
- Once fixed, the validation comment is automatically removed

## Making Checks Required

To require the validation before merging:

1. Go to **Repository Settings** → **Branches**
2. Add or edit branch protection rules for your main branch (e.g., `main`, `master`)
3. Under **Require status checks to pass before merging**, enable it
4. Add the checks `validate-pr-description` and `submit` (dbt CI) to the list
5. Save changes

## What Counts as "Filled Out"

✅ **Valid:**
- Summary with actual description text (e.g., "Add new mart model for refund tracking")
- At least one Type of Change checkbox checked

❌ **Invalid:**
- Empty summary section
- Only template comments/placeholders
- No Type of Change selected
- Just "Closes #" without description

## AI Review

`pr-agent.yml` runs [PR-Agent](https://github.com/the-pr-agent/pr-agent) on every pull request.
It needs the repository secret `GEMINI_API_KEY`. Review rules are in `.pr_agent.toml` and
project context in `AGENTS.md`, both read from the default branch.

## Notes

- PR Agent will automatically enhance your description with detailed file walkthroughs
- You still need to provide the initial summary yourself
- Validation checkboxes (under "Validation") are optional and don't affect validation
- Reviewer Notes and Additional Context are optional
