# agents/audit_agent.py

import json
from datetime import datetime


class AuditAgent:

    def log(self, record):

        record["timestamp"] = str(
            datetime.now()
        )

        with open(
            "audit_logs/audit_log.json",
            "a"
        ) as f:

            f.write(
                json.dumps(record)
            )

            f.write("\n")