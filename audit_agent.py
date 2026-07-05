import json
from datetime import datetime

def audit(record):

    record["timestamp"] = str(datetime.now())

    with open(
        "audit_log.json",
        "a"
    ) as f:

        f.write(
            json.dumps(record)
        )
        f.write("\n")