# Publishing `fast2dev-dbt-runner`

| Field | Value |
|-------|-------|
| Distribution name | `fast2dev-dbt-runner` |
| Import package | `fast2dev_dbt_runner` |
| Console scripts | none (library only) |
| PyPI | https://pypi.org/project/fast2dev-dbt-runner/ |
| Source | https://github.com/m7xlab/fast2.dev-platform/tree/main/services/dbt/workflow-runner |

## How fast2.dev installs it

The Airflow chart installs the runner at pod start from PyPI, pinned in
`platform/charts/data_services_charts/data_orchestration/template_values.yaml`:

```text
fast2dev-dbt-runner==1.1.1
```

`scripts/versions.py sync` sets that pin to the released runner version in
every release PR, and CI fails while it differs.

## Release steps

1. Set the new version in `pyproject.toml` and add a `CHANGELOG.md` section.
2. Build and check, from `services/dbt/workflow-runner`:

   ```bash
   ./upload_to_pypi.sh
   ```

3. Upload with a PyPI API token supplied only through the environment:

   ```bash
   export TWINE_USERNAME=__token__
   read -s TWINE_PASSWORD && export TWINE_PASSWORD
   ./upload_to_pypi.sh --upload
   ```

4. Verify:

   ```bash
   pip install fast2dev-dbt-runner==<version>
   python -c "import fast2dev_dbt_runner; print(fast2dev_dbt_runner.__version__)"
   ```

Never commit a token or a `.pypirc` file. A published version can never be uploaded again,
even after deleting it on PyPI, so a broken release is yanked and followed by a new version.
