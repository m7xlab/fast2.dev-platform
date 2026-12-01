import os

DEFAULT_CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".f2dq")
F2DQ_CONFIG_DIR = os.path.expanduser(os.getenv("F2DQ_CONFIG_DIR", DEFAULT_CONFIG_DIR))
SEND_ANONYMOUS_USAGE_STATS = not os.getenv("F2DQ_SEND_ANONYMOUS_USAGE_STATS", "").strip() == "0"