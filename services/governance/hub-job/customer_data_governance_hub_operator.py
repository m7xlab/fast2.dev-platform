import requests
import json
import os
import logging
import argparse
from pythonjsonlogger import jsonlogger
import sys
import time
import hvac
from urllib.parse import urljoin
import base64

# Configure logging
logger = logging.getLogger('data_governance_post_deploy')
logHandler = logging.StreamHandler()
formatter = jsonlogger.JsonFormatter('%(asctime)s %(name)s %(levelname)s %(message)s')
logHandler.setFormatter(formatter)
logger.addHandler(logHandler)

# Set log level based on environment variable
debug_mode = os.getenv('DEBUG', 'false').lower() == 'true'
if debug_mode:
    logger.setLevel(logging.DEBUG)
    logger.info("Debug mode enabled")
else:
    logger.setLevel(logging.INFO)

def wait_for_datahub(url, timeout=750, interval=10, is_gms=False):
    """Wait for DataHub to become available"""
    start_time = time.time()
    health_path = "/health"
    
    while True:
        try:
            response = requests.get(f"{url}{health_path}", timeout=5)
            if response.ok:
                logger.info(f"DataHub {'GMS' if is_gms else 'Frontend'} is now available")
                return True
            logger.info(f"DataHub {'GMS' if is_gms else 'Frontend'} not ready yet, status code: {response.status_code}")
        except requests.RequestException as e:
            logger.info(f"DataHub {'GMS' if is_gms else 'Frontend'} not reachable yet: {str(e)}")
        
        if time.time() - start_time > timeout:
            logger.error(f"Timeout waiting for DataHub {'GMS' if is_gms else 'Frontend'} after {timeout} seconds")
            return False
            
        logger.info(f"Waiting {interval} seconds before next retry...")
        time.sleep(interval)

class UserCredentialsManager:
    """Manage user credentials from Kubernetes secret"""
    def __init__(self, namespace="data-governance", secret_name="data-governance-datahub-auth-secrets"):
        self.namespace = namespace
        self.secret_name = secret_name
        self.credentials = {}
        self._load_credentials()

    def _load_credentials(self):
        """Load credentials from Kubernetes secret"""
        try:
            # Read secret file from mounted path
            secret_path = f"/var/run/secrets/kubernetes.io/data-governance/{self.secret_name}/user.props"
            if not os.path.exists(secret_path):
                raise FileNotFoundError(f"Secret file not found at {secret_path}")

            with open(secret_path, 'r') as f:
                content = f.read().strip()
                # Parse the user.props content
                for line in content.split('\n'):
                    if ':' in line:
                        username, password = line.strip().split(':', 1)
                        self.credentials[username] = password

            if not self.credentials:
                raise ValueError("No credentials found in secret")

            logger.info("Successfully loaded user credentials from secret")
        except Exception as e:
            logger.error(f"Failed to load credentials: {str(e)}")
            raise

    def get_datahub_credentials(self):
        """Get credentials for datahub user"""
        if 'datahub' not in self.credentials:
            raise ValueError("datahub user credentials not found")
        return 'datahub', self.credentials['datahub']

class LocalUserCredentialsManager(UserCredentialsManager):
    def _load_credentials(self):
        """Load credentials from local file"""
        try:
            with open(self.secret_name, 'r') as f:
                content = f.read().strip()
                for line in content.split('\n'):
                    if ':' in line:
                        username, password = line.strip().split(':', 1)
                        self.credentials[username] = password
            logger.info("Successfully loaded user credentials from local file")
        except Exception as e:
            logger.error(f"Failed to load credentials from local file: {str(e)}")
            raise

