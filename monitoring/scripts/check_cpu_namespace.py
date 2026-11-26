import os
import subprocess

import mysql.connector

# Database configuration. The password comes from a Kubernetes Secret through the environment.
db_config = {
    "host": os.environ.get("DB_HOST", "mysql"),
    "database": os.environ.get("DB_NAME", "metrics"),
    "user": os.environ.get("DB_USER", "monitor"),
    "password": os.environ["DB_PASSWORD"],
}

QUOTA_MANIFEST = "/scripts/pod-quota-to-zero.yaml"


def kubectl(*args):
    """Run kubectl without a shell. Inside a pod it authenticates with the service account."""
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=False)


def check_cpu_time_usage():
    conn = mysql.connector.connect(**db_config)
    cur = conn.cursor()

    # Namespaces with their total CPU time and their quota
    cur.execute("SELECT namespace, cpu_time_total, cpu_quota FROM namespaces_cpu")
    namespaces = cur.fetchall()

    for namespace, cpu_time_total, cpu_quota in namespaces:
        if cpu_time_total > cpu_quota:
            # Quota exceeded: no more pods can be created and the running ones are deleted
            applied = kubectl("apply", "-f", QUOTA_MANIFEST, "-n", namespace)
            print("kubectl apply:", applied.stdout, applied.stderr)

            deleted = kubectl("delete", "pods", "--all", "-n", namespace)
            print("kubectl delete:", deleted.stdout, deleted.stderr)

    conn.commit()
    cur.close()
    conn.close()


if __name__ == "__main__":
    check_cpu_time_usage()
