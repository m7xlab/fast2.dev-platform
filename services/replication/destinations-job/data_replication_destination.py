import requests
from google.cloud import storage
from google.cloud.exceptions import NotFound
import os
import re
import json
import sys

# Function to create a GCS bucket with HMAC key
def create_prereq_bigquery_destination(project_id, region, hmac_sa_account, gcs_bucket_name):
    # Explicitly pass the project_id to the Google Cloud Storage client
    client = storage.Client(project=project_id)
    bucket = client.bucket(gcs_bucket_name)

    # Check if bucket exists and create if not
    try:
        bucket.reload()  # Attempts to retrieve bucket details to check existence
        print(f"Bucket {bucket.name} already exists.")
    except NotFound:
        # Bucket does not exist, so let's create it
        bucket = client.create_bucket(bucket, location=region)
        print(f"Bucket {bucket.name} created.")

    # Generate HMAC key for the service account
    hmac_key, secret = client.create_hmac_key(hmac_sa_account, project_id=project_id)
    print(f"HMAC Key created: Access ID: {hmac_key.access_id}")

    # Return details necessary for further use
    return {
        "bucket_name": bucket.name,
        "hmac_key_access_id": hmac_key.access_id,
        "hmac_key_secret": secret  # Store or use securely
    }

# Function to get Data Replication Service Workspace ID
def get_data_replication_workspace_id(base_url):
    url = f"{base_url}/v1/workspaces?includeDeleted=false&limit=20&offset=0"
    headers = {"accept": "application/json"}
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        data = response.json()
        return data["data"][0]["workspaceId"] if data["data"] else None
    return None


# Function to check if the BigQuery destination exists
def get_existing_data_replication_bigquery_destinations(base_url, workspace_id, project_id):
    url = f"{base_url}/v1/destinations?workspaceIds={workspace_id}&includeDeleted=false&limit=20&offset=0"
    headers = {"accept": "application/json"}
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        destinations = response.json().get('data', [])
        for destination in destinations:
            if destination.get('destinationType') == 'bigquery':
                config = destination.get('configuration', {})
                if config.get('project_id') == project_id:
                    print("Matching BigQuery destination found.")
                    return True
        print("No matching BigQuery destination found.")
        return False
    else:
        print(f"Failed to retrieve destinations: HTTP {response.status_code}")
        return False

# Function to create a BigQuery standard destination
def create_bigquery_destination(base_url, workspace_id, name, project_id, region, dataset_id, hmac_key_access_id, hmac_key_secret, gcs_bucket_name, gcs_bucket_path):
    url = f"{base_url}/v1/destinations"
    payload = {
        "configuration": {
            "destinationType": "bigquery",
            "dataset_location": region,
            "loading_method": {
                "method": "GCS Staging",
                "credential": {
                    "credential_type": "HMAC_KEY",
                    "hmac_key_access_id": hmac_key_access_id,
                    "hmac_key_secret": hmac_key_secret
                },
                "gcs_bucket_name": gcs_bucket_name,
                "gcs_bucket_path": gcs_bucket_path,
                "keep_files_in_gcs_bucket": "Delete all tmp files from GCS"
            },
            "project_id": project_id,
            "dataset_id": dataset_id
        },
        "workspaceId": workspace_id,
        "name": name
    }
    headers = {"accept": "application/json", "content-type": "application/json"}
    response = requests.post(url, json=payload, headers=headers)
    return response.status_code


# MotherDuck databases are not created on first write; create the configured one if it is missing
def ensure_motherduck_database(database, motherduck_token):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database or ""):
        print(f"Invalid MotherDuck database name: {database!r}")
        return False
    try:
        import duckdb
        with duckdb.connect("md:", config={"motherduck_token": motherduck_token, "home_directory": "/tmp"}) as con:
            existed = con.execute(
                "select count(*) from md_information_schema.databases where name = ?", [database]
            ).fetchone()[0]
            con.execute(f'CREATE DATABASE IF NOT EXISTS "{database}"')
        print(f"MotherDuck database {database} {'already exists' if existed else 'created'}.")
        return True
    except Exception as exc:
        print(f"Could not ensure MotherDuck database {database}: {str(exc).replace(motherduck_token, '***')[:300]}")
        return False


