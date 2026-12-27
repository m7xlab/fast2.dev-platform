import os
import sys
import string
import subprocess
import json
import base64
import secrets
from pathlib import Path
from secrets import choice as secrets_choice
from cryptography.fernet import Fernet
import logging
import argparse
import re

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[1]))
from cli.state import (
    init_secrets_dir,
    record as record_secret,
    vault_structure_path as _vault_structure_path,
    scratch_path as _scratch_path,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

class CustomerSecretManagerError(Exception):
    """Base exception class for CustomerSecretManager errors"""
    pass

class ValidationError(CustomerSecretManagerError):
    """Raised when input validation fails"""
    pass

class SingletonBase:
    _instances = {}
    def __new__(cls, *args, **kwargs):
        if cls not in cls._instances:
            instance = super().__new__(cls)
            cls._instances[cls] = instance
        return cls._instances[cls]

class CustomerSecretManager(SingletonBase):
    def __init__(self, *args, **kwargs):
        if not hasattr(self, '_initialized'):
            self._initialized = True
            self.logger = logging.getLogger(__name__)
            try:
                self._initialize_parameters(**kwargs)
                self._initialize_optional_parameters(kwargs)
                self._initialize_caches()
                self._setup_repositories()
                self._setup_cloud_provider()
                self._setup_data_warehouse()
                self.logger.info("CustomerSecretManager initialized successfully")
            except Exception as e:
                self.logger.error(f"Failed to initialize CustomerSecretManager: {str(e)}", exc_info=True)
                raise

    def _initialize_parameters(self, **kwargs):
        """Initialize all class parameters with proper error handling"""
        try:
            self.user_email = kwargs.get('user_email')
            self.customer = kwargs.get('customer')
            self.domain_name = kwargs.get('domain_name')
            self.data_analysis_platform = kwargs.get('data_analysis_platform')
            self.data_warehouse_platform = kwargs.get('data_warehouse_platform')
            self.git_provider = kwargs.get('git_provider')
            self.dag_repo_url = kwargs.get('dag_repo_url')
            self.data_repo_url = kwargs.get('data_repo_url')
            self.data_repo_main_branch = kwargs.get('data_repo_main_branch', 'master')
            self.repo_method = kwargs.get('repo_access_method', 'access_token')
            self.git_provider_access_token = kwargs.get('git_provider_access_token')
            self.project_id = kwargs.get('project_id')
            self.region = kwargs.get('project_region')
            self.aws_region = kwargs.get('aws_region')
            self.aws_access_key_id = kwargs.get('aws_access_key_id')
            self.aws_secret_access_key = kwargs.get('aws_secret_access_key')
            self.cloud_provider = kwargs.get('cloud_provider')
            self.orchestrator_platform = kwargs.get('orchestrator_platform', 'Airflow')
            self.default_git_user_email = f"{self.customer}@{self.domain_name}"
            self.bigquery_project_id = kwargs.get('bigquery_project_id')
            self.bigquery_region = kwargs.get('bigquery_region')
            self.dry_run = kwargs.get('dry_run', False)

            # Process service account JSONs if provided and data warehouse is BigQuery
            if self.data_warehouse_platform == 'bigquery':
                if kwargs.get('data_platform_sa_json'):
                    sa_json = self._decode_and_parse_sa_json(kwargs['data_platform_sa_json'])
                    if sa_json:
                        self.data_platform_gcp_sa_email = sa_json.get('client_email')
                        self.data_platform_gcp_sa_secret = kwargs['data_platform_sa_json']
                    else:
                        logger.warning("Failed to decode/parse data platform service account JSON")

                if kwargs.get('data_analysis_sa_json'):
                    sa_json = self._decode_and_parse_sa_json(kwargs['data_analysis_sa_json'])
                    if sa_json:
                        self.data_analysis_gcp_sa_email = sa_json.get('client_email')
                        self.data_analysis_gcp_sa_secret = kwargs['data_analysis_sa_json']
                    else:
                        logger.warning("Failed to decode/parse data analysis service account JSON")

                if kwargs.get('data_streaming_sa_json'):
                    sa_json = self._decode_and_parse_sa_json(kwargs['data_streaming_sa_json'])
                    if sa_json:
                        self.data_streaming_gcp_sa_email = sa_json.get('client_email')
                        self.data_streaming_gcp_sa_secret = kwargs['data_streaming_sa_json']
                    else:
                        logger.warning("Failed to decode/parse data streaming service account JSON")

            # Initialize all optional parameters
            self._initialize_optional_parameters(kwargs)
            
        except Exception as e:
            logger.error(f"Failed to initialize parameters: {str(e)}", exc_info=True)
            raise CustomerSecretManagerError(f"Parameter initialization failed: {str(e)}")

    def _decode_and_parse_sa_json(self, sa_json_str):
        """Decode and parse service account JSON from base64 string."""
        try:
            if self._is_base64(sa_json_str):
                decoded_json = base64.b64decode(sa_json_str).decode('utf-8')
                return json.loads(decoded_json)
            else:
                return json.loads(sa_json_str)
        except Exception as e:
            logger.error(f"Failed to decode/parse service account JSON: {str(e)}", exc_info=True)
            return None

    def _initialize_optional_parameters(self, kwargs):
        """Initialize all optional parameters"""
        optional_params = {
            'private_key_orchestrator': None,
            'public_key_orchestrator': None,
            'private_key_data_model': None,
            'public_key_data_model': None,
            'smtp_host': None,
            'smtp_port': None,
            'smtp_username': None,
            'smtp_password': None,
            'platform_admin_username': None,
            'platform_admin_email': None,
            'platform_admin_password': None,
            'data_platform_sa_json': None,
            'data_analysis_sa_json': None,
            'bigquery_project_id': None,
            'bigquery_region': None,
            'aws_access_key_id': None,
            'aws_secret_access_key': None,
            'aws_region': None,
            'azure_client_id': None,
            'azure_client_secret': None,
            'runner_registration_token': None,
            'redshift_host': None,
            'redshift_database': None,
            'redshift_port': None,
            'redshift_user': None,
            'redshift_password': None,
            'snowflake_account': None,
            'snowflake_user': None,
            'snowflake_password': None,
            'snowflake_warehouse': None,
            'snowflake_database': None,
            'snowflake_private_key': None,
            'snowflake_public_key': None,
            'snowflake_passphrase': None,
            'fabric_server': None,
            'fabric_database': None,
            'fabric_port': None,
            'fabric_user': None,
            'fabric_password': None,
            'fabric_authentication': None,
            'motherduck_token': None,
            'motherduck_database': None,
            'data_analysis_gcp_sa_email': None,
            'data_analysis_gcp_sa_secret': None,
            'data_platform_gcp_sa_email': None,
            'data_platform_gcp_sa_secret': None,
            'data_streaming_gcp_sa_email': None,
            'data_streaming_gcp_sa_secret': None
        }
        
        for param, default in optional_params.items():
            setattr(self, param, kwargs.get(param, default))

        # Process service account JSONs if provided and data warehouse is BigQuery
        if self.data_warehouse_platform == 'bigquery' and kwargs.get('data_platform_sa_json'):
            try:
                sa_json = self._decode_and_parse_sa_json(kwargs['data_platform_sa_json'])
                if sa_json and sa_json.get('client_email'):
                    self.data_platform_gcp_sa_email = sa_json['client_email']
                    self.data_platform_gcp_sa_secret = kwargs['data_platform_sa_json']
            except Exception as e:
                logger.warning(f"Failed to process data platform service account JSON: {str(e)}")

        if self.data_warehouse_platform == 'bigquery' and kwargs.get('data_streaming_sa_json'):
            try:
                sa_json = self._decode_and_parse_sa_json(kwargs['data_streaming_sa_json'])
                if sa_json and sa_json.get('client_email'):
                    self.data_streaming_gcp_sa_email = sa_json['client_email']
                    self.data_streaming_gcp_sa_secret = kwargs['data_streaming_sa_json']
            except Exception as e:
                logger.warning(f"Failed to process data streaming service account JSON: {str(e)}")

        if self.data_warehouse_platform == 'bigquery' and kwargs.get('data_analysis_sa_json'):
            try:
                sa_json = self._decode_and_parse_sa_json(kwargs['data_analysis_sa_json'])
                if sa_json and sa_json.get('client_email'):
                    self.data_analysis_gcp_sa_email = sa_json['client_email']
                    self.data_analysis_gcp_sa_secret = kwargs['data_analysis_sa_json']
            except Exception as e:
                logger.warning(f"Failed to process data analysis service account JSON: {str(e)}")

    def _initialize_caches(self):
        """Initialize caches"""
        self.secrets_cache = {}

    def _setup_repositories(self):
        """Setup repository URLs and access methods"""
        try:
            self.dag_repo_push_url = self.create_repo_push_url(self.dag_repo_url, self.git_provider_access_token, self.customer)
            self.data_repo_push_url = self.create_repo_push_url(self.data_repo_url, self.git_provider_access_token, self.customer)
        except Exception as e:
            logger.error(f"Failed to setup repositories: {str(e)}", exc_info=True)
            raise CustomerSecretManagerError(f"Repository setup failed: {str(e)}")

    def _setup_cloud_provider(self):
        """Setup cloud provider specific configurations"""
        if self.cloud_provider == 'gcp':
            if not (self.project_id and self.region):
                logger.warning("GCP cloud provider selected but project_id or region not provided")
        elif self.cloud_provider == 'aws':
            if not (self.aws_access_key_id and self.aws_secret_access_key and self.aws_region):
                logger.warning("AWS cloud provider selected but credentials not provided")
        elif self.cloud_provider == 'azure':
            if not (self.azure_client_id and self.azure_client_secret):
                logger.warning("Azure cloud provider selected but credentials not provided")

    def _setup_data_warehouse(self):
        """Setup data warehouse specific configurations"""
        if self.data_warehouse_platform == 'bigquery':
            if not (self.bigquery_project_id and self.bigquery_region):
                logger.warning("BigQuery selected but project_id or region not provided")
        elif self.data_warehouse_platform == 'redshift':
            if not all([self.redshift_host, self.redshift_database, self.redshift_port, 
                       self.redshift_user, self.redshift_password]):
                logger.warning("Redshift selected but some required parameters are missing")
        elif self.data_warehouse_platform == 'snowflake':
            if not all([self.snowflake_account, self.snowflake_user, self.snowflake_warehouse, 
                       self.snowflake_database]):
                logger.warning("Snowflake selected but some required parameters are missing")
        elif self.data_warehouse_platform == 'fabric':
            if not all([self.fabric_server, self.fabric_database, self.fabric_port, 
                       self.fabric_user, self.fabric_password, self.fabric_authentication]):
                logger.warning("MS Fabric selected but some required parameters are missing")
        elif self.data_warehouse_platform == 'motherduck':
            if not all([self.motherduck_token, self.motherduck_database]):
                logger.warning("MotherDuck selected but some required parameters are missing")

    def create_repo_push_url(self, repo_url, git_provider_access_token, customer):
        # Check the repository method and construct the URL accordingly
        if self.repo_method == 'access_token':
            # Convert SSH URL to HTTPS if needed
            if repo_url.startswith('git@'):
                # Convert git@github.com:owner/repo.git to https://github.com/owner/repo.git
                at_split = repo_url.split('@', 1)
                host_and_path = at_split[1]
                host, sep, path = host_and_path.partition(':')
                repo_url = f"https://{host}/{path}"
            
            # Ensure the repo_url has https:// protocol
            if not repo_url.startswith("https://"):
                repo_url = f"https://{repo_url}"
            
            # For GitHub, use the token directly as username, for others use oauth2
            if 'github.com' in repo_url:
                return repo_url.replace('https://', f'https://{git_provider_access_token}@')
            else:
                return repo_url.replace('https://', f'https://oauth2:{git_provider_access_token}@')
                
        elif self.repo_method == 'deploy_keys':
            # Convert HTTPS URL to SSH URL if needed
            if repo_url.startswith('https://'):
                # Properly convert https://github.com/owner/repo.git to git@github.com:owner/repo.git
                url_without_protocol = repo_url.replace('https://', '')
                if '/' in url_without_protocol:
                    domain, path = url_without_protocol.split('/', 1)
                    return f"git@{domain}:{path}"
            
            # If already in SSH format, fix any malformed URLs
            if repo_url.startswith('git@'):
                # Fix incorrect SSH URLs that use / instead of : after the domain
                # Pattern: git@domain/path -> git@domain:path
                if 'git@' in repo_url and '/' in repo_url:
                    # Split at the first / after git@
                    git_part, rest = repo_url.split('/', 1)
                    if ':' not in git_part:  # Only fix if : is not already present
                        return f"{git_part}:{rest}"
                return repo_url
            
            # Fallback: assume it's a domain and add git@ prefix
            return f"git@{repo_url}"
        else:
            raise ValueError("Invalid repository method. Supported values are 'access_token' and 'deploy_keys'.")

    def retriew_secret_from_terragrunt_output(self, cloud_provider, model_catalog):
        project_root = os.getcwd()  # assuming this method is run at project root
        sa_key_file = os.path.join(project_root, 'terraform', cloud_provider, 'terragrunt', 'bi-platform', model_catalog, 'sa_key.txt')
        sa_name_file = os.path.join(project_root, 'terraform', cloud_provider, 'terragrunt', 'bi-platform', model_catalog, 'sa_name.txt')

        with open(sa_key_file, 'r') as file:
            sa_key_content = file.read()
            sa_key_based64 = sa_key_content
            sa_key_decoded = base64.b64decode(sa_key_content)
            sa_key_json = json.loads(sa_key_decoded)

        with open(sa_name_file, 'r') as file:
            sa_name_content = file.read()
            prefix = '/serviceAccounts/'
            start_index = sa_name_content.find(prefix) + len(prefix)
            if start_index > len(prefix) - 1:  # Ensure prefix was found
                sa_name = sa_name_content[start_index:]
            else:
                raise ValueError("Service account name format is incorrect.")

        return sa_key_based64, sa_key_json, sa_name

    def resolve_secret_reference(self, ref_path):
        """Resolve a secret reference to its actual value."""
        # First attempt to retrieve the secret from cache
        if ref_path in self.secrets_cache:
            return self.secrets_cache[ref_path]
        
        # Special case during initial file creation
        if not hasattr(self, '_processing_references'):
            # Return the reference as is for now, we'll resolve it in post-processing
            return f"ref:{ref_path}"
        
        # Fetch the secret from storage if not in cache
        secret_value = self.fetch_secret_by_path(ref_path)
        if secret_value:
            self.secrets_cache[ref_path] = secret_value
        
        return secret_value

    def parse_and_import_secrets(self, structure, sink, path=''):
        all_created_secrets = []  # Collect all messages from secret creation attempts

        if not isinstance(structure, dict):
            raise ValueError(f"Expected a dictionary but got {type(structure).__name__}: {structure}")

        for key, value in structure.items():
            current_path = f"{path}{key}/" if path else f"{key}/"
            if isinstance(value, dict) and all(isinstance(v, str) or v is None for v in value.values()):  # This is a secrets directory
                for secret_key, secret_value in value.items():
                    # Handle special cases or generate new secrets
                    if secret_value == "random":
                        secret_value = self.generate_secure_password()
                    elif secret_value == "fernet_random":
                        secret_value = self.generate_fernet_key()
                    elif secret_value == "private_key_orchestrator":
                        secret_value = self.private_key_orchestrator if self.private_key_orchestrator is not None else self.export_private_key(agent_name="fast2dev_orchestrator_agent")
                    elif secret_value == "public_key_orchestrator":
                        secret_value = self.public_key_orchestrator if self.public_key_orchestrator is not None else self.export_public_key(agent_name="fast2dev_orchestrator_agent")
                    elif secret_value == "private_key_data_model":
                        secret_value = self.private_key_data_model if self.private_key_data_model is not None else self.export_private_key(agent_name="fast2dev_data_model_agent")
                    elif secret_value == "public_key_data_model":
                        secret_value = self.public_key_data_model if self.public_key_data_model is not None else self.export_public_key(agent_name="fast2dev_data_model_agent")
                    elif secret_value == "data_repo_url":
                        secret_value = self.data_repo_url if self.data_repo_url is not None else 'EMPTY'
                    elif secret_value == "dag_repo_url":
                        secret_value = self.dag_repo_url if self.dag_repo_url is not None else 'EMPTY'
                    elif secret_value == "git_provider_access_token":
                        secret_value = self.git_provider_access_token if self.git_provider_access_token is not None else 'EMPTY'
                    elif secret_value == "git_provider_access_token_name":
                        secret_value = f"{self.customer}_fast2dev_agent_access_token"
                    elif secret_value == "data_streaming_gcp_sa_email":
                        secret_value = getattr(self, 'data_streaming_gcp_sa_email', None) or 'EMPTY'
                    elif secret_value == "data_streaming_gcp_sa_secret":
                        secret_value = getattr(self, 'data_streaming_gcp_sa_secret', None) or 'EMPTY'
                    elif secret_value == "data_analysis_gcp_sa_email":
                        secret_value = self.data_analysis_gcp_sa_email if self.data_analysis_gcp_sa_email is not None else 'EMPTY'
                    elif secret_value == "data_analysis_gcp_sa_secret":
                        secret_value = self.data_analysis_gcp_sa_secret if self.data_analysis_gcp_sa_secret is not None else 'EMPTY'
                    elif secret_value == "data_platform_gcp_sa_email":
                        secret_value = self.data_platform_gcp_sa_email if self.data_platform_gcp_sa_email is not None else 'EMPTY'
                    elif secret_value == "data_platform_gcp_sa_secret":
                        secret_value = self.data_platform_gcp_sa_secret if self.data_platform_gcp_sa_secret is not None else 'EMPTY'
                    elif secret_value == "random_10":
                        secret_value = self.generate_secure_password(length=10)
                    elif secret_value == "bigquery_project_id":
                        secret_value = self.bigquery_project_id if self.bigquery_project_id is not None else 'EMPTY'
                    elif secret_value == "bigquery_region":
                        secret_value = self.bigquery_region if self.bigquery_region is not None else 'EMPTY'
                    elif secret_value == "redshift_host":
                        secret_value = self.redshift_host if self.redshift_host is not None else 'EMPTY'
                    elif secret_value == "redshift_database":
                        secret_value = self.redshift_database if self.redshift_database is not None else 'EMPTY'
                    elif secret_value == "redshift_user":
                        secret_value = self.redshift_user if self.redshift_user is not None else 'EMPTY'
                    elif secret_value == "redshift_password":
                        secret_value = self.redshift_password if self.redshift_password is not None else 'EMPTY'
                    elif secret_value == "snowflake_account":
                        secret_value = self.snowflake_account if self.snowflake_account is not None else 'EMPTY'
                    elif secret_value == "snowflake_user":
                        secret_value = self.snowflake_user if self.snowflake_user is not None else 'EMPTY'
                    elif secret_value == "snowflake_password":
                        secret_value = self.snowflake_password if self.snowflake_password is not None else 'EMPTY'
                    elif secret_value == "snowflake_warehouse":
                        secret_value = self.snowflake_warehouse if self.snowflake_warehouse is not None else 'EMPTY'
                    elif secret_value == "snowflake_database":
                        secret_value = self.snowflake_database if self.snowflake_database is not None else 'EMPTY'
                    elif secret_value == "snowflake_private_key":
                        if not hasattr(self, 'snowflake_private_key') or self.snowflake_private_key in [None, 'EMPTY']:
                            self.logger.info("Generating Snowflake key pair")
                            private_key, public_key, passphrase = self.generate_snowflake_keys()
                            self.snowflake_private_key = private_key
                            self.snowflake_public_key = public_key
                            self.snowflake_passphrase = passphrase
                        secret_value = self.snowflake_private_key
                    elif secret_value == "snowflake_public_key":
                        if not hasattr(self, 'snowflake_public_key') or self.snowflake_public_key in [None, 'EMPTY']:
                            self.logger.info("Generating Snowflake key pair")
                            private_key, public_key, passphrase = self.generate_snowflake_keys()
                            self.snowflake_private_key = private_key
                            self.snowflake_public_key = public_key
                            self.snowflake_passphrase = passphrase
                        secret_value = self.snowflake_public_key
                    elif secret_value == "snowflake_passphrase":
                        if not hasattr(self, 'snowflake_passphrase') or self.snowflake_passphrase in [None, 'EMPTY']:
                            self.logger.info("Generating Snowflake key pair")
                            private_key, public_key, passphrase = self.generate_snowflake_keys()
                            self.snowflake_private_key = private_key
                            self.snowflake_public_key = public_key
                            self.snowflake_passphrase = passphrase
                        secret_value = self.snowflake_passphrase
                    elif secret_value == "fabric_server":
                        secret_value = self.fabric_server if self.fabric_server is not None else 'EMPTY'
                    elif secret_value == "fabric_database":
                        secret_value = self.fabric_database if self.fabric_database is not None else 'EMPTY'
                    elif secret_value == "fabric_user":
                        secret_value = self.fabric_user if self.fabric_user is not None else 'EMPTY'
                    elif secret_value == "fabric_password":
                        secret_value = self.fabric_password if self.fabric_password is not None else 'EMPTY'
                    elif secret_value == "fabric_authentication":
                        secret_value = "activeDirectory"
                    elif secret_value == "motherduck_token":
                        secret_value = self.motherduck_token if self.motherduck_token is not None else 'EMPTY'
                    elif secret_value == "motherduck_database":
                        secret_value = self.motherduck_database if self.motherduck_database is not None else 'EMPTY'
                    elif secret_value == "airflow_conn_aws":
                        access_key_path = "global-object-storage/root-buckets-secrets/airflow-fast2dev-bucket-admin/CONSOLE_ACCESS_KEY"
                        secret_key_path = "global-object-storage/root-buckets-secrets/airflow-fast2dev-bucket-admin/CONSOLE_SECRET_KEY"
                        airflow_access_key = self.resolve_secret_reference(access_key_path)
                        aiflow_secret_key = self.resolve_secret_reference(secret_key_path)
                        secret_value = f"aws://{airflow_access_key}:{aiflow_secret_key}@/?endpoint_url=http%3A%2F%2Fobject-storage-svc.global-object-storage.svc.cluster.local%3A9000"
                    elif secret_value == "smtp_host":
                        secret_value = self.smtp_host
                    elif secret_value == "smtp_port":
                        secret_value = f"{self.smtp_port}"
                    elif secret_value == "smtp_username":
                        secret_value = self.smtp_username
                    elif secret_value == "smtp_password":
                        secret_value = self.smtp_password
                    elif secret_value == "platform_admin_username":
                        secret_value = self.platform_admin_username
                    elif secret_value == "platform_admin_email":
                        secret_value = self.platform_admin_email if self.platform_admin_username else None
                    elif secret_value == "platform_admin_password":
                        if self.platform_admin_username:
                            secret_value = self.platform_admin_password or self.generate_secure_password()
                        else:
                            secret_value = None
                    elif secret_value == "datahub_neo4j_credentials":
                        datahub_neo4j_username_path = "data-governance/neo4j-secrets/username"
                        datahub_neo4j_password_path = "data-governance/neo4j-secrets/password"
                        datahub_neo4j_username = self.resolve_secret_reference(datahub_neo4j_username_path)
                        datahub_neo4j_password = self.resolve_secret_reference(datahub_neo4j_password_path)
                        secret_value = f"{datahub_neo4j_username}/{datahub_neo4j_password}"
                    elif secret_value == "datahub_kafka_client_password":
                        # Reuse the random adminPassword generated for the data-governance root account
                        admin_pw = self.resolve_secret_reference("data-governance/root-secrets/adminPassword")
                        secret_value = admin_pw if admin_pw else self.generate_secure_password()
                    elif secret_value == "datahub_kafka_jaas":
                        # Build the PLAIN JAAS config using the same shared password
                        admin_pw = self.resolve_secret_reference("data-governance/root-secrets/adminPassword")
                        secret_value = (
                            f'org.apache.kafka.common.security.plain.PlainLoginModule required '
                            f'username="datahub" password="{admin_pw}";'
                        )
                    elif secret_value == "customer":
                        secret_value = self.customer
                    elif secret_value == "domain":
                        secret_value = self.domain_name
                    elif secret_value == "project_id":
                        secret_value = self.project_id
                    elif secret_value == "region":
                        secret_value = self.region
                    elif secret_value == "aws_region":
                        secret_value = self.aws_region
                    elif secret_value == "aws_access_key_id":
                        secret_value = self.aws_access_key_id
                    elif secret_value == "aws_secret_access_key":
                        secret_value = self.aws_secret_access_key
                    elif secret_value == "dag_repo_push":
                        secret_value = self.dag_repo_push_url
                    elif secret_value == "data_analysis_platform":
                        secret_value = self.data_analysis_platform
                    elif secret_value == "data_warehouse_platform":
                        secret_value = self.data_warehouse_platform
                    elif secret_value == "data_repo_main_branch":
                        secret_value = self.data_repo_main_branch
                    elif secret_value == "git_provider":
                        secret_value = self.git_provider
                    elif secret_value == "data_repo_url":
                        secret_value = self.data_repo_url
                    elif secret_value == "default_git_user_email":
                        secret_value = self.default_git_user_email
                    elif secret_value == "orchestrator_platform":
                        secret_value = self.orchestrator_platform
                    elif secret_value == "access_token_name":
                        secret_value = f"{self.customer}_agent_access_token"
                    elif secret_value == "cookie_random":
                        secret_value = self.generate_hexadecimal_password()
                    elif secret_value == "runner_registration_token":
                        secret_value = self.runner_registration_token

                    created_secrets = sink(current_path, secret_key, secret_value)
                    all_created_secrets.extend(created_secrets)
            else:  # Recurse into subdirectories
                subdirectory_secrets = self.parse_and_import_secrets(value, sink, current_path)
                all_created_secrets.extend(subdirectory_secrets)
        return all_created_secrets

    def execute_command(self, command, env=None):
        """
        Executes a given command through the shell, printing the output or errors directly.
        
        Args:
        - command (str): The command to execute.
        """
        # Dry-run mode: show command without executing
        if self.dry_run:
            self.logger.info(f"[DRY-RUN] Would execute: {command}")
            print(f"[DRY-RUN] Would execute: {command}")
            return  # Return without executing
        
        try:
            # Execute the command, capture output, and check for errors automatically
            result = subprocess.run(command, shell=True, capture_output=True, text=True, check=True, env=env)
            
            # If the command was successful, print the output
            print("Command executed successfully.")
            print("Output:", result.stdout)
        except subprocess.CalledProcessError as e:
            # If the command fails, print the error
            print("Error executing command:")
            print(e.stderr)

    def generate_secure_password(self, length=32):
        """Generate a secure random password of a specified length, using only alphanumeric characters."""
        alphabet = string.ascii_letters + string.digits  # Use only letters and digits
        password = ''.join(secrets_choice(alphabet) for _ in range(length))
        return password
    
    def generate_strong_secure_password(self, length=32):
        """Generate a strong Base64 Encoded secure random password of a specified length, using only alphanumeric characters."""
        # Calculate the required length of the raw password to get the desired length after Base64 encoding
        raw_length = (length * 3) // 4
        password = self.generate_secure_password(raw_length)
        # Encode the password and decode it to get a string
        encoded_password = base64.b64encode(password.encode()).decode()
        # Ensure the encoded password meets the length requirement, trim if necessary
        return encoded_password[:length]
    
    def generate_fernet_key(self):
        """Generate a URL-safe base64-encoded 32-byte key suitable for Fernet encryption."""
        key = Fernet.generate_key()
        return key.decode()

    def generate_hexadecimal_password(self, length=32):
        """Generate a secure random hexadecimal password of a specified even length."""
        if length % 2 != 0:
            raise ValueError("Length must be an even number to ensure full bytes are represented.")
        # Generate a random hexadecimal string
        password = secrets.token_hex(length // 2)  # Divide by 2 because each byte is two hex digits
        return password

    def generate_ssh_keys(self, comment, key_name):
        """Generate SSH keys for Git operations.
        
        Args:
            comment (str): Comment to add to the key
            key_name (str): Name of the key file
            
        Returns:
            Tuple[str, str]: Private and public keys
        """
        try:
            logger.info(f"Generating SSH keys with comment: {comment}")
            # Run ssh-keygen and redirect output to /dev/null
            subprocess.run([
                "ssh-keygen", "-t", "ed25519", "-C", comment, "-f", key_name, "-N", ""
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            
            logger.debug("SSH keys generated, reading files")
            with open(f"{key_name}", "r") as file:
                private_key = file.read()
            with open(f"{key_name}.pub", "r") as file:
                public_key = file.read()
            
            logger.debug("Cleaning up temporary key files")
            # Clean up files
            os.remove(key_name)
            os.remove(f"{key_name}.pub")
            
            logger.info("SSH key pair generated successfully")
            return private_key, public_key
        except subprocess.CalledProcessError as e:
            logger.error(f"Error generating SSH keys: {e}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error in generate_ssh_keys: {e}", exc_info=True)
            raise

    def generate_snowflake_keys(self):
        """Generate Snowflake key pair and passphrase following Snowflake's documentation."""
        init_secrets_dir()
        slug = f"{self.customer}_snowflake"
        private_key_path = _scratch_path("snowflake_private_key.p8", customer=slug)
        public_key_path = _scratch_path("snowflake_public_key.pub", customer=slug)
        passphrase = self.generate_secure_password(32)
        try:
            private_key_cmd = (
                f"openssl genrsa 2048 | "
                f"openssl pkcs8 -topk8 -v2 des3 -inform PEM "
                f"-out {private_key_path} -passout env:F2D_SNOWFLAKE_KEY_PASS"
            )
            key_env = {**os.environ, "F2D_SNOWFLAKE_KEY_PASS": passphrase}
            self.execute_command(private_key_cmd, env=key_env)
            public_key_cmd = (
                f"openssl rsa -in {private_key_path} -pubout "
                f"-out {public_key_path} -passin env:F2D_SNOWFLAKE_KEY_PASS"
            )
            self.execute_command(public_key_cmd, env=key_env)
            with open(private_key_path, "r") as f:
                private_key = f.read().strip()
            with open(public_key_path, "r") as f:
                public_key = f.read().strip()
            self.logger.info("Snowflake key pair generated successfully")
            return private_key, public_key, passphrase
        except Exception as e:
            self.logger.error(f"Failed to generate Snowflake keys: {str(e)}", exc_info=True)
            raise CustomerSecretManagerError(f"Failed to generate Snowflake keys: {str(e)}")
        finally:
            for p in (private_key_path, public_key_path):
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError:
                    pass

    def export_private_key(self, agent_name):
        key_name = f"{agent_name}_private_key"  # Create a unique key name based on the agent
        if key_name not in self.secrets_cache:
            private_key, public_key = self.generate_ssh_keys(comment=agent_name, key_name=key_name)
            self.secrets_cache[key_name] = private_key
            self.secrets_cache[f"{agent_name}_public_key"] = public_key
        return self.secrets_cache[key_name]

    def export_public_key(self, agent_name):
        key_name = f"{agent_name}_public_key"  # Create a unique key name based on the agent
        if key_name not in self.secrets_cache:
            self.export_private_key(agent_name)  # This will populate both private and public keys
        return self.secrets_cache[key_name]
    
    def fetch_secret_by_path(self, path):
        """
        Fetch a secret value by its path.
        
        Args:
        - path (str): The path to the secret, e.g., "global-object-storage/root-buckets-secrets/access-key"
        
        Returns:
        - str: The secret value
        """
        # First check if we already have it in cache
        if path in self.secrets_cache:
            return self.secrets_cache[path]
        
        # For local vault during initialization, return a placeholder
        # This will be replaced later when actually creating the secrets
        logger.warning(f"Reference to path '{path}' not found in cache during local vault initialization.")
        return f"REF_TO_{path}"

    def create_temp_file(self, temp_file_path):
        """Create or merge the secrets file with previously generated values.

        On the first run, the file does not exist yet — we generate every
        secret from the template and write it out. On subsequent runs the
        file already holds real generated values (random passwords,
        Fernet keys, ...). We reload the template, generate as usual, but
        the file-writer skips any leaf that already has a real value in
        the existing on-disk structure. That preserves random secrets
        across reboots of the deployer host without locking the customer
        out of regenerated-key rotations.
        """
        template_file_path = 'utils/templates/secret_structure_template/customer_vault_structure.json'
        with open(template_file_path, 'r') as template_file:
            template_data = json.load(template_file)

        existing_structure: dict = {}
        if os.path.exists(temp_file_path):
            try:
                with open(temp_file_path, "r") as f:
                    existing_structure = json.load(f)
            except (OSError, json.JSONDecodeError):
                existing_structure = {}

        output_structure = json.loads(json.dumps(existing_structure)) if existing_structure else {}

        def collect(path, secret_key, secret_value):
            return self._collect_secret_for_file(
                output_structure, path, secret_key, secret_value, existing=existing_structure,
            )

        self.parse_and_import_secrets(template_data, sink=collect)

        Path(temp_file_path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            temp_file_path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as temp_file:
            json.dump(output_structure, temp_file, indent=4)

        return output_structure

    @staticmethod
    def ensure_vault_secret(vault_path: str, secrets: dict, kube_config_path: str, namespace: str = "vault") -> bool:
        """Write ``secrets`` to ``secret/<vault_path>`` only when that path is absent.

        Returns True when the secret was created, False when it already existed.
        Existing values are never overwritten, so generated passwords stay stable.
        """
        token_b64 = subprocess.run(
            ["kubectl", "get", "secret", "vault-init", "-n", namespace,
             "-o", "jsonpath={.data.root-token}", "--kubeconfig", kube_config_path],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        root_token = base64.b64decode(token_b64).decode("utf-8").strip()
        base = ["kubectl", "exec", "vault-0", "-n", namespace, "--kubeconfig", kube_config_path,
                "--", "env", "VAULT_ADDR=http://127.0.0.1:8200", f"VAULT_TOKEN={root_token}", "vault", "kv"]
        exists = subprocess.run(base + ["get", "-format=json", f"secret/{vault_path}"],
                                capture_output=True, text=True)
        if exists.returncode == 0:
            logger.info(f"ensure_vault_secret: secret/{vault_path} already present")
            return False
        subprocess.run(base + ["put", f"secret/{vault_path}", *[f"{k}={v}" for k, v in secrets.items()]],
                       capture_output=True, text=True, check=True)
        logger.info(f"ensure_vault_secret: created secret/{vault_path} with {len(secrets)} keys")
        return True

    @staticmethod
    def publish_extra_secrets(
        service_name: str,
        secrets: dict,
        kube_config_path: str,
        namespace: str = "vault",
        secret_name: str = "vault-secrets",  # noqa: ARG004 (kept for API compat)
        customer: str | None = None,
    ) -> bool:
        """Push a service's secrets directly into the in-cluster
        Vault so External Secrets Operator can read them.

        Why a static method
        -------------------
        ``CustomerSecretManager.__init__`` runs a heavy setup chain
        (``_setup_repositories``, ``_setup_authentication``, ...) that
        needs repo URLs, git tokens, etc. — none of which we have when
        called from the cert-manager / external-dns deployer. Making
        this a ``@staticmethod`` lets us reuse the Vault-writing logic
        without triggering any of that initialization.

        Why direct ``vault kv put`` instead of the file/Job route
        ---------------------------------------------------------
        The vault-populator Job reads the K8s Secret
        ``vault/vault-secrets`` and writes its data into Vault, but it
        only runs once (when the chart is first deployed). Re-applying
        the K8s Secret later does NOT trigger a re-population. So for
        any service that's added after the initial deploy — like
        cert-manager / external-dns / future extras — we have to push
        into Vault ourselves. We do that via ``kubectl exec`` into the
        ``vault-0`` pod using the root token from the
        ``vault-init`` Secret.

        The path we write to is::

            secret/data-infrastructure-service/<service_name>

        which matches what the kube-core/raw ExternalSecret templates
        read (e.g. ``data-infrastructure-service/cert-manager``).

        Parameters
        ----------
        service_name
            Top-level key in the structure (e.g. ``cert-manager``,
            ``external-dns``).
        secrets
            ``{key: value}`` dict; values are written verbatim as
            Vault KV fields.
        kube_config_path
            Path to the kubeconfig used for kubectl exec.
        namespace
            Namespace where the Vault pod lives (default: ``vault``).
        secret_name
            Currently unused — kept for backwards compatibility with
            earlier callers.
        customer
            Customer slug (kept for backwards compatibility — not used
            in the Vault path any more).

        Returns
        -------
        True on success, False otherwise.
        """
        if not secrets:
            logger.info(
                f"publish_extra_secrets: no secrets to publish for "
                f"{service_name}, skipping."
            )
            return True

        if not customer:
            # customer is no longer required for the path, but log a
            # warning to surface any leftover callers passing None.
            logger.warning(
                "publish_extra_secrets: customer not provided — vault "
                "path is now data-infrastructure-service/<svc>, customer "
                "is unused."
            )

        # 1. Best-effort: also keep the local structure file in sync
        #    (for the next vault-populator run if the cluster is ever
        #    rebuilt from scratch). Failure here does not block the
        #    in-Vault write.
        try:
            init_secrets_dir()
            vault_file = _vault_structure_path(customer) if customer else None
            structure: dict = {}
            if vault_file and vault_file.exists():
                try:
                    with open(vault_file, "r") as f:
                        structure = json.load(f)
                except json.JSONDecodeError:
                    structure = {}
            if customer and vault_file:
                existing = structure.get(service_name, {})
                existing.update(secrets)
                structure[service_name] = existing
                fd = os.open(
                    str(vault_file),
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                    0o600,
                )
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(structure, f, indent=4)
                logger.info(
                    f"publish_extra_secrets: wrote {len(secrets)} secrets for "
                    f"{service_name} into {vault_file}"
                )
        except Exception as exc:
            logger.warning(
                f"publish_extra_secrets: could not update vault file ({exc}) "
                f"— proceeding with in-Vault write"
            )

        # 2. Push into Vault via kubectl exec + vault kv put.
        try:
            # 2a. Fetch the Vault root token from vault-init.
            get_token_cmd = [
                "kubectl", "get", "secret", "vault-init",
                "-n", namespace,
                "-o", "jsonpath={.data.root-token}",
                "--kubeconfig", kube_config_path,
            ]
            token_proc = subprocess.run(
                get_token_cmd, capture_output=True, text=True, check=True
            )
            token_b64 = token_proc.stdout.strip()
            root_token = base64.b64decode(token_b64).decode("utf-8").strip()

            # 2b. Merge into secret/data-infrastructure-service/<svc>.
            # ``kv patch`` keeps keys that this run does not carry (an
            # upgrade has no api_token in state); ``kv put`` only creates
            # the secret the first time. Token and values go over stdin
            # so they never appear on a command line.
            vault_path = f"secret/data-infrastructure-service/{service_name}"
            payload = root_token + "\n" + json.dumps(
                {k: str(v) for k, v in secrets.items()}
            )
            script = (
                'IFS= read -r VAULT_TOKEN; export VAULT_TOKEN; '
                'export VAULT_ADDR=http://127.0.0.1:8200; '
                'data=$(cat); '
                'if vault kv metadata get "$1" >/dev/null 2>&1; then '
                'printf %s "$data" | vault kv patch "$1" -; '
                'else printf %s "$data" | vault kv put "$1" -; fi'
            )
            exec_cmd = [
                "kubectl", "exec", "-i", "vault-0", "-n", namespace,
                "--kubeconfig", kube_config_path,
                "--", "sh", "-c", script, "sh", vault_path,
            ]
            put_proc = subprocess.run(
                exec_cmd, input=payload, capture_output=True, text=True,
                check=True,
            )
            logger.info(
                f"publish_extra_secrets: wrote {len(secrets)} keys into "
                f"Vault at {vault_path}"
            )
            logger.debug(put_proc.stdout)
            return True
        except subprocess.CalledProcessError as exc:
            logger.error(
                f"publish_extra_secrets: kubectl/vault command failed "
                f"(rc={exc.returncode}): {exc.stderr.strip()}"
            )
            return False
        except Exception as exc:
            logger.error(
                f"publish_extra_secrets: failed to write into Vault: "
                f"{exc}"
            )
            return False

    def _collect_secret_for_file(self, structure, path, secret_key, secret_value, existing=None):
        """Helper that collects secrets into a structure instead of making API calls.

        ``existing`` is the on-disk structure from a previous run. When a
        leaf already holds a real value there and the freshly-generated
        value would otherwise overwrite it, we keep the on-disk value so
        random passwords survive a deployer-host reboot.
        """
        result = []

        if secret_value is None or secret_value == "":
            secret_value = "EMPTY"

        if isinstance(secret_value, str) and secret_value.startswith("ref:"):
            ref_path = secret_value[4:]
            if ref_path in self.secrets_cache:
                secret_value = self.secrets_cache[ref_path]
            else:
                parts = ref_path.split('/')
                current = structure
                found = True
                for part in parts[:-1]:
                    if part in current:
                        current = current[part]
                    else:
                        found = False
                        break
                if found and parts[-1] in current:
                    secret_value = current[parts[-1]]
                else:
                    result.append(f"Reference '{ref_path}' not found in cache. Using placeholder.")

        path_parts = [p for p in path.strip('/').split('/') if p]
        cursor = structure
        for part in path_parts:
            if part not in cursor or not isinstance(cursor[part], dict):
                cursor[part] = {}
            cursor = cursor[part]

        # Merge: if the on-disk file already has a real value at this
        # leaf, keep it. EMPTY means "previous run said placeholder";
        # we DO regenerate those. ``random``/``random_10``/etc. also
        # regenerate because that's what the template asked for.
        if existing is not None:
            existing_cursor = existing
            for part in path_parts:
                if isinstance(existing_cursor, dict) and part in existing_cursor:
                    existing_cursor = existing_cursor[part]
                else:
                    existing_cursor = None
                    break
            if isinstance(existing_cursor, dict) and secret_key in existing_cursor:
                prior = existing_cursor[secret_key]
                if isinstance(prior, str) and prior not in ("", "EMPTY"):
                    secret_value = prior

        full_path = path.rstrip('/') + '/' + secret_key
        self.secrets_cache[full_path] = secret_value
        cursor[secret_key] = secret_value
        result.append(f"Collected '{secret_key}' for file structure at path '{path}'")
        return result

    def run(self):
        messages = []  # List to collect operation messages
        response_data = {}  # Dictionary to hold response data
        try:
            messages.append("Using local HashiCorp Vault method.")

            init_secrets_dir()
            temp_file_path = str(_vault_structure_path(self.customer))
            existed_before = Path(temp_file_path).exists()
            self.create_temp_file(temp_file_path)
            if existed_before:
                messages.append(
                    f"Reused existing secrets file at {temp_file_path} "
                    f"(preserved across restarts; no secrets regenerated)."
                )
            else:
                messages.append(f"Temporary secrets file created at {temp_file_path}")
                record_secret(
                    self.customer,
                    Path(temp_file_path),
                    [
                        "infrastructure_deployed",
                        "secrets_generated",
                        "repositories_configured",
                        "infra_services_deployed",
                        "data_services_deployed",
                        "deployment_finalized",
                    ],
                )

            messages.append("Secrets pushed to local HashiCorp Vault successfully.")

            response_data.update({
                'temp_file_path': temp_file_path,
                'status': "success"
            })

            response_data['status'] = "success"
            response_data['messages'] = messages
            return response_data

        except Exception as e:
            logger.error(f"An error occurred: {e}")
            return {"status": "error", "error": str(e)}

    @staticmethod
    def _is_base64(s):
        """Check if a string is base64 encoded."""
        try:
            if not isinstance(s, str):
                return False
            # Check if the string contains only valid base64 characters
            if not all(c in string.ascii_letters + string.digits + '+/=' for c in s):
                return False
            # Try to decode
            base64.b64decode(s)
            return True
        except Exception:
            return False

    @classmethod
    def validate_inputs(cls, **kwargs):
        errors = []
        data_warehouse_platform = kwargs.get('data_warehouse_platform')
        cloud_provider = kwargs.get('cloud_provider')

        # Required fields
        required_fields = {
            'customer': 'Customer name',
            'user_email': 'User email',
            'data_analysis_platform': 'Data analysis platform',
            'data_warehouse_platform': 'Data warehouse platform',
            'git_provider': 'Git provider',
            'dag_repo_url': 'DAG repository URL',
            'data_repo_url': 'Data repository URL'
        }
        
        for field, description in required_fields.items():
            if not kwargs.get(field):
                errors.append(f"{description} is required")

        # Cloud Provider Validation
        if cloud_provider:
            if cloud_provider not in ['gcp', 'aws', 'azure', 'self-managed']:
                errors.append("cloud_provider must be one of: gcp, aws, azure, self-managed")

            # GCP specific validation
            if cloud_provider == 'gcp':
                if not kwargs.get('project_id'):
                    errors.append("project_id is required when cloud_provider is gcp")
                if not kwargs.get('project_region'):
                    errors.append("project_region is required when cloud_provider is gcp")
                
                project_id = kwargs.get('project_id')
                if project_id and not re.match(r'^[a-z][-a-z0-9]{4,28}[a-z0-9]$', project_id):
                    errors.append("GCP project_id must be 6-30 characters, lowercase letters, numbers, or hyphens")

            # AWS specific validation
            elif cloud_provider == 'aws':
                if not kwargs.get('aws_access_key_id'):
                    errors.append("aws_access_key_id is required when cloud_provider is aws")
                if not kwargs.get('aws_secret_access_key'):
                    errors.append("aws_secret_access_key is required when cloud_provider is aws")
                if not kwargs.get('aws_region'):
                    errors.append("aws_region is required when cloud_provider is aws")

            # Azure specific validation
            elif cloud_provider == 'azure':
                if not kwargs.get('azure_client_id'):
                    errors.append("azure_client_id is required when cloud_provider is azure")
                if not kwargs.get('azure_client_secret'):
                    errors.append("azure_client_secret is required when cloud_provider is azure")

        # Data Warehouse Platform Validation
        if data_warehouse_platform:
            # BigQuery specific validation
            if data_warehouse_platform == 'bigquery':
                if not kwargs.get('bigquery_project_id'):
                    errors.append("bigquery_project_id is required when data_warehouse_platform is bigquery")
                if not kwargs.get('bigquery_region'):
                    errors.append("bigquery_region is required when data_warehouse_platform is bigquery")
                if not kwargs.get('data_platform_sa_json'):
                    errors.append("data_platform_sa_json (service account JSON) is required when using BigQuery")
                if not kwargs.get('data_analysis_sa_json'):
                    errors.append("data_analysis_sa_json (service account JSON) is required when using BigQuery")
                
                # Validate service account JSON format if provided
                for sa_field in ['data_platform_sa_json', 'data_analysis_sa_json']:
                    sa_json = kwargs.get(sa_field)
                    if sa_json:
                        try:
                            if cls._is_base64(sa_json):
                                decoded_json = base64.b64decode(sa_json).decode('utf-8')
                                json.loads(decoded_json)
                            else:
                                json.loads(sa_json)
                        except Exception as e:
                            errors.append(f"Invalid {sa_field} format: {str(e)}")

            # Redshift specific validation
            elif data_warehouse_platform == 'redshift':
                required_fields = {
                    'redshift_host': 'Redshift host',
                    'redshift_database': 'Redshift database',
                    'redshift_port': 'Redshift port',
                    'redshift_user': 'Redshift user',
                    'redshift_password': 'Redshift password'
                }
                for field, description in required_fields.items():
                    if not kwargs.get(field):
                        errors.append(f"{description} is required when using Redshift")

            # Snowflake specific validation
            elif data_warehouse_platform == 'snowflake':
                required_fields = {
                    'snowflake_account': 'Snowflake account',
                    'snowflake_user': 'Snowflake user',
                    'snowflake_warehouse': 'Snowflake warehouse',
                    'snowflake_database': 'Snowflake database'
                }
                for field, description in required_fields.items():
                    if not kwargs.get(field):
                        errors.append(f"{description} is required when using Snowflake")

                # Check if any authentication method is provided
                auth_methods = {
                    'password': kwargs.get('snowflake_password'),
                    'key_pair': all([kwargs.get('snowflake_private_key'), kwargs.get('snowflake_public_key')])
                }
                
                # If no authentication method is provided, generate keys and passphrase
                if not any(auth_methods.values()):
                    logger.info("No Snowflake authentication method provided. Generating key pair and passphrase.")
                    private_key, public_key = cls.generate_snowflake_keys()
                    kwargs['snowflake_private_key'] = private_key
                    kwargs['snowflake_public_key'] = public_key
                    kwargs['snowflake_passphrase'] = cls.generate_secure_password(length=32)
                # If password is provided but key pair is not, that's fine
                elif auth_methods['password'] and not auth_methods['key_pair']:
                    logger.info("Using password authentication for Snowflake.")
                # If key pair is provided but password is not, that's fine
                elif auth_methods['key_pair'] and not auth_methods['password']:
                    logger.info("Using key pair authentication for Snowflake.")
                    if not kwargs.get('snowflake_passphrase'):
                        kwargs['snowflake_passphrase'] = cls.generate_secure_password(length=32)
                # If both are provided, prefer key pair
                elif all(auth_methods.values()):
                    logger.info("Both password and key pair provided for Snowflake. Using key pair authentication.")
                    if not kwargs.get('snowflake_passphrase'):
                        kwargs['snowflake_passphrase'] = cls.generate_secure_password(length=32)

            # MS Fabric specific validation
            elif data_warehouse_platform == 'fabric':
                required_fields = {
                    'fabric_server': 'MS Fabric server',
                    'fabric_database': 'MS Fabric database',
                    'fabric_port': 'MS Fabric port',
                    'fabric_user': 'MS Fabric user',
                    'fabric_password': 'MS Fabric password',
                    'fabric_authentication': 'MS Fabric authentication method'
                }
                for field, description in required_fields.items():
                    if not kwargs.get(field):
                        errors.append(f"{description} is required when using MS Fabric")

            elif data_warehouse_platform == 'motherduck':
                required_fields = {
                    'motherduck_token': 'MotherDuck token',
                    'motherduck_database': 'MotherDuck database'
                }
                for field, description in required_fields.items():
                    if not kwargs.get(field):
                        errors.append(f"{description} is required when using MotherDuck")

        # Git provider validation
        git_provider = kwargs.get('git_provider')
        if git_provider:
            if git_provider not in ['github', 'gitlab', 'gitea', 'bitbucket']:
                errors.append("git_provider must be one of: github, gitlab, gitea, bitbucket")
            if not kwargs.get('git_provider_access_token') and kwargs.get('repo_access_method') != 'deploy_keys':
                errors.append("Either git_provider_access_token or deploy_keys repo_access_method is required")

        # URL format validation
        for url_field in ['dag_repo_url', 'data_repo_url']:
            url = kwargs.get(url_field)
            if url:
                if not url.startswith(('http://', 'https://')):
                    errors.append(f"{url_field} must start with http:// or https://")
                if git_provider == 'gitlab' and 'gitlab' not in url:
                    errors.append(f"{url_field} must be a GitLab URL when git_provider is gitlab")

        # SMTP validation - all or none
        smtp_fields = ['smtp_host', 'smtp_port', 'smtp_username', 'smtp_password']
        smtp_provided = any(kwargs.get(field) for field in smtp_fields)
        if smtp_provided:
            for field in smtp_fields:
                if not kwargs.get(field):
                    errors.append(f"{field} is required when any SMTP setting is provided")
            try:
                smtp_port = int(kwargs.get('smtp_port', ''))
                if not (0 < smtp_port < 65536):
                    errors.append("smtp_port must be between 1 and 65535")
            except ValueError:
                errors.append("smtp_port must be a valid number")

        if errors:
            error_message = "Validation errors found:\n" + "\n".join(f"- {error}" for error in errors)
            raise ValueError(error_message)

    @classmethod
    def from_cli_args(cls, args):
        """Factory method to create instance from CLI arguments with validation"""
        params = {
            'customer': args.customer,
            'user_email': args.user_email,
            'domain_name': args.domain_name,
            'data_analysis_platform': args.data_analysis_platform,
            'data_warehouse_platform': args.data_warehouse_platform,
            'git_provider': args.git_provider,
            'dag_repo_url': args.dag_repo_url,
            'data_repo_url': args.data_repo_url,
            'data_repo_main_branch': args.data_repo_main_branch,
            'repo_access_method': args.repo_access_method,
            'project_id': args.project_id,
            'project_region': args.project_region,
            'cloud_provider': args.cloud_provider,
            'git_provider_access_token': args.git_provider_access_token,
            'private_key_orchestrator': args.private_key_orchestrator,
            'public_key_orchestrator': args.public_key_orchestrator,
            'private_key_data_model': args.private_key_data_model,
            'public_key_data_model': args.public_key_data_model,
            'smtp_host': args.smtp_host,
            'smtp_port': args.smtp_port,
            'smtp_username': args.smtp_username,
            'smtp_password': args.smtp_password,
            'orchestrator_platform': args.orchestrator_platform,
            # Bigquery parameters
            'data_platform_sa_json': args.data_platform_sa_json,
            'data_analysis_sa_json': args.data_analysis_sa_json,
            'bigquery_project_id': args.bigquery_project_id,
            'bigquery_region': args.bigquery_region,
            # Redshift parameters
            'redshift_host': args.redshift_host,
            'redshift_database': args.redshift_database,
            'redshift_port': args.redshift_port,
            'redshift_user': args.redshift_user,
            'redshift_password': args.redshift_password,
            # Snowflake parameters
            'snowflake_account': args.snowflake_account,
            'snowflake_user': args.snowflake_user,
            'snowflake_warehouse': args.snowflake_warehouse,
            'snowflake_database': args.snowflake_database,
            'snowflake_password': args.snowflake_password,
            'snowflake_private_key': args.snowflake_private_key,
            'snowflake_public_key': args.snowflake_public_key,
            'snowflake_passphrase': args.snowflake_passphrase,
            # MS Fabric parameters
            'fabric_server': args.fabric_server,
            'fabric_database': args.fabric_database,
            'fabric_port': args.fabric_port,
            'fabric_user': args.fabric_user,
            'fabric_password': args.fabric_password,
            'fabric_authentication': args.fabric_authentication,
            'motherduck_token': args.motherduck_token,
            'motherduck_database': args.motherduck_database,
            #Platform Auth
            'aws_access_key_id': args.aws_access_key_id,
            'aws_secret_access_key': args.aws_secret_access_key,
            'aws_region': args.aws_region,
            'azure_client_id': args.azure_client_id,
            'azure_client_secret': args.azure_client_secret,
            'runner_registration_token': args.runner_registration_token
        }
        # Validate parameters before creating instance
        cls.validate_inputs(**params)
        return cls(**params)


# Main execution of the script if this file is run as a script 
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Customer Secret Manager - Tool for managing customer vault secrets",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    # Required core arguments
    required_args = parser.add_argument_group('required core arguments')
    required_args.add_argument(
        '--customer',
        required=True,
        help='Customer tenant name (lowercase letters, numbers, and hyphens only)'
    )
    required_args.add_argument(
        '--domain_name',
        required=True,
        help='Domain name for the customer'
    )
    required_args.add_argument(
        '--user_email',
        required=True,
        help='Fast2.Dev Support Admin email for workspace access'
    )
    required_args.add_argument(
        '--data_analysis_platform',
        required=True,
        choices=['lightdash', 'metabase', 'superset'],
        help='Data analysis platform to be used'
    )
    required_args.add_argument(
        '--data_warehouse_platform',
        choices=['bigquery', 'snowflake', 'redshift', 'fabric', 'motherduck'],
        required=True,
        help='Data warehouse platform to use'
    )

    # Git configuration group
    git_group = parser.add_argument_group('git configuration')
    git_group.add_argument(
        '--git_provider',
        required=True,
        choices=['fast2dev', 'github', 'gitlab', 'gitea', 'bitbucket'],
        help='Git provider for repositories'
    )
    git_group.add_argument(
        '--dag_repo_url',
        required=True,
        help='URL of the DAG repository for orchestration code (must match git provider)'
    )
    git_group.add_argument(
        '--data_repo_url',
        required=True,
        help='URL of the data repository for data models (must match git provider)'
    )
    git_group.add_argument(
        '--data_repo_main_branch',
        default='master',
        help='Main branch of the data repository (default: master)'
    )
    git_group.add_argument(
        '--repo_access_method',
        choices=['access_token', 'deploy_keys'],
        default='access_token',
        help='Method for repository access (default: access_token)'
    )
    git_group.add_argument(
        '--git_provider_access_token',
        help='Access token for Git provider (required if repo_access_method is access_token)'
    )
    git_group.add_argument(
        '--runner_registration_token',
        help='GitLab runner registration token (optional)'
    )

    # Cloud provider configuration
    cloud_group = parser.add_argument_group('cloud provider configuration')
    cloud_group.add_argument(
        '--cloud_provider',
        choices=['gcp', 'aws', 'azure', 'self-managed'],
        help='Cloud provider for infrastructure'
    )
    cloud_group.add_argument(
        '--project_id',
        help='Cloud project identifier (required if cloud_provider is specified)'
    )
    cloud_group.add_argument(
        '--project_region',
        help='Cloud project region (required if cloud_provider is specified)'
    )

    # SSH Keys configuration
    ssh_group = parser.add_argument_group('ssh keys configuration')
    ssh_group.add_argument(
        '--private_key_orchestrator',
        help='Private key for orchestrator (required if repo_access_method is deploy_keys)'
    )
    ssh_group.add_argument(
        '--public_key_orchestrator',
        help='Public key for orchestrator (required if repo_access_method is deploy_keys)'
    )
    ssh_group.add_argument(
        '--private_key_data_model',
        help='Private key for data model (required if repo_access_method is deploy_keys)'
    )
    ssh_group.add_argument(
        '--public_key_data_model',
        help='Public key for data model (required if repo_access_method is deploy_keys)'
    )

    # SMTP configuration
    smtp_group = parser.add_argument_group('smtp configuration (all required if any is provided)')
    smtp_group.add_argument(
        '--smtp_host',
        help='SMTP server hostname'
    )
    smtp_group.add_argument(
        '--smtp_port',
        type=int,
        help='SMTP server port (1-65535)'
    )
    smtp_group.add_argument(
        '--smtp_username',
        help='SMTP authentication username'
    )
    smtp_group.add_argument(
        '--smtp_password',
        help='SMTP authentication password'
    )

    # Additional configuration
    additional_group = parser.add_argument_group('additional configuration')
    additional_group.add_argument(
        '--orchestrator_platform',
        default='Airflow',
        help='Orchestration platform (default: Airflow)'
    )

    # BigQuery configuration
    bigquery_group = parser.add_argument_group('bigquery configuration')
    bigquery_group.add_argument(
        '--bigquery_project_id',
        help='BigQuery project ID (required if data_warehouse_platform is bigquery)'
    )
    bigquery_group.add_argument(
        '--bigquery_region',
        help='BigQuery region (required if data_warehouse_platform is bigquery)'
    )
    bigquery_group.add_argument(
        '--data_platform_sa_json',
        help='Base64 encoded or raw JSON service account key for data platform (required if data_warehouse_platform is bigquery)'
    )
    bigquery_group.add_argument(
        '--data_analysis_sa_json',
        help='Base64 encoded or raw JSON service account key for data analysis (required if data_warehouse_platform is bigquery)'
    )

    # Redshift configuration
    redshift_group = parser.add_argument_group('redshift configuration')
    redshift_group.add_argument(
        '--redshift_host',
        help='Redshift cluster hostname (required if data_warehouse_platform is redshift)'
    )
    redshift_group.add_argument(
        '--redshift_database',
        help='Redshift database name (required if data_warehouse_platform is redshift)'
    )
    redshift_group.add_argument(
        '--redshift_port',
        help='Redshift port (default: 5439)'
    )
    redshift_group.add_argument(
        '--redshift_user',
        help='Redshift username (required if data_warehouse_platform is redshift)'
    )
    redshift_group.add_argument(
        '--redshift_password',
        help='Redshift password (required if data_warehouse_platform is redshift)'
    )

    # Snowflake configuration
    snowflake_group = parser.add_argument_group('snowflake configuration')
    snowflake_group.add_argument(
        '--snowflake_account',
        help='Snowflake account identifier (required if data_warehouse_platform is snowflake)'
    )
    snowflake_group.add_argument(
        '--snowflake_user',
        help='Snowflake username (required if data_warehouse_platform is snowflake)'
    )
    snowflake_group.add_argument(
        '--snowflake_warehouse',
        help='Snowflake warehouse name (required if data_warehouse_platform is snowflake)'
    )
    snowflake_group.add_argument(
        '--snowflake_database',
        help='Snowflake database name (required if data_warehouse_platform is snowflake)'
    )
    snowflake_group.add_argument(
        '--snowflake_password',
        help='Snowflake password (optional if using key pair authentication)'
    )
    snowflake_group.add_argument(
        '--snowflake_private_key',
        help='Snowflake private key (optional if using password authentication)'
    )
    snowflake_group.add_argument(
        '--snowflake_public_key',
        help='Snowflake public key (optional if using password authentication)'
    )
    snowflake_group.add_argument(
        '--snowflake_passphrase',
        help='Snowflake passphrase for private key (optional if using password authentication)'
    )

    # MS Fabric configuration
    fabric_group = parser.add_argument_group('ms fabric configuration')
    fabric_group.add_argument(
        '--fabric_server',
        help='MS Fabric server hostname (required if data_warehouse_platform is fabric)'
    )
    fabric_group.add_argument(
        '--fabric_database',
        help='MS Fabric database name (required if data_warehouse_platform is fabric)'
    )
    fabric_group.add_argument(
        '--fabric_port',
        help='MS Fabric port (default: 1433)'
    )
    fabric_group.add_argument(
        '--fabric_user',
        help='MS Fabric username (required if data_warehouse_platform is fabric)'
    )
    fabric_group.add_argument(
        '--fabric_password',
        help='MS Fabric password (required if data_warehouse_platform is fabric)'
    )
    fabric_group.add_argument(
        '--fabric_authentication',
        help='MS Fabric authentication method (required if data_warehouse_platform is fabric)'
    )

    motherduck_group = parser.add_argument_group('motherduck configuration')
    motherduck_group.add_argument(
        '--motherduck_token',
        help='MotherDuck token (required if data_warehouse_platform is motherduck)'
    )
    motherduck_group.add_argument(
        '--motherduck_database',
        help='MotherDuck database name (required if data_warehouse_platform is motherduck)'
    )

    # AWS configuration
    aws_group = parser.add_argument_group('aws configuration')
    aws_group.add_argument(
        '--aws_access_key_id',
        help='AWS access key ID (required if cloud_provider is aws)'
    )
    aws_group.add_argument(
        '--aws_secret_access_key',
        help='AWS secret access key (required if cloud_provider is aws)'
    )
    aws_group.add_argument(
        '--aws_region',
        help='AWS region (required if cloud_provider is aws)'
    )


    # Azure configuration
    azure_group = parser.add_argument_group('azure configuration')
    azure_group.add_argument(
        '--azure_client_id',
        help='Azure client ID (required if cloud_provider is azure)'
    )
    azure_group.add_argument(
        '--azure_client_secret',
        help='Azure client secret (required if cloud_provider is azure)'
    )

    # Parse arguments
    args = parser.parse_args()

    # Additional validation
    errors = []

    # Validate git provider access
    if args.repo_access_method == 'access_token' and not args.git_provider_access_token:
        errors.append("--git_provider_access_token is required when repo_access_method is access_token")
    elif args.repo_access_method == 'deploy_keys':
        if not all([args.private_key_orchestrator, args.public_key_orchestrator,
                   args.private_key_data_model, args.public_key_data_model]):
            errors.append("All SSH keys are required when repo_access_method is deploy_keys")

    # Validate cloud provider requirements
    if args.cloud_provider:
        if args.cloud_provider not in ['gcp', 'aws', 'azure', 'self-managed']:
            errors.append("cloud_provider must be one of: gcp, aws, azure, self-managed")

        # GCP specific validation
        if args.cloud_provider == 'gcp':
            if not args.project_id:
                errors.append("project_id is required when cloud_provider is gcp")
            if not args.project_region:
                errors.append("project_region is required when cloud_provider is gcp")
            
            project_id = args.project_id
            if project_id and not re.match(r'^[a-z][-a-z0-9]{4,28}[a-z0-9]$', project_id):
                errors.append("GCP project_id must be 6-30 characters, lowercase letters, numbers, or hyphens")
        
        # AWS specific validation
        elif args.cloud_provider == 'aws':
            if not args.aws_access_key_id:
                errors.append("aws_access_key_id is required when cloud_provider is aws")
            if not args.aws_secret_access_key:
                errors.append("aws_secret_access_key is required when cloud_provider is aws")
            if not args.aws_region:
                errors.append("aws_region is required when cloud_provider is aws")

        # Azure specific validation
        elif args.cloud_provider == 'azure':
            if not args.azure_client_id:
                errors.append("azure_client_id is required when cloud_provider is azure")
            if not args.azure_client_secret:
                errors.append("azure_client_secret is required when cloud_provider is azure")

    # Validate SMTP configuration
    smtp_fields = [args.smtp_host, args.smtp_port, args.smtp_username, args.smtp_password]
    if any(smtp_fields) and not all(smtp_fields):
        errors.append("All SMTP fields (host, port, username, password) are required when any SMTP field is provided")

    # Validate BigQuery configuration
    if args.data_warehouse_platform == 'bigquery':
        if not args.data_platform_sa_json:
            errors.append("--data_platform_sa_json is required when data_warehouse_platform is bigquery")
        if not args.data_analysis_sa_json:
            errors.append("--data_analysis_sa_json is required when data_warehouse_platform is bigquery")

    if errors:
        parser.error("\n".join(errors))

    try:
        # Create manager instance using the CLI factory method
        manager = CustomerSecretManager.from_cli_args(args)
        results = manager.run()
        print("Execution Results:")
        print(json.dumps(results, indent=2))
    except Exception as e:
        print("An error occurred during execution:")
        print(str(e))
        sys.exit(1)