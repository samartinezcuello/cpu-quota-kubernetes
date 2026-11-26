import os
import re
import subprocess

import mysql.connector

# Database configuration. The password comes from a Kubernetes Secret through the environment.
db_config = {
    "host": os.environ.get("DB_HOST", "mysql"),
    "database": os.environ.get("DB_NAME", "metrics"),
    "user": os.environ.get("DB_USER", "monitor"),
    "password": os.environ["DB_PASSWORD"],
}

# Cluster access. The node IP is injected with the Downward API (status.hostIP) and the
# service account token is mounted by Kubernetes in every pod.
TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
NODE_IP = os.environ["NODE_IP"]
METRICS_URL = f"https://{NODE_IP}:10250/metrics/resource"
# Optional: CA used to verify the kubelet certificate. Without it the check is skipped
# (acceptable in a local minikube lab, not in production).
KUBELET_CA = os.environ.get("KUBELET_CA_FILE")

# System namespaces are not accounted
SYSTEM_NAMESPACES = {"kube-system", "default", "monitoring"}


# Funcion para obtener metricas
def get_kubernetes_metrics(token):

    command = ["curl", "-s"]
    command += ["--cacert", KUBELET_CA] if KUBELET_CA else ["-k"]
    command += ["-H", f"Authorization: Bearer {token}", METRICS_URL]

    # Ejecuto consulta
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    
    if result.returncode == 0:
        return result.stdout
    else:
        print(f"Error al ejecutar curl: {result.stderr}")
        return None


def parse_metrics(metrics_output):
    # Esta regex está basada en la estructura esperada de las métricas
    pattern = re.compile(r'pod_cpu_usage_seconds_total{namespace="([^"]+)",pod="([^"]+)"} ([\d\.]+)')
    
    records = []

    for match in pattern.finditer(metrics_output):
        namespace, pod, cpu_usage = match.groups()
        records.append({
            "namespace": namespace,
            "pod": pod,
            "cpu_usage_seconds": float(cpu_usage)
        })

    return records


def store_data_in_db(records):
    # Conexión con base de datos
    conn = mysql.connector.connect(**db_config)
    cur = conn.cursor()
    
    # Creacion de tabla en caso de que no exista
    cur.execute("""
    CREATE TABLE IF NOT EXISTS cpu_metrics (
        id INT AUTO_INCREMENT PRIMARY KEY,
        pod_id CHAR(64),
        namespace VARCHAR(255),
        pod VARCHAR(255),
        cpu_usage_seconds DOUBLE,
        UNIQUE(pod_id)
    )
    """)

    # Creacion de tabla para control de namespaces
    cur.execute("""
    CREATE TABLE IF NOT EXISTS namespaces_cpu (
        id INT AUTO_INCREMENT PRIMARY KEY,
        namespace VARCHAR(255) UNIQUE,
        cpu_time_actual_pods DOUBLE default 0,
        cpu_time_terminated_pods DOUBLE default 0,
        cpu_time_total DOUBLE AS (cpu_time_actual_pods + cpu_time_terminated_pods) STORED,
        cpu_quota DOUBLE default 100
    )
    """)
    
    existing_pods = set()
    
    # Inserción de los registros
    for record in records:

        # No se tienen en cuenta PODs del sistema
        if record['namespace'] in SYSTEM_NAMESPACES:
            continue
        
        # Obtencion de Pod ID para hacer el registro
        pod_id = get_pod_id(record['namespace'], record['pod'])
        if pod_id is None:
            continue
        existing_pods.add(pod_id)
        
        # Insercion en DB
        cur.execute("""
        INSERT INTO cpu_metrics (pod_id, namespace, pod, cpu_usage_seconds)
        VALUES (%s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            namespace = VALUES(namespace),
            pod = VALUES(pod),
            cpu_usage_seconds = VALUES(cpu_usage_seconds)
        """, (pod_id, record['namespace'], record['pod'], record['cpu_usage_seconds']))
        
        # Insertar informacion de namespace en namespaces_cpu si no existe
        cur.execute("""
        INSERT IGNORE INTO namespaces_cpu (namespace)
        VALUES (%s)
        """, (record['namespace'],))
        
        
    # Obtener todos los pods registrados en la base de datos
    cur.execute("SELECT pod_id, namespace, pod, cpu_usage_seconds FROM cpu_metrics")
    db_pods = cur.fetchall()
    
    # Resetear contadores de tiempo actual de pods
    cur.execute("UPDATE namespaces_cpu SET cpu_time_actual_pods = 0")

    for db_pod in db_pods:
        db_pod_id, db_namespace, _db_pod_name, db_cpu_usage = db_pod
        
        if db_pod_id not in existing_pods:
            # Acumulo cpu de pod eliminado
            cur.execute("""
            UPDATE namespaces_cpu
            SET cpu_time_terminated_pods = cpu_time_terminated_pods + %s
            WHERE namespace = %s
            """, (db_cpu_usage, db_namespace))
            
            # Pod no encontrado en la lista de pods actuales por lo que el pod ya no existe, se elimina de db
            cur.execute("DELETE FROM cpu_metrics WHERE pod_id = %s", (db_pod_id,))
            print("Deleted pod:", db_pod_id)
        else:
            # Acumulo cpu de pods vivos
            cur.execute("""
            UPDATE namespaces_cpu
            SET cpu_time_actual_pods = cpu_time_actual_pods + %s
            WHERE namespace = %s
            """, (db_cpu_usage, db_namespace))
    
    conn.commit()
    cur.close()
    conn.close()


def get_pod_id(namespace, pod_name):
    """Return the ID of the first container of the pod.

    It works with any container runtime (docker, containerd, CRI-O): the runtime prefix
    of the ID (for example "docker://") is removed. kubectl authenticates with the
    service account of the pod, so no token or server address is needed.
    """
    result = subprocess.run(
        ["kubectl", "get", "pod", pod_name, "-n", namespace,
         "-o", "jsonpath={.status.containerStatuses[0].containerID}"],
        capture_output=True, text=True, check=False,
    )
    container_id = result.stdout.strip()
    if "://" not in container_id:
        return None
    return container_id.split("://", 1)[1]


if __name__ == '__main__':
    
    # Se obtiene token para poder hacer consultas al kubelet
    with open(TOKEN_PATH, 'r') as file:
        token = file.read().strip()
        
    # Ejecuta la consulta y almacena los datos
    metrics_output = get_kubernetes_metrics(token)
    print("Metricas:", metrics_output)
    
    # Si se obtuvieron metricas
    if metrics_output:
        records = parse_metrics(metrics_output)
        print("Records:", records)
        store_data_in_db(records)