# The public API only accepts its built-in destination type names, so MotherDuck is created by definition id
def get_motherduck_definition_id(base_url, workspace_id):
    response = requests.get(f"{base_url}/v1/workspaces/{workspace_id}/definitions/destinations",
                            headers={"accept": "application/json"})
    if response.status_code != 200:
        print(f"Failed to retrieve destination definitions: HTTP {response.status_code}")
        return None
    for definition in response.json().get('data', []):
        if definition.get('name', '').lower() == 'motherduck':
            return definition.get('id')
    print("The MotherDuck destination connector is not installed in this workspace.")
    return None


# Function to check if the MotherDuck destination exists
def get_existing_data_replication_motherduck_destinations(base_url, workspace_id, database, definition_id):
    headers = {"accept": "application/json"}
    offset, limit = 0, 100
    while True:
        url = f"{base_url}/v1/destinations?workspaceIds={workspace_id}&includeDeleted=false&limit={limit}&offset={offset}"
        response = requests.get(url, headers=headers)
        if response.status_code != 200:
            print(f"Failed to retrieve destinations: HTTP {response.status_code}")
            return None
        destinations = response.json().get('data', [])
        for destination in destinations:
            if destination.get('definitionId') == definition_id and destination.get('configuration', {}).get('destination_path') == f"md:{database}":
                print("Matching MotherDuck destination found.")
                return True
        if len(destinations) < limit:
            print("No matching MotherDuck destination found.")
            return False
        offset += limit

# Function to create a MotherDuck destination
def create_motherduck_destination(base_url, workspace_id, name, database, schema, motherduck_token, definition_id):
    url = f"{base_url}/v1/destinations"
    payload = {
        "definitionId": definition_id,
        "configuration": {
            "motherduck_api_key": motherduck_token,
            "destination_path": f"md:{database}",
            "schema": schema
        },
        "workspaceId": workspace_id,
        "name": name
    }
    headers = {"accept": "application/json", "content-type": "application/json"}
    response = requests.post(url, json=payload, headers=headers)
    if response.status_code not in (200, 201):
        print(f"Airbyte response: {response.text[:500].replace(motherduck_token, '***')}")
    return response.status_code