class VaultManager:
    def __init__(self, **kwargs):
        self.secret_file = kwargs.get('secret_file', '/vault/secrets/vault.json')
        self.vault_address = kwargs.get('vault_address', 'http://vault.vault.svc.cluster.local:8200')
        self._access_token = None
        self.client = None
        
        # Initialize vault client
        try:
            self.client = hvac.Client(url=self.vault_address)
            # Read vault token from mounted secret file
            if os.path.exists(self.secret_file):
                with open(self.secret_file, 'r') as f:
                    token = f.read().strip()
                    self.client.token = token
                    logger.info("Using token from vault.json file")
            logger.info(f"Initialized local vault client at {self.vault_address}")
        except ImportError:
            logger.warning("hvac package not installed. Some vault operations may not work.")
            self.client = None
        
        # Validate configuration
        self._validate_config()
        
    def _validate_config(self):
        """Validate vault configuration"""
        if not self.client:
            raise ValueError("Failed to initialize local vault client")

    def authenticate(self):
        """Authenticate with vault and store the access token"""
        try:
            if not self.client or not self.client.token:
                raise ValueError("No valid token found for local vault")
            self._access_token = self.client.token
            return self._access_token
        except Exception as e:
            logger.error(f"Error during vault authentication: {str(e)}")
            raise

    def get_secret_from_vault(self, secret_name, secret_path):
        """Retrieve the secret from the vault"""
        if not self._access_token:
            self.authenticate()

        return self._get_secret_from_local_vault(secret_name, secret_path)

    def _get_secret_from_local_vault(self, secret_name, secret_path):
        """Retrieve the secret from the local vault using hvac client"""
        try:
            if not self.client:
                raise ValueError("Vault client not initialized")

            # Authenticate if needed
            if not self._access_token:
                self.authenticate()

            # Read secret from vault
            response = self.client.secrets.kv.v2.read_secret_version(
                path=secret_path,
                mount_point='secret'
            )
            
            if not response or 'data' not in response or 'data' not in response['data']:
                raise ValueError(f"Invalid response from vault for path {secret_path}")

            secrets = response['data']['data']
            if secret_name not in secrets:
                raise KeyError(f"Secret {secret_name} not found at path {secret_path}")

            secret_value = secrets[secret_name]
            if not secret_value:
                logger.warning(f"Secret {secret_name} at {secret_path} is empty")

            return secret_value
        except Exception as e:
            logger.error(f"Failed to get secret from local vault: {str(e)}")
            raise

    def check_vault_reachability(self):
        """Check if the vault system is reachable"""
        try:
            # For local vault, first check if we can reach the server
            try:
                response = requests.get(f"{self.vault_address}/v1/sys/health", timeout=5)
                if response.status_code in [200, 429]:  # 429 means sealed, but still reachable
                    logger.info("Vault server is reachable")
                        
                    # If we have the hvac client, try to read a secret
                    if self.client:
                        try:
                            # Try to read a test secret
                            self.client.secrets.kv.v2.read_secret_version(
                                path='data-governance/root-secrets',
                                mount_point='secret',
                                raise_on_deleted_version=True
                            )
                            logger.info("Successfully connected to vault and read a secret")
                        except Exception as e:
                            logger.warning(f"Could not read from vault: {str(e)}")
                            # Still return True as the server is reachable
                        
                    return True
            except requests.exceptions.RequestException as e:
                logger.warning(f"Could not reach vault server at {self.vault_address}: {str(e)}")
                return False
        except Exception as e:
            logger.error(f"Vault system check failed: {str(e)}")
            return False

    def store_access_token(self, access_token):
        """Store access token in the vault"""
        try:
            # For local vault, try to use hvac client first
            if self.client:
                try:
                    # Update in data-governance/root-secrets
                    current_secrets = self.client.secrets.kv.v2.read_secret_version(
                        path='data-governance/root-secrets',
                        mount_point='secret'
                    )
                    if not current_secrets or 'data' not in current_secrets or 'data' not in current_secrets['data']:
                        raise ValueError("Failed to read existing data-governance/root-secrets; aborting to avoid clobbering")
                    secrets_dict = dict(current_secrets['data']['data'])
                    secrets_dict['accessToken'] = access_token
                    self.client.secrets.kv.v2.create_or_update_secret(
                        path='data-governance/root-secrets',
                        secret=secrets_dict,
                        mount_point='secret'
                    )

                    # Update in data-cicd-workflows
                    current_secrets = self.client.secrets.kv.v2.read_secret_version(
                        path='data-cicd-workflows/customer-cicd-variables',
                        mount_point='secret'
                    )
                    if not current_secrets or 'data' not in current_secrets or 'data' not in current_secrets['data']:
                        raise ValueError("Failed to read existing data-cicd-workflows/customer-cicd-variables; aborting to avoid clobbering")
                    # Start from THIS path's current data. (Reusing the dict read from
                    # data-governance/root-secrets wiped every CI/CD variable and copied
                    # DataHub admin credentials into customer-cicd-variables.)
                    cicd_dict = dict(current_secrets['data']['data'])
                    cicd_dict['DATAHUB_GMS_TOKEN'] = access_token
                    self.client.secrets.kv.v2.create_or_update_secret(
                        path='data-cicd-workflows/customer-cicd-variables',
                        secret=cicd_dict,
                        mount_point='secret'
                    )
                        
                    logger.info("Successfully stored access token in local vault")
                    return True
                except Exception as e:
                    logger.error(f"Failed to store token using hvac client: {str(e)}")
                    return False
            return False
        except Exception as e:
            logger.error(f"Failed to store access token in vault: {str(e)}")
            return False

    def store_orchestration_connection(self, gms_url):
        """Publish the DataHub connection for Airflow (lineage plugin) next to its other system connections."""
        secret_name = "AIRFLOW_CONN_DATAHUB_REST_DEFAULT"
        try:
            access_token = self.get_secret_from_vault(
                secret_name="accessToken",
                secret_path="/data-governance/root-secrets"
            )
            if not access_token:
                logger.warning("DataHub access token is not in the vault, skipping the Airflow connection")
                return False
            connection = json.dumps({"conn_type": "datahub-rest", "host": gms_url, "password": access_token})

            if not self.client:
                logger.warning("Vault client is not available, skipping the Airflow connection")
                return False
            current_secrets = self.client.secrets.kv.v2.read_secret_version(
                path='data-orchestration/system-connection-secrets',
                mount_point='secret'
            )
            if not current_secrets or 'data' not in current_secrets or 'data' not in current_secrets['data']:
                logger.warning("data-orchestration/system-connection-secrets is not readable, skipping the Airflow connection")
                return False
            connections = dict(current_secrets['data']['data'])
            if connections.get(secret_name) == connection:
                logger.info("Airflow DataHub connection is already up to date")
                return True
            connections[secret_name] = connection
            self.client.secrets.kv.v2.create_or_update_secret(
                path='data-orchestration/system-connection-secrets',
                secret=connections,
                mount_point='secret'
            )
            logger.info("Stored the Airflow DataHub connection in the vault")
            return True
        except Exception as e:
            logger.warning(f"Could not store the Airflow DataHub connection: {type(e).__name__}")
            return False

