#!/bin/bash
#

#Exit on error
set -o errexit

#Error handling
catch() {
    echo 'catching!'
    if [ "$1" != "0" ]; then
    # error handling goes here
    echo "Error $1 occurred on $2"
    exit 1
    fi
}

echo 'Starting dbt labeling add procedure on BigQuery Datasets.'
echo 'Checking dependencies.'

echo "Compiling DBT Project - Manifest."

if [ ! -f "./target/manifest.json" ]; then
    dbt deps --quiet 2>&1
    dbt compile --target "${TARGET}"
else
    echo "Manifest file already exists. Skipping compilation."
fi



key="${DATASET_LABEL_KEY}"
value="${DATASET_LABEL_VALUE}"
echo "End DBT Compilation procedure."

echo "Preparing BQ Dataset list for labeling."
if [ -n "${E2E_MATCHED_TAGS}" ]; then
    echo "Filtering datasets by matched tags: ${E2E_MATCHED_TAGS}"
    TAG_FILTER=$(echo "${E2E_MATCHED_TAGS}" | tr ',' '\n' | jq -R . | jq -sc .)
    datasets=$(jq --argjson tags "${TAG_FILTER}" '.nodes[] | select(.resource_type == "model" or .resource_type == "seed") | select(.tags as $t | $tags | map(. as $tag | $t | any(. == $tag)) | any) | .schema' ./target/manifest.json | sort | uniq | tr -d '"')
    database=$(jq --argjson tags "${TAG_FILTER}" '.nodes[] | select(.resource_type == "model" or .resource_type == "seed") | select(.tags as $t | $tags | map(. as $tag | $t | any(. == $tag)) | any) | .database' ./target/manifest.json | sort | uniq | tr -d '"')
else
    datasets=$(jq '.nodes[] | select(.resource_type == "model" or .resource_type == "seed") | .schema' ./target/manifest.json | sort | uniq | tr -d '"')
    database=$(jq '.nodes[] | select(.resource_type == "model" or .resource_type == "seed") | .database' ./target/manifest.json | sort | uniq | tr -d '"')
fi
echo "List on Database ${database}:"
printf '%s\n' "${datasets[@]}"

if test -z "$datasets" 
then
      echo "No Schema's defined in dbt_project.yml file, taking from root - profile.yml"
      datasets=$(grep dataset < profiles.yml | tr -d ' ' | sort | uniq)
fi

echo "Extracting project = database value from DBT Target"

echo "Adding macro file to the dbt project catalog."
# YAML-parse macro-paths (flow or block list). The old one-line sed left
# macros_path empty and `mkdir ''` died on `macro-paths:\n- macros`.
macros_path=$(python3 - <<'PY'
from pathlib import Path
try:
    import yaml
    data = yaml.safe_load(Path("dbt_project.yml").read_text()) or {}
    paths = data.get("macro-paths") or ["macros"]
    if isinstance(paths, str):
        print((paths or "macros").strip() or "macros")
    elif isinstance(paths, list) and paths:
        print(str(paths[0]).strip() or "macros")
    else:
        print("macros")
except Exception:
    print("macros")
PY
)
macros_path=${macros_path:-macros}
if [ -z "$macros_path" ] || [ "$macros_path" = "null" ]; then
    macros_path=macros
fi
mkdir -p "$macros_path"
echo "Directory of dbt macros: $macros_path"
cp /usr/app/dbt/macros/generate_schema_labels.sql ./"$macros_path"

for dataset in ${datasets}
do
    echo "Adding label on BigQuery Dataset: " "$dataset"
    dbt run-operation --target "${TARGET}" update_dataset_labels --args '{"dataset_name": "'''"${dataset}"'''", "project": "'''"${database}"'''", "key": "'''"${key}"'''", "value": "'''"${value}"'''"}' || true

done

#Catch the Error
trap 'catch $? $LINENO' EXIT

#Exit