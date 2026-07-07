# agents/audit_agent.py

import json
from datetime import datetime


# Persists a structured audit record for each workflow run.
class AuditAgent:

    def log(self, record):

        # Add a timestamp so each run can be traced and reviewed later.
        record["timestamp"] = str(datetime.now())

        with open(
            "audit_logs/audit_log.json",
            "a"
        ) as f:

            f.write(json.dumps(record))
            f.write("\n")