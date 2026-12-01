# MR Validation

This repository uses automated validation to keep merge requests reviewable.

## MR Description Validation

The `validate-mr-description` job in `.gitlab-ci.yml` checks:

1. **Summary Section** - Must contain at least 20 characters of actual content (not just template text)
2. **Type of Change** - At least one checkbox must be checked

New merge requests start from `.gitlab/merge_request_templates/Default.md`.

## How It Works

- The validation runs in every merge request pipeline
- If validation fails, the job log explains what needs to be fixed
- Editing the description does not start a pipeline: run the pipeline again after fixing it

## Making Checks Required

1. Go to **Settings** → **Merge requests**
2. Enable **Pipelines must succeed**
3. Save changes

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

The `pr-agent` job runs [PR-Agent](https://github.com/the-pr-agent/pr-agent) in every merge request pipeline.
It needs the masked CI/CD variables `GEMINI_API_KEY` and `PR_AGENT_GITLAB_TOKEN` (an access token
with the `api` scope). Review rules are in `.pr_agent.toml` and project context in `AGENTS.md`,
both read from the default branch.
