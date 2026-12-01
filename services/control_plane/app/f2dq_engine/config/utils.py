import os
from typing import Dict, Any
from app.f2dq_engine.config.system import load_file_contents_as_string
from app.f2dq_engine.config.yaml_utils import load_yaml_from_text
from app.f2dq_engine.flags import F2DQ_CONFIG_DIR

def read_f2dq_config() -> Dict[str, Any]:
    """
    Parses the f2dq config file and returns the details.
    """
    config_file = os.path.join(F2DQ_CONFIG_DIR, 'f2dq.yml')
    if not os.path.isfile(config_file):
        return {}

    try:
        contents = load_file_contents_as_string(config_file, strip=False)
        yaml_content = load_yaml_from_text(contents)
        return yaml_content
    except Exception as e:
        msg = str(e)
        raise Exception(msg) 