"""Start Ray with the worker settings used in the formal Shuffle-R1 run."""
from network_isolation import require_loopback_only

node_address = require_loopback_only()

import ray
from shuffle_r1.main import main

ray.init(
    address="local",
    _node_ip_address=node_address,
    include_dashboard=False,
    dashboard_host=node_address,
    runtime_env={
        "env_vars": {"TOKENIZERS_PARALLELISM": "true", "NCCL_DEBUG": "WARN"},
        "worker_process_setup_hook": "configure_determinism.apply",
    },
)
try:
    main()
finally:
    ray.shutdown()