class DataGovernanceHubGroupsManager:
    def __init__(self, username, password, datahub_url):
        self.username = username
        self.password = password
        self.url = datahub_url
        self.session = requests.Session()
        logger.debug(f"Initialized DataGovernanceHubGroupsManager with URL: {self.url}")
    
    def login(self):
        try:
            # Use the correct login endpoint
            login_url = f"{self.url}/logIn"
            headers = {
                'accept': '*/*',
                'content-type': 'application/json',
                'origin': self.url,
                'referer': f"{self.url}/login"
            }
            data = {
                "username": self.username,
                "password": self.password
            }
            logger.debug(f"Attempting to login to DataHub at {login_url} with username: {self.username}")
            response = self.session.post(login_url, headers=headers, json=data)
            if response.status_code == 200:
                logger.info("Successfully logged in to DataHub")
                return True
            else:
                logger.error(f"Failed to login to DataHub: {response.status_code}")
                logger.error(f"Response: {response.text}")
                return False
        except Exception as e:
            logger.error(f"Error during login: {str(e)}")
            raise

    def send_graphql_mutation(self, mutation, variables=None):
        """Send a GraphQL mutation to DataHub"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            
            # Prepare the request payload
            payload = {'query': mutation}
            if variables:
                payload['variables'] = variables
                
            logger.debug(f"Sending GraphQL mutation to {graphql_url}")
            logger.debug(f"Mutation: {mutation}")
            if variables:
                logger.debug(f"Variables: {json.dumps(variables, indent=2)}")
                
            response = self.session.post(graphql_url, headers=headers, json=payload)
            if response.status_code != 200:
                logger.error(f"GraphQL mutation failed: {response.status_code}")
                logger.error(f"Response: {response.text}")
                return None
                
            result = response.json()
            if 'errors' in result:
                logger.error(f"GraphQL mutation returned errors: {json.dumps(result['errors'], indent=2)}")
            else:
                logger.debug(f"GraphQL mutation successful: {json.dumps(result.get('data', {}), indent=2)}")
            return result
        except Exception as e:
            logger.error(f"Error sending GraphQL mutation: {str(e)}")
            raise

    def update_initial_users(self):
        """Update initial user statuses and roles"""
        try:
            mutation = """
            mutation {
                defaultDataGovernanceUser: updateUserStatus(
                    urn: "urn:li:corpuser:datahub", 
                    status: ACTIVE
                )
                
                rootDataGovernanceAdmin: updateUserStatus(
                    urn: "urn:li:corpuser:root-fast2dev-data-governance-admin", 
                    status: ACTIVE
                )
                
                datahubUser: updateUserStatus(
                    urn: "urn:li:corpuser:datahub-user", 
                    status: ACTIVE
                )
                
                defaultAdminAssigment: batchAssignRole(input: { 
                    actors: ["urn:li:corpuser:datahub"], 
                    roleUrn: "urn:li:dataHubRole:Admin" 
                }) 
                
                adminAssignment: batchAssignRole(input: { 
                    actors: ["urn:li:corpuser:root-fast2dev-data-governance-admin"], 
                    roleUrn: "urn:li:dataHubRole:Admin" 
                }) 
                
                viewerAssignment: batchAssignRole(input: { 
                    actors: ["urn:li:corpuser:datahub-user"], 
                    roleUrn: "urn:li:dataHubRole:Reader" 
                })
            }
            """
            result = self.send_graphql_mutation(mutation)
            if result and 'errors' not in result:
                logger.info("Successfully updated initial user statuses and roles")
                return True
            else:
                logger.error(f"Failed to update initial users: {result.get('errors', 'Unknown error')}")
                return False
        except Exception as e:
            logger.error(f"Error updating initial users: {str(e)}")
            raise

    def get_available_roles(self):
        """Get list of available roles in DataHub"""
        try:
            query = """
            query ListRoles {
                listRoles(input: { start: 0, count: 100 }) {
                    roles {
                        urn
                        name
                    }
                }
            }
            """
            logger.debug("Checking available roles...")
            result = self.send_graphql_mutation(query)
            if not result or 'errors' in result:
                logger.error("Failed to list roles")
                return []
                
            roles = result.get('data', {}).get('listRoles', {}).get('roles', [])
            logger.debug(f"Available roles: {json.dumps(roles, indent=2)}")
            return roles
        except Exception as e:
            logger.error(f"Error getting available roles: {str(e)}")
            raise

    def list_specific_groups(self):
        """List specific groups (Admin, Viewer, User) from DataHub"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            query = """
            query GetGroup($urn: String!) {
                group(urn: $urn) {
                    urn
                    name
                    properties {
                        displayName
                        description
                        email
                    }
                    info {
                        displayName
                        description
                        email
                    }
                }
            }
            """
            variables = {
                "urn": "urn:li:corpGroup:Admin"
            }
            
            logger.debug(f"Getting group from URL: {graphql_url}")
            logger.debug(f"Using headers: {json.dumps(headers, indent=2)}")
            logger.debug(f"Query: {query}")
            logger.debug(f"Variables: {json.dumps(variables, indent=2)}")
            
            response = self.session.post(
                graphql_url, 
                headers=headers, 
                json={'query': query, 'variables': variables}
            )
            logger.debug(f"Response status code: {response.status_code}")
            logger.debug(f"Response headers: {json.dumps(dict(response.headers), indent=2)}")
            
            response.raise_for_status()
            data = response.json()
            logger.debug(f"Raw response data: {json.dumps(data, indent=2)}")
            
            if 'errors' in data:
                logger.error(f"GraphQL errors: {data['errors']}")
                return []
                
            if 'data' not in data or 'group' not in data['data']:
                logger.error("Invalid response format when getting group")
                return []
                
            group = data['data']['group']
            if group:
                logger.debug(f"Found group: {json.dumps(group, indent=2)}")
                return [group]
            else:
                logger.debug("Group not found")
                return []
        except Exception as e:
            logger.error(f"Error getting group: {str(e)}")
            logger.debug(f"Full error details: {str(e)}", exc_info=True)
            raise

    def check_group(self, group_name):
        """Check if a specific group exists"""
        try:
            specific_groups = self.list_specific_groups()
            exists = any(group['name'] == group_name for group in specific_groups)
            logger.debug(f"Group '{group_name}' exists: {exists}")
            return exists
        except Exception as e:
            logger.error(f"Error checking group: {str(e)}")
            raise

    def create_group(self, group_name, group_description):
        """Create a new group in DataHub"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            mutation = """
            mutation CreateGroup($input: CreateGroupInput!) {
                createGroup(input: $input)
            }
            """
            variables = {
                "input": {
                    "id": group_name,
                    "name": group_name,
                    "description": group_description
                }
            }
            logger.debug(f"Creating group '{group_name}' with description: {group_description}")
            response = self.session.post(graphql_url, headers=headers, json={'query': mutation, 'variables': variables})
            response_data = response.json()
            
            # Check if the error indicates the group already exists
            if 'errors' in response_data:
                for error in response_data['errors']:
                    if 'already exists' in error.get('message', '').lower():
                        logger.info(f"Group '{group_name}' already exists, returning success")
                        return response
                logger.error(f"Error creating group: {response_data['errors']}")
                return response
            
            return response
        except Exception as e:
            logger.error(f"Error creating group: {str(e)}")
            raise

    def assign_role_to_group(self, group_urn, role_urn):
        """Assign a role to a group"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            mutation = """
            mutation AssignRole($input: BatchAssignRoleInput!) {
                batchAssignRole(input: $input)
            }
            """
            variables = {
                "input": {
                    "roleUrn": role_urn,
                    "actors": [group_urn]
                }
            }
            logger.debug(f"Assigning role '{role_urn}' to group '{group_urn}'")
            response = self.session.post(graphql_url, headers=headers, json={'query': mutation, 'variables': variables})
            return response
        except Exception as e:
            logger.error(f"Error assigning role to group: {str(e)}")
            raise

    def manage_group_role(self, group_name, group_role):
        """Create a group and assign a role to it"""
        try:
            logger.info(f"Starting group role management for group '{group_name}' with role '{group_role}'")
            
            # First try to create the group
            logger.debug("\n=== Group Creation Phase ===")
            group_description = f"Group for {group_role}s"
            logger.debug(f"Creating group with description: {group_description}")
            
            group_response = self.create_group(group_name, group_description)
            logger.debug(f"Create group response status: {group_response.status_code}")
            logger.debug(f"Create group response headers: {json.dumps(dict(group_response.headers), indent=2)}")
            
            group_data = group_response.json()
            logger.debug(f"Create group response data: {json.dumps(group_data, indent=2)}")

            # Get the group URN - either from creation or existing group
            group_urn = None
            if 'errors' in group_data:
                logger.debug("\n=== Error Handling Phase ===")
                logger.debug(f"Errors in response: {json.dumps(group_data['errors'], indent=2)}")
                
                # If we get an "already exists" error, try to get the URN
                for error in group_data['errors']:
                    if 'already exists' in error.get('message', '').lower():
                        logger.debug("Found 'already exists' error, attempting to get group URN...")
                        # Try to get the group URN directly
                        group_urn = f"urn:li:corpGroup:{group_name}"
                        logger.info(f"Using existing group URN: {group_urn}")
                        break
                
                if not group_urn:
                    logger.error(f"Failed to create or find group: {group_data['errors']}")
                    return False
            else:
                group_urn = group_data['data']['createGroup']
                logger.info(f"Successfully created new group '{group_name}' with URN: {group_urn}")

            # Assign role to the group
            logger.debug("\n=== Role Assignment Phase ===")
            role_urn = f"urn:li:dataHubRole:{group_role}"
            logger.debug(f"Preparing to assign role '{role_urn}' to group '{group_urn}'")
            
            role_response = self.assign_role_to_group(group_urn, role_urn)
            logger.debug(f"Role assignment response status: {role_response.status_code}")
            logger.debug(f"Role assignment response headers: {json.dumps(dict(role_response.headers), indent=2)}")
            
            role_data = role_response.json()
            logger.debug(f"Role assignment response data: {json.dumps(role_data, indent=2)}")
            
            if 'errors' in role_data:
                logger.error(f"Role assignment failed: {role_data['errors']}")
                return False
                
            logger.info(f"Successfully assigned role '{role_urn}' to group '{group_urn}'")
            return True
        except Exception as e:
            logger.error(f"Error managing group role: {str(e)}")
            logger.debug(f"Full error details: {str(e)}", exc_info=True)
            raise

class DataGovernanceHubTokenManager:
    def __init__(self, session, datahub_url, vault_manager):
        self.session = session
        self.url = datahub_url
        self.vault_manager = vault_manager

    def check_existing_token(self, token_name="data_governance_hub_operator"):
        """Check if token already exists and return it from vault if found"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'X-DataHub-Actor': 'urn:li:corpuser:datahub',
                'Content-Type': 'application/json'
            }
            query = """
            {
                listAccessTokens(input: {start: 0, count: 100}) {
                    tokens {
                        id
                        name
                        description
                        ownerUrn
                        actorUrn
                        createdAt
                        expiresAt
                    }
                    start
                    count
                    total
                }
            }
            """
            response = self.session.post(graphql_url, headers=headers, json={'query': query})
            if not response.ok:
                logger.error(f"Failed to query tokens: {response.status_code}")
                return False

            data = response.json()
            if data.get('errors'):
                logger.error(f"GraphQL errors: {data['errors']}")
                return False

            tokens = data.get('data', {}).get('listAccessTokens', {}).get('tokens', [])
            for token in tokens:
                if token.get('name') == token_name:
                    logger.info(f"Found existing token with name: {token_name}, created at {token.get('createdAt')}")
                    return True

            logger.info(f"No existing token found with name: {token_name}")
            return False
        except Exception as e:
            logger.error(f"Error checking existing token: {str(e)}")
            return False

    def create_personal_access_token(self, actor_urn="urn:li:corpuser:datahub", token_name="data_governance_hub_operator"):
        """Create personal access token if it doesn't exist"""
        try:
            # Check if token already exists in DataHub
            if self.check_existing_token(token_name):
                logger.info(f"Token {token_name} already exists in DataHub, skipping creation")
                return True

            # Create new token since it doesn't exist
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'X-DataHub-Actor': 'urn:li:corpuser:datahub',
                'Content-Type': 'application/json'
            }
            mutation = """
            mutation CreateAccessToken($input: CreateAccessTokenInput!) {
                createAccessToken(input: $input) {
                    accessToken
                    metadata {
                        id
                        name
                        description
                    }
                }
            }
            """
            variables = {
                "input": {
                    "type": "PERSONAL",
                    "actorUrn": actor_urn,
                    "duration": "NO_EXPIRY",
                    "name": token_name,
                    "description": "Token for data governance hub metadata collection"
                }
            }
            response = self.session.post(graphql_url, headers=headers, json={'query': mutation, 'variables': variables})
            response.raise_for_status()
            response_data = response.json()

            if 'errors' in response_data:
                logger.error(f"Failed to create access token: {response_data['errors']}")
                return False

            new_token = response_data['data']['createAccessToken']['accessToken']
            logger.info(f"Successfully created new access token for {actor_urn}")
            
            # Store the new token in vault
            if not self.vault_manager.store_access_token(new_token):
                logger.error("Failed to store access token in vault")
                return False
                
            return True
        except Exception as e:
            logger.error(f"Error in token operation: {str(e)}")
            raise