# Main function to orchestrate the checks and actions
def main():
    # Load environment variables
    # Set up environment variables and initial configurations
    base_url = os.getenv('DATA_SYNC_BASE_API_URL', 'http://data-replication-airbyte-server-svc.data-replication.svc.cluster.local/api')
    customer = os.getenv('CUSTOMER')
    destination_type = os.getenv('DESTINATION_TYPE')
    cloud_provider = os.getenv('CLOUD_PROVIDER', '')

    # General mandatory checks
    if not all([base_url, customer, destination_type]):
        print("Missing one or more required environment variables: base_url, customer, or destination_type.")
        return

    # Skip BigQuery work on non-GCP clusters — GCP env vars may leak from stale deploys, and
    # google.auth.default() raises DefaultCredentialsError when no ADC is configured (self-managed).
    if destination_type == 'bigquery' and cloud_provider != 'gcp':
        print(f"BigQuery destination skipped: cloud_provider={cloud_provider or 'unset'} (requires gcp).")
        return

    # Define global variables for BigQuery
    if destination_type == 'bigquery':
        gcp_region = os.getenv('GCP_PROJECT_REGION')
        gcp_project_id = os.getenv('GCP_PROJECT_ID')
        gcp_hmac_sa_account = os.getenv('GCP_DATA_REPLICATION_SA_NAME')
        # Replace '-' with '_' in gcp_region for compatibility in names
        safe_gcp_region = gcp_region.replace('-', '_')
        safe_customer = re.sub(r'[^A-Za-z0-9_]', '_', customer)
        gcp_dataset_id = f"fast2dev_{safe_customer}_{safe_gcp_region}_raw_data"
        gcs_bucket_name = f"fast2dev_{customer}_{safe_gcp_region}_data_replication_bucket"
        gcs_bucket_path = "data_sync/live"
    elif destination_type == 'motherduck':
        motherduck_token = os.getenv('MOTHERDUCK_TOKEN')
        motherduck_database = os.getenv('MOTHERDUCK_DATABASE')
        safe_customer = re.sub(r'[^A-Za-z0-9_]', '_', customer)
        motherduck_schema = f"fast2dev_{safe_customer}_raw_data"
    elif destination_type == 'snowflake':
        print("Coming Soon!!!")
    elif destination_type == 'redshift':
        print("Coming Soon!!!")
    else:
        print(f"Invalid Data Warehouse destination type: {destination_type}")

    workspace_id = get_data_replication_workspace_id(base_url)
    if not workspace_id:
        print("No workspace ID found. Exiting...")
        return

    if destination_type == 'bigquery':
        # Specific checks for BigQuery
        if not all([gcp_region, gcp_project_id, gcp_hmac_sa_account]):
            print("Missing one or more required BigQuery environment variables: GCP_PROJECT_REGION, GCP_PROJECT_ID, or GCP_DATA_REPLICATION_SA_NAME.")
            return

        # Check if a Bigquery destination already exists
        if get_existing_data_replication_bigquery_destinations(base_url, workspace_id, gcp_project_id):
            print("BigQuery destination already exists. No action needed.")
            return

        # Create prerequisites for BigQuery destination
        prerequisites = create_prereq_bigquery_destination(gcp_project_id, gcp_region, gcp_hmac_sa_account, gcs_bucket_name)

        # If destination does not exist, create one
        destination_name = f"BigQuery_{customer[0].upper() + customer[1:]}_Destination"
        create_bigquery_destination(base_url, workspace_id, destination_name, gcp_project_id, gcp_region, gcp_dataset_id, prerequisites['hmac_key_access_id'], prerequisites['hmac_key_secret'], gcs_bucket_name, gcs_bucket_path)
        print("BigQuery destination created successfully.")
    elif destination_type == 'motherduck':
        if not all([motherduck_token, motherduck_database]):
            print("Missing one or more required MotherDuck environment variables: MOTHERDUCK_TOKEN or MOTHERDUCK_DATABASE.")
            sys.exit(1)

        destination_name = f"MotherDuck_{customer[0].upper() + customer[1:]}_Destination"
        if not ensure_motherduck_database(motherduck_database, motherduck_token):
            sys.exit(1)
        definition_id = get_motherduck_definition_id(base_url, workspace_id)
        if definition_id is None:
            sys.exit(1)
        existing = get_existing_data_replication_motherduck_destinations(base_url, workspace_id, motherduck_database, definition_id)
        if existing is None:
            sys.exit(1)
        if existing:
            print("MotherDuck destination already exists. No action needed.")
            return

        status = create_motherduck_destination(base_url, workspace_id, destination_name, motherduck_database, motherduck_schema, motherduck_token, definition_id)
        if status in (200, 201):
            print("MotherDuck destination created successfully.")
        else:
            print(f"Failed to create MotherDuck destination: HTTP {status}")
            sys.exit(1)
    elif destination_type == 'snowflake':
        # Add specific checks for Snowflake environment variables
        # Example: if not all([snowflake_user, snowflake_password]):
        #             print("Missing one or more required Snowflake environment variables: SNOWFLAKE_USER or SNOWFLAKE_PASSWORD.")
        #             return
        print("Snowflake destination support is coming soon.")
        # Implement the specific functions and checks for Snowflake here.

    elif destination_type == 'redshift':
        # Add specific checks for Redshift environment variables
        # Example: if not all([redshift_cluster_id, redshift_database_name]):
        #             print("Missing one or more required Redshift environment variables: REDSHIFT_CLUSTER_ID or REDSHIFT_DATABASE_NAME.")
        #             return
        print("Redshift destination support is coming soon.")
        # Implement the specific functions and checks for Redshift here.

    else:
        print(f"Unsupported destination type: {destination_type}")

if __name__ == '__main__':
    main()