class DataGovernanceHubIngestionManager:
    def __init__(self, username, password, bi_system, data_replication_default_destination_type, datahub_url, vault_manager,
                 platform_environment="production", data_replication_api_url=None):
        self.username = username
        self.password = password
        self.url = datahub_url
        self.bi_system = bi_system
        self.data_replication_default_destination_type = data_replication_default_destination_type
        self.session = requests.Session()
        self.vault_manager = vault_manager
        self.platform_environment = platform_environment
        self.data_replication_api_url = (data_replication_api_url or "").rstrip("/")

    def login(self):
        """Login to DataHub"""
        try:
            login_url = f"{self.url}/logIn"
            headers = {
                'accept': '*/*',
                'content-type': 'application/json',
                'origin': self.url,
                'referer': f"{self.url}/login"
            }
            data = {
                "username": self.username,
                "password": self.password
            }
            logger.debug(f"Attempting to login to DataHub at {login_url} with username: {self.username}")
            response = self.session.post(login_url, headers=headers, json=data)
            if response.status_code == 200:
                logger.info("Successfully logged in to DataHub")
                return True
            else:
                logger.error(f"Failed to login to DataHub: {response.status_code}")
                logger.error(f"Response: {response.text}")
                return False
        except Exception as e:
            logger.error(f"Error during login: {str(e)}")
            raise

    def send_graphql_mutation(self, mutation, variables=None):
        """Send a GraphQL mutation to DataHub"""
        try:
            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            logger.debug(f"Sending GraphQL mutation to {graphql_url}")
            
            # Prepare the request payload
            payload = {'query': mutation}
            if variables:
                payload['variables'] = variables
                
            response = self.session.post(graphql_url, headers=headers, json=payload)
            if response.status_code != 200:
                logger.error(f"GraphQL mutation failed: {response.status_code}")
                logger.error(f"Response: {response.text}")
                return None
            return response.json()
        except Exception as e:
            logger.error(f"Error sending GraphQL mutation: {str(e)}")
            raise

    def check_existing_ingestion(self, ingestion_name):
        """Check if ingestion source already exists"""
        try:
            if not self.login():
                logger.error("Failed to login before checking ingestion sources")
                return False

            graphql_url = f"{self.url}/api/graphql"
            headers = {
                'Content-Type': 'application/json',
                'X-DataHub-Actor': 'urn:li:corpuser:datahub'
            }
            query = """
            {
                listIngestionSources(input: {start: 0, count: 100}) {
                    ingestionSources {
                        urn
                        type
                        name
                        config {
                            version
                            debugMode
                        }
                        schedule {
                            interval
                            timezone
                        }
                        platform {
                            lastIngested
                            displayName
                        }
                    }
                    total
                }
            }
            """
            response = self.session.post(graphql_url, headers=headers, json={'query': query})
            if not response.ok:
                logger.error(f"Failed to query ingestion sources: {response.status_code}")
                return False

            data = response.json()
            if data.get('errors'):
                logger.error(f"GraphQL errors: {data['errors']}")
                return False

            sources = data.get('data', {}).get('listIngestionSources', {}).get('ingestionSources', [])
            for source in sources:
                if source.get('name') == ingestion_name:
                    logger.info(f"Found existing ingestion source: {ingestion_name} with URN: {source.get('urn')}")
                    return True

            logger.info(f"No existing ingestion source found with name: {ingestion_name}")
            return False
        except Exception as e:
            logger.error(f"Error checking existing ingestion source: {str(e)}")
            return False

    def create_data_warehouse_ingestion(self):
        """Create data warehouse ingestion if it doesn't exist"""
        try:
            ingestion_name = "DataWarehouse - Ingest"
            if self.check_existing_ingestion(ingestion_name):
                logger.info(f"Ingestion source {ingestion_name} already exists, skipping creation")
                return True

            if not self.login():
                logger.error("Failed to login before creating ingestion")
                return False

            if self.data_replication_default_destination_type == "bigquery":
                # Get BigQuery credentials from vault
                try:
                    bigquery_sa_json_base64 = self.vault_manager.get_secret_from_vault(
                        secret_name="DBT_DEPLOY_GCP_SA_SECRET",
                        secret_path="/data-platform-runner/gcp-cloud-dwh-service-accounts"
                    )

                    if not bigquery_sa_json_base64:
                        logger.error("Failed to get BigQuery credentials from vault")
                        return False

                    # Decode base64 and parse JSON
                    bigquery_sa_json = base64.b64decode(bigquery_sa_json_base64).decode('utf-8')
                    bigquery_sa_json = json.loads(bigquery_sa_json)

                    # Extract service account details
                    bigquery_project_id = bigquery_sa_json['project_id']
                    private_key_id = bigquery_sa_json['private_key_id']
                    client_email = bigquery_sa_json['client_email']
                    client_id = bigquery_sa_json['client_id']
                    private_key = bigquery_sa_json['private_key']

                except Exception as e:
                    logger.error(f"Error retrieving BigQuery credentials from vault: {str(e)}")
                    return False

                # Create BigQuery private key secret
                secret_mutation = """
                mutation CreateSecret($input: CreateSecretInput!) {
                    createSecret(input: $input)
                }
                """
                secret_variables = {
                    "input": {
                        "name": "bigquery_sa_private_key",
                        "value": private_key,
                        "description": "BigQuery service account private key for data warehouse ingestion"
                    }
                }
                
                secret_result = self.send_graphql_mutation(secret_mutation, secret_variables)
                if not secret_result or 'errors' in secret_result:
                    logger.error(f"Failed to create BigQuery secret: {secret_result.get('errors', 'Unknown error')}")
                    return False
                
                logger.info("Successfully created BigQuery private key secret")

                column_profiling = self.platform_environment == "production"
                profiling = {"enabled": True, "profile_table_level_only": not column_profiling}
                if column_profiling:
                    profiling["profile_if_updated_since_days"] = 1
                recipe = {
                    "pipeline_name": f"bigquery-dwh-{bigquery_project_id}",
                    "source": {
                        "type": "bigquery",
                        "config": {
                            "project_ids": [bigquery_project_id],
                            "include_tables": True,
                            "include_views": True,
                            "include_table_snapshots": True,
                            "include_table_constraints": True,
                            "include_external_url": True,
                            "include_data_platform_instance": True,
                            "column_limit": 500,
                            "exclude_empty_projects": True,
                            "capture_dataset_label_as_tag": True,
                            "capture_table_label_as_tag": True,
                            "capture_view_label_as_tag": True,
                            "extract_policy_tags_from_catalog": True,
                            "use_queries_v2": True,
                            "include_table_lineage": True,
                            "include_usage_statistics": True,
                            "include_queries": True,
                            "include_query_usage_statistics": True,
                            "region_qualifiers_auto_discovery": True,
                            "enable_stateful_time_window": True,
                            "start_time": "-7d",
                            "usage": {
                                "format_sql_queries": True,
                                "include_top_n_queries": True,
                                "top_n_queries": 20,
                                "include_operational_stats": True
                            },
                            "profiling": profiling,
                            "stateful_ingestion": {"enabled": True, "remove_stale_metadata": True},
                            "dataset_pattern": {"deny": [
                                r".*\.dev_.*",
                                r".*\.e2e_.*",
                                r".*\.airbyte_internal$",
                                r".*\.data_replication_internal$"
                            ]},
                            "credential": {
                                "project_id": bigquery_project_id,
                                "private_key": "${bigquery_sa_private_key}",
                                "private_key_id": private_key_id,
                                "client_email": client_email,
                                "client_id": client_id
                            }
                        }
                    }
                }

                mutation = f"""
                mutation {{
                    createIngestionSource(
                        input: {{
                            type: "bigquery",
                            name: "DataWarehouse - Ingest",
                            schedule: {{interval: "0 0 * * *", timezone: "UTC"}},
                            config: {{
                                recipe: {json.dumps(json.dumps(recipe))},
                                version: null,
                                executorId: "default",
                                debugMode: false,
                                extraArgs: [],
                            }}
                        }}
                    )
                }}
                """
                result = self.send_graphql_mutation(mutation)
                if result and 'errors' not in result:
                    logger.info("Successfully created BigQuery ingestion")
                    return True
                else:
                    logger.error(f"Failed to create BigQuery ingestion: {result.get('errors', 'Unknown error')}")
                    return False
            elif self.data_replication_default_destination_type == "snowflake":
                # Get Snowflake credentials from vault
                try:
                    snowflake_username = self.vault_manager.get_secret_from_vault(
                        secret_name="SNOWFLAKE_USER",
                        secret_path="/data-platform-runner/snowflake-cloud-dwh-service-accounts"
                    )
                    snowflake_password = self.vault_manager.get_secret_from_vault(
                        secret_name="SNOWFLAKE_PASSWORD",
                        secret_path="/data-platform-runner/snowflake-cloud-dwh-service-accounts"
                    )
                    snowflake_warehouse = self.vault_manager.get_secret_from_vault(
                        secret_name="SNOWFLAKE_WAREHOUSE",
                        secret_path="/data-platform-runner/snowflake-cloud-dwh-service-accounts"
                    )
                    snowflake_account_id = self.vault_manager.get_secret_from_vault(
                        secret_name="SNOWFLAKE_ACCOUNT",
                        secret_path="/data-platform-runner/snowflake-cloud-dwh-service-accounts"
                    )

                    if not snowflake_username or not snowflake_password or not snowflake_warehouse:
                        logger.error("Failed to get Snowflake credentials from vault")
                        return False
                except Exception as e:
                    logger.error(f"Error retrieving Snowflake credentials from vault: {str(e)}")
                    return False

                # First create the secret
                secret_mutation = """
                mutation CreateSecret($input: CreateSecretInput!) {
                    createSecret(input: $input)
                }
                """
                secret_variables = {
                    "input": {
                        "name": "snowflake_password",
                        "value": snowflake_password,
                        "description": "Snowflake password for data warehouse ingestion"
                    }
                }
                
                secret_result = self.send_graphql_mutation(secret_mutation, secret_variables)
                if not secret_result or 'errors' in secret_result:
                    logger.error(f"Failed to create secret: {secret_result.get('errors', 'Unknown error')}")
                    return False
                
                logger.info("Successfully created Snowflake password secret")

                recipe = {
                    "pipeline_name": f"snowflake-dwh-{snowflake_account_id}",
                    "source": {
                        "type": "snowflake",
                        "config": {
                            "account_id": snowflake_account_id,
                            "include_table_lineage": True,
                            "include_view_lineage": True,
                            "include_tables": True,
                            "include_views": True,
                            "profiling": {
                                "enabled": True,
                                "profile_table_level_only": True
                            },
                            "include_usage_stats": True,
                            "include_operational_stats": True,
                            "include_column_lineage": True,
                            "include_technical_schema": True,
                            "stateful_ingestion": {
                                "enabled": True,
                                "remove_stale_metadata": True
                            },
                            "warehouse": snowflake_warehouse,
                            "username": snowflake_username,
                            "password": "${snowflake_password}",
                            "role": "ACCOUNTADMIN",
                            "schema_pattern": {
                                "deny": ["^DEV$", "^E2E$", "^AIRBYTE_INTERNAL$"]
                            }
                        }
                    }
                }

                mutation = f"""
                mutation {{
                    createIngestionSource(
                        input: {{
                            type: "snowflake",
                            name: "DataWarehouse - Ingest",
                            schedule: {{interval: "0 0 * * *", timezone: "UTC"}},
                            config: {{
                                recipe: {json.dumps(json.dumps(recipe))},
                                version: null,
                                executorId: "default",
                                debugMode: false,
                                extraArgs: [],
                            }}
                        }}
                    )
                }}
                """
                result = self.send_graphql_mutation(mutation)
                if result and 'errors' not in result:
                    logger.info("Successfully created Snowflake ingestion")
                    return True
                else:
                    logger.error(f"Failed to create Snowflake ingestion: {result.get('errors', 'Unknown error')}")
                    return False
            elif self.data_replication_default_destination_type == "motherduck":
                logger.info("DataHub has no MotherDuck ingestion source; warehouse metadata and lineage come from dbt ingestion. Skipping data warehouse ingestion.")
                return True
            else:
                logger.error(f"Unsupported data warehouse type: {self.data_replication_default_destination_type}")
                return False
        except Exception as e:
            logger.error(f"Error creating data warehouse ingestion: {str(e)}")
            raise

    def create_data_analysis_ingestion(self):
        """Create data analysis ingestion if it doesn't exist"""
        if (self.bi_system or "").strip().lower() == "none":
            logger.info("No BI tool is installed (data analysis platform 'none'). Skipping data analysis ingestion.")
            return True
        try:
            ingestion_name = "DataAnalysis - Ingest"
            if self.check_existing_ingestion(ingestion_name):
                logger.info(f"Ingestion source {ingestion_name} already exists, skipping creation")
                return True

            if not self.login():
                logger.error("Failed to login before creating ingestion")
                return False

            if self.bi_system == "superset":
                # Get Superset credentials from vault
                try:
                    superset_username = self.vault_manager.get_secret_from_vault(
                        secret_name="username",
                        secret_path="/data-analysis/superset/root-secrets"
                    )
                    superset_password = self.vault_manager.get_secret_from_vault(
                        secret_name="password",
                        secret_path="/data-analysis/superset/root-secrets"
                    )

                    customer = self.vault_manager.get_secret_from_vault(
                        secret_name="CUSTOMER",
                        secret_path="/data-cicd-workflows/customer-cicd-variables"
                    )
                    domain = self.vault_manager.get_secret_from_vault(
                        secret_name="DOMAIN",
                        secret_path="/data-cicd-workflows/customer-cicd-variables"
                    )
                    
                    if not superset_username or not superset_password:
                        logger.error("Failed to get Superset credentials from vault")
                        return False
                except Exception as e:
                    logger.error(f"Error retrieving Superset credentials from vault: {str(e)}")
                    return False

                # Create Superset password secret
                secret_mutation = """
                mutation CreateSecret($input: CreateSecretInput!) {
                    createSecret(input: $input)
                }
                """
                secret_variables = {
                    "input": {
                        "name": "superset_password",
                        "value": superset_password,
                        "description": "Superset password for data analysis ingestion"
                    }
                }
                
                secret_result = self.send_graphql_mutation(secret_mutation, secret_variables)
                if not secret_result or 'errors' in secret_result:
                    logger.error(f"Failed to create Superset secret: {secret_result.get('errors', 'Unknown error')}")
                    return False
                
                logger.info("Successfully created Superset password secret")

                recipe = {
                    "pipeline_name": f"superset-bi-{customer}",
                    "source": {
                        "type": "superset",
                        "config": {
                            "connect_uri": "http://data-analysis-hub.data-analysis.svc.cluster.local:8088",
                            "display_uri": f"https://bi.{customer}.{domain}",
                            "username": superset_username,
                            "password": "${superset_password}",
                            "provider": "db",
                            "env": "PROD",
                            "ingest_dashboards": True,
                            "ingest_charts": True,
                            "ingest_datasets": True,
                            "timeout": 30,
                            "stateful_ingestion": {"enabled": True, "remove_stale_metadata": True}
                        }
                    }
                }

                mutation = f"""
                mutation {{
                    createIngestionSource(
                        input: {{
                            type: "superset",
                            name: "DataAnalysis - Ingest",
                            schedule: {{interval: "0 1 * * *", timezone: "UTC"}},
                            config: {{
                                recipe: {json.dumps(json.dumps(recipe))},
                                version: null,
                                executorId: "default",
                                debugMode: false,
                                extraArgs: [],
                            }}
                        }}
                    )
                }}
                """
                result = self.send_graphql_mutation(mutation)
                if result and 'errors' not in result:
                    logger.info("Successfully created Superset ingestion")
                    return True
                else:
                    logger.error(f"Failed to create Superset ingestion: {result.get('errors', 'Unknown error')}")
                    return False
            elif self.bi_system == "metabase":
                # Get Metabase credentials from vault
                try:
                    metabase_username = self.vault_manager.get_secret_from_vault(
                        secret_name="username",
                        secret_path="/data-analysis/metabase/root-secrets"
                    )
                    metabase_password = self.vault_manager.get_secret_from_vault(
                        secret_name="password",
                        secret_path="/data-analysis/metabase/root-secrets"
                    )
                    
                    if not metabase_username or not metabase_password:
                        logger.error("Failed to get Metabase credentials from vault")
                        return False
                except Exception as e:
                    logger.error(f"Error retrieving Metabase credentials from vault: {str(e)}")
                    return False

                # Create Metabase password secret
                secret_mutation = """
                mutation CreateSecret($input: CreateSecretInput!) {
                    createSecret(input: $input)
                }
                """
                secret_variables = {
                    "input": {
                        "name": "metabase_password",
                        "value": metabase_password,
                        "description": "Metabase password for data analysis ingestion"
                    }
                }
                
                secret_result = self.send_graphql_mutation(secret_mutation, secret_variables)
                if not secret_result or 'errors' in secret_result:
                    logger.error(f"Failed to create Metabase secret: {secret_result.get('errors', 'Unknown error')}")
                    return False
                
                logger.info("Successfully created Metabase password secret")

                recipe = {
                    "pipeline_name": "metabase-bi",
                    "source": {
                        "type": "metabase",
                        "config": {
                            "connect_uri": "http://data-analysis-hub.data-analysis.svc.cluster.local",
                            "username": metabase_username,
                            "password": "${metabase_password}",
                            "engine_platform_map": {"datawarehouse": self.data_replication_default_destination_type},
                            "database_id_to_instance_map": {"2": "datawarehouse"},
                            "stateful_ingestion": {"enabled": True, "remove_stale_metadata": True}
                        }
                    }
                }

                mutation = f"""
                mutation {{
                    createIngestionSource(
                        input: {{
                            type: "metabase",
                            name: "DataAnalysis - Ingest",
                            schedule: {{interval: "0 1 * * *", timezone: "UTC"}},
                            config: {{
                                recipe: {json.dumps(json.dumps(recipe))},
                                version: null,
                                executorId: "default",
                                debugMode: false,
                                extraArgs: [],
                            }}
                        }}
                    )
                }}
                """
                result = self.send_graphql_mutation(mutation)
                if result and 'errors' not in result:
                    logger.info("Successfully created Metabase ingestion")
                    return True
                else:
                    logger.error(f"Failed to create Metabase ingestion: {result.get('errors', 'Unknown error')}")
                    return False
            else:
                logger.error(f"Unsupported BI system: {self.bi_system}")
                return False
        except Exception as e:
            logger.error(f"Error creating data analysis ingestion: {str(e)}")
            raise

    def data_replication_available(self):
        """Airbyte is optional: only configure the source when its API answers."""
        if not self.data_replication_api_url:
            logger.info("Data replication API URL is not set, skipping Airbyte ingestion")
            return False
        health_url = f"{self.data_replication_api_url}/api/v1/health"
        for attempt in range(1, 4):
            try:
                response = requests.get(health_url, timeout=10)
                if response.ok:
                    return True
                logger.info(f"Airbyte health check returned {response.status_code} (attempt {attempt}/3)")
            except requests.RequestException as e:
                logger.info(f"Airbyte is not reachable at {health_url} (attempt {attempt}/3): {type(e).__name__}")
            time.sleep(5)
        return False

    def create_data_replication_ingestion(self):
        """Create Airbyte ingestion if Airbyte is deployed and the source doesn't exist"""
        try:
            ingestion_name = "DataReplication - Ingest"
            if not self.data_replication_available():
                logger.info(f"Airbyte is not deployed, skipping {ingestion_name}")
                return True

            if self.check_existing_ingestion(ingestion_name):
                logger.info(f"Ingestion source {ingestion_name} already exists, skipping creation")
                return True

            if not self.login():
                logger.error("Failed to login before creating ingestion")
                return False

            recipe = {
                "pipeline_name": "airbyte-data-replication",
                "source": {
                    "type": "airbyte",
                    "config": {
                        "deployment_type": "oss",
                        "host_port": self.data_replication_api_url,
                        "platform_instance": "data-replication",
                        "env": "PROD",
                        "extract_column_level_lineage": True,
                        "incremental_lineage": True,
                        "include_statuses": True,
                        "job_statuses_limit": 100,
                        "extract_tags": True,
                        "request_timeout": 30,
                        "max_retries": 3,
                        "retry_backoff_factor": 0.5,
                        "page_size": 20,
                        "stateful_ingestion": {"enabled": True, "remove_stale_metadata": True}
                    }
                }
            }

            mutation = f"""
            mutation {{
                createIngestionSource(
                    input: {{
                        type: "airbyte",
                        name: "{ingestion_name}",
                        schedule: {{interval: "30 0 * * *", timezone: "UTC"}},
                        config: {{
                            recipe: {json.dumps(json.dumps(recipe))},
                            version: null,
                            executorId: "default",
                            debugMode: false,
                            extraArgs: [],
                        }}
                    }}
                )
            }}
            """
            result = self.send_graphql_mutation(mutation)
            if result and 'errors' not in result:
                logger.info("Successfully created Airbyte ingestion")
                return True
            logger.error(f"Failed to create Airbyte ingestion: {(result or {}).get('errors', 'Unknown error')}")
            return False
        except Exception as e:
            logger.error(f"Error creating data replication ingestion: {str(e)}")
            raise

    def setup_ingestion(self):
        """Set up all required ingestion pipelines"""
        try:
            if not self.login():
                logger.error("Failed to login to DataHub")
                return False

            # Create data warehouse ingestion
            dw_result = self.create_data_warehouse_ingestion()
            logger.info(f"Data Warehouse Ingestion Result: {dw_result}")

            # Create data analysis ingestion
            da_result = self.create_data_analysis_ingestion()
            logger.info(f"Data Analysis Ingestion Result: {da_result}")

            # Create data replication ingestion
            dr_result = self.create_data_replication_ingestion()
            logger.info(f"Data Replication Ingestion Result: {dr_result}")

            return dw_result and da_result and dr_result
        except Exception as e:
            logger.error(f"Error setting up ingestion: {str(e)}")
            raise

def main():
    # First, get values from environment variables
    env_config = {
        'bi_system': os.getenv('BI_SYSTEM'),
        'data_replication_default_destination_type': os.getenv('DATA_REPLICATION_DEFAULT_DESTINATION_TYPE'),
        'vault_secret_file': os.getenv('SECRET_FILE', '/vault/secrets/vault.json'),
        'vault_address': os.getenv('VAULT_ADDR', 'http://vault.vault.svc.cluster.local:8200'),
        'datahub_url': os.getenv('DATAHUB_URL'),
        'datahub_gsm_url': os.getenv('DATAHUB_GSM_URL'),
        'local_secret_path': os.getenv('LOCAL_SECRET_PATH'),
        'platform_environment': os.getenv('PLATFORM_ENVIRONMENT', 'production'),
        'data_replication_api_url': os.getenv('DATA_REPLICATION_API_URL'),
        'debug': os.getenv('DEBUG', 'false').lower() == 'true'
    }

    # Set up argument parser for command-line arguments
    parser = argparse.ArgumentParser(description='DataHub Post-Deployment Configuration')
    
    # Required arguments
    required_args = parser.add_argument_group('required arguments')
    required_args.add_argument('--bi_system', help='BI system to use')
    required_args.add_argument('--data_replication_default_destination_type', help='Data replication destination type')

    # Vault configuration
    vault_args = parser.add_argument_group('vault configuration')
    vault_args.add_argument('--vault_secret_file', help='Path to local vault secret file')
    vault_args.add_argument('--vault_address', help='Vault server address')

    # Local development options
    local_dev = parser.add_argument_group('local development options')
    local_dev.add_argument('--datahub_url', help='DataHub URL')
    local_dev.add_argument('--datahub_gsm_url', help='DataHub GSM URL')
    local_dev.add_argument('--local_secret_path', help='Path to local user.props file for testing')
    local_dev.add_argument('--debug', action='store_true', help='Enable debug logging')

    # Parse command-line arguments
    args = parser.parse_args()

    # Combine environment variables and command-line arguments
    # Environment variables take precedence, except for booleans where CLI flag can override env=false
    config = {}
    for key in env_config:
        arg_value = getattr(args, key, None)
        env_value = env_config[key]
        if isinstance(env_value, bool):
            config[key] = env_value if env_value else (arg_value if isinstance(arg_value, bool) else env_value)
        else:
            config[key] = env_value if env_value is not None else arg_value

    # Validate required parameters
    if not config['bi_system'] or not config['data_replication_default_destination_type']:
        logger.error("Missing required parameters: bi_system and data_replication_default_destination_type must be provided either via environment variables or command-line arguments")
        sys.exit(1)

    # Set debug logging if requested
    if config['debug']:
        logger.setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")

    try:
        # Determine DataHub URL with proper priority
        datahub_url = config['datahub_url'] or 'http://data-governance-datahub-frontend.data-governance.svc.cluster.local:80'
        datahub_gsm_url = config['datahub_gsm_url'] or 'http://data-governance-datahub-gms.data-governance.svc.cluster.local:8080'
        logger.info(f"Using DataHub URL: {datahub_url}")
        logger.info(f"Using DataHub GSM URL: {datahub_gsm_url}")
        # Wait for DataHub to become available
        if not wait_for_datahub(datahub_url):
            logger.error("Timed out waiting for DataHub to become available")
            sys.exit(1)
        if not wait_for_datahub(datahub_gsm_url, is_gms=True):
            logger.error("Timed out waiting for DataHub GSM to become available")
            sys.exit(1)

        # Initialize credentials manager with optional local path
        if config['local_secret_path']:
            creds_manager = LocalUserCredentialsManager(secret_name=config['local_secret_path'])
        else:
            creds_manager = UserCredentialsManager()

        username, password = creds_manager.get_datahub_credentials()
        logger.debug(f"Using credentials for user: {username}")

        # Initialize vault manager
        vault_manager = VaultManager(
            secret_file=config['vault_secret_file'],
            vault_address=config['vault_address']
        )

        # Check vault reachability
        if not vault_manager.check_vault_reachability():
            logger.error("Vault system is not reachable")
            sys.exit(1)

        # Initialize managers with datahub user credentials
        groups_manager = DataGovernanceHubGroupsManager(username, password, datahub_url)

        # Login and update initial users
        if not groups_manager.login():
            sys.exit(1)

        if not groups_manager.update_initial_users():
            logger.warning("Failed to update initial users")

        # Create and configure groups
        for group_config in [
            ("Admin", "Admin"),
            ("Viewer", "Reader"),
            ("User", "Editor")
        ]:
            if not groups_manager.manage_group_role(*group_config):
                sys.exit(1)

        # Create access token
        token_manager = DataGovernanceHubTokenManager(groups_manager.session, datahub_url, vault_manager)
        if not token_manager.create_personal_access_token():
            logger.error("Failed to create or verify access token")
            sys.exit(1)

        # Airflow is optional: a missing orchestration vault path only skips the connection
        vault_manager.store_orchestration_connection(datahub_gsm_url)

        # Setup ingestion
        ingestion_manager = DataGovernanceHubIngestionManager(
            username=username,
            password=password,
            bi_system=config['bi_system'],
            data_replication_default_destination_type=config['data_replication_default_destination_type'],
            datahub_url=datahub_url,
            vault_manager=vault_manager,
            platform_environment=config['platform_environment'],
            data_replication_api_url=config['data_replication_api_url']
        )

        if not ingestion_manager.setup_ingestion():
            sys.exit(1)

        logger.info("Post-deployment configuration completed successfully")

    except Exception as e:
        logger.error(f"Post-deployment configuration failed: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()

